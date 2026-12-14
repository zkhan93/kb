"""HTTP surface: what is configured, what is being tracked, and source setup.

The write path is deliberately narrow and worth stating precisely, because an
earlier revision had none at all:

  * Writable: source configuration. Create, edit, delete a source; store its
    credential; probe it; trigger a scan.
  * Writable: operator settings (`/api/settings/...`) — which extraction
    server to use and how. Configuration lives here, edited from the UI, not in
    the environment.
  * Not writable, by construction: documents, locations, versions, content
    objects, derived artifacts, and the event log. Nothing here can edit,
    delete, or fabricate a fact about the corpus. The registry is written only
    by the identity engine, in response to what a source actually reported.
  * Never writable: the sources themselves. Every connector is read-only
    against its provider; there is no code path that writes to Nextcloud, an
    NFS mount, or anything else we index.

So "scan now" is a write, and it can only cause the platform to observe. That
is the boundary: configuration is editable, history is not.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from kb.api.v1 import build_router as build_v1_router
from kb.api.web import missing_page, resolve_dist
from kb.connectors.factory import SCHEMA as KIND_SCHEMA
from kb.connectors.factory import build as build_connector
from kb.connectors.factory import kinds as connector_kinds
from kb.credentials import (
    SECRET_KEY,
    credential_statuses,
    inline_secret_keys,
    redact,
)
from kb.events import CheckResult
from kb.processing import ProcessingService
from kb.registry.models import (
    ContentObject,
    DerivedArtifact,
    Document,
    DocumentEventLog,
    DocumentStatus,
    DocumentVersion,
    Source,
    SourceFolder,
)
from kb.registry.store import Registry
from kb.secrets import secret_name
from kb.sync import SyncService


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


class SourceBody(BaseModel):
    """A source as the UI submits it.

    `secrets` is write-only: values are moved into the secret store and replaced
    by a `store:` reference in `config`, so no credential is ever persisted in
    the registry or returned by any endpoint.
    """

    kind: str
    name: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)


class SourceCreate(SourceBody):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")


def create_app(
    session_factory: sessionmaker[Session],
    *,
    token: str | None = None,
    secret_store: Any | None = None,
    web_dist: str | Path | None = None,
) -> FastAPI:
    """Build the inspector app.

    `token`, when set, is required as `Authorization: Bearer <token>` on every
    /api route. Left unset the app must only ever be bound to localhost:
    summaries and extracted text of the indexed corpus are as sensitive as the
    corpus itself, so an open inspector is an exfiltration endpoint.
    """
    app = FastAPI(title="kb inspector", docs_url="/api/docs", openapi_url="/api/openapi.json")

    async def guard(request: Request) -> None:
        if token is None:
            return
        header = request.headers.get("authorization", "")
        if header.removeprefix("Bearer ").strip() != token:
            raise HTTPException(status_code=401, detail="invalid or missing bearer token")

    api = [Depends(guard)]

    # -- configuration ----------------------------------------------------

    @app.get("/api/overview", dependencies=api)
    def overview() -> dict[str, Any]:
        with session_factory() as s:
            active = s.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.status == DocumentStatus.ACTIVE.value)
            )
            deleted = s.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.status == DocumentStatus.DELETED.value)
            )
            content_bytes = s.scalar(select(func.coalesce(func.sum(ContentObject.size), 0)))
            return {
                "sources": s.scalar(select(func.count()).select_from(Source)),
                "documents_active": active,
                "documents_tombstoned": deleted,
                "versions": s.scalar(select(func.count()).select_from(DocumentVersion)),
                "content_objects": s.scalar(select(func.count()).select_from(ContentObject)),
                "content_bytes": int(content_bytes or 0),
                "artifacts": s.scalar(select(func.count()).select_from(DerivedArtifact)),
                "events": s.scalar(select(func.count()).select_from(DocumentEventLog)),
                "folders_tracked": s.scalar(select(func.count()).select_from(SourceFolder)),
                # Deduplication is the headline number for this architecture:
                # versions minus distinct content objects is work not repeated.
                "content_reuse": max(
                    0,
                    (s.scalar(select(func.count()).select_from(DocumentVersion)) or 0)
                    - (s.scalar(select(func.count()).select_from(ContentObject)) or 0),
                ),
            }

    @app.get("/api/sources", dependencies=api)
    def sources() -> dict[str, Any]:
        with session_factory() as s:
            rows = list(s.scalars(select(Source).order_by(Source.id)))
            return {"sources": [_source_payload(s, src) for src in rows]}

    @app.get("/api/sources/{source_id}", dependencies=api)
    def source_detail(source_id: str) -> dict[str, Any]:
        with session_factory() as s:
            src = s.get(Source, source_id)
            if src is None:
                raise HTTPException(404, f"no source {source_id!r}")
            payload = _source_payload(s, src)
            payload["folders"] = s.scalar(
                select(func.count())
                .select_from(SourceFolder)
                .where(SourceFolder.source_id == source_id)
            )
            return payload

    # -- source configuration (the only write path) ------------------------

    def _store():
        if secret_store is None:
            raise HTTPException(
                503,
                "no secret store is configured, so credentials cannot be saved. "
                "Start the API with one, or reference a credential with env: or file:.",
            )
        return secret_store

    def _absorb_secrets(source_id: str, body: SourceBody) -> dict[str, Any]:
        """Move submitted secrets into the store; leave a reference behind.

        Also rejects a raw secret pasted into `config` directly — that value
        would be persisted in the registry and shown in every listing, which is
        exactly what the reference indirection exists to prevent.
        """
        config = dict(body.config)

        offenders = [k for k in config if SECRET_KEY.search(k) and not k.endswith("_ref")]
        if offenders:
            raise HTTPException(
                422,
                f"put {', '.join(sorted(offenders))} under `secrets`, not `config` — "
                "config is stored in the registry and returned by the API, so a "
                "credential there would leak.",
            )

        store = _store() if body.secrets else None
        for key, value in body.secrets.items():
            if not value:
                continue
            name = secret_name(source_id, key)
            store.put(name, value)
            config[f"{key}_ref"] = f"store:{name}"
        return config

    def _build(kind: str, config: dict[str, Any]):
        try:
            return build_connector(kind, config, secret_store)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(422, _readable(exc)) from exc

    def _readable(exc: Exception) -> str:
        """An error an operator reads, not a traceback line.

        Our own connector errors are written for exactly this audience, so
        prefixing them with "WebDavError: " only adds noise. Anything else keeps
        its class name, because "ConnectError" or "SSLError" is the most useful
        word in the sentence.
        """
        message = str(exc)
        ours = type(exc).__module__.startswith("kb.")
        if message and ours:
            return message
        return f"{exc.__class__.__name__}: {message}" if message else exc.__class__.__name__

    @app.post("/api/sources/check", dependencies=api)
    def check_unsaved(body: SourceBody) -> dict[str, Any]:
        """Probe a configuration without persisting anything.

        Configure-then-test-then-save: discovering a typo after a long first
        scan is the most common way these tools waste an afternoon. Secrets in
        the body are NOT written to the store by this endpoint.
        """
        config = dict(body.config)
        for key, value in body.secrets.items():
            if value:
                config[f"{key}_ref"] = "inline:probe"

        # A configuration this connector cannot even be built from is an answer
        # to "can I use this source?", not an HTTP error. Returning 422 here put
        # a raw exception string in front of the operator instead of the probe
        # box that exists to explain exactly this.
        try:
            connector = _build(body.kind, _probe_config(body, config))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            return CheckResult(ok=False, summary=detail).as_dict()

        try:
            return connector.check().as_dict()
        finally:
            close = getattr(connector, "close", None)
            if callable(close):
                close()

    def _probe_config(body: SourceBody, config: dict[str, Any]) -> dict[str, Any]:
        """Inline the submitted secret for the duration of one probe only."""
        probe = {k: v for k, v in config.items() if v != "inline:probe"}
        for key, value in body.secrets.items():
            if value:
                probe[key] = value
                probe.pop(f"{key}_ref", None)
        return probe

    @app.post("/api/sources", dependencies=api, status_code=201)
    def create_source(body: SourceCreate) -> dict[str, Any]:
        with session_factory() as s:
            if s.get(Source, body.id) is not None:
                raise HTTPException(409, f"source {body.id!r} already exists")
            if body.kind not in connector_kinds():
                raise HTTPException(
                    422, f"unknown kind {body.kind!r}; available: {', '.join(connector_kinds())}"
                )

            config = _absorb_secrets(body.id, body)
            connector = _build(body.kind, config)
            registry = Registry(s)
            registry.register_source(
                source_id=body.id,
                kind=body.kind,
                name=body.name or body.id,
                capabilities=connector.capabilities,
                config=config,
            )
            s.commit()
            src = s.get(Source, body.id)
            return _source_payload(s, src)

    @app.patch("/api/sources/{source_id}", dependencies=api)
    def update_source(source_id: str, body: SourceBody) -> dict[str, Any]:
        with session_factory() as s:
            src = s.get(Source, source_id)
            if src is None:
                raise HTTPException(404, f"no source {source_id!r}")
            if body.kind != src.kind:
                raise HTTPException(
                    422,
                    f"cannot change kind from {src.kind!r} to {body.kind!r} — the "
                    "documents already tracked belong to the old connector's "
                    "identity space. Create a new source instead.",
                )

            # Merge, so omitting a secret leaves the stored one in place.
            merged = {**(src.config or {}), **body.config}
            body_with_merge = body.model_copy(update={"config": merged})
            config = _absorb_secrets(source_id, body_with_merge)
            connector = _build(body.kind, config)

            src.config = config
            src.capabilities = connector.capabilities.as_dict()
            if body.name:
                src.name = body.name
            s.commit()
            return _source_payload(s, s.get(Source, source_id))

    @app.delete("/api/sources/{source_id}", dependencies=api)
    def delete_source(
        source_id: str,
        purge: bool = Query(
            False,
            description="also tombstone this source's documents. Their derived "
            "artifacts are retained, because artifacts belong to content, not "
            "to a source.",
        ),
    ) -> dict[str, Any]:
        with session_factory() as s:
            src = s.get(Source, source_id)
            if src is None:
                raise HTTPException(404, f"no source {source_id!r}")
            registry = Registry(s)
            active = registry.active_documents(source_id)

            if active and not purge:
                raise HTTPException(
                    409,
                    f"source {source_id!r} still tracks {len(active)} document(s). "
                    "Pass ?purge=true to tombstone them, or leave the source in "
                    "place to keep its history queryable.",
                )

            for doc in active:
                registry.tombstone(doc)

            # The ledger is a cache keyed by source, with no foreign key to
            # enforce it, so removing the source has to remove its rows.
            forgotten_hashes = registry.forget_all_hashes(source_id)

            removed_secrets = 0
            if secret_store is not None:
                prefix = getattr(secret_store, "delete_prefix", None)
                if callable(prefix):
                    removed_secrets = prefix(source_id)
                else:
                    for name in list(secret_store.names()):
                        if name == source_id or name.startswith(source_id + "."):
                            secret_store.delete(name)
                            removed_secrets += 1

            s.delete(src)
            s.commit()
            return {
                "deleted": source_id,
                "tombstoned_documents": len(active),
                "removed_secrets": removed_secrets,
                "forgotten_hashes": forgotten_hashes,
            }

    @app.post("/api/sources/{source_id}/check", dependencies=api)
    def check_saved(source_id: str) -> dict[str, Any]:
        with session_factory() as s:
            src = s.get(Source, source_id)
            if src is None:
                raise HTTPException(404, f"no source {source_id!r}")
            kind, config = src.kind, dict(src.config or {})
        connector = _build(kind, config)
        try:
            return connector.check().as_dict()
        finally:
            close = getattr(connector, "close", None)
            if callable(close):
                close()

    @app.post("/api/sources/{source_id}/sync", dependencies=api)
    def sync_source(source_id: str) -> dict[str, Any]:
        """Run one scan now.

        Inline, and honestly so: a first scan over a large corpus will take as
        long as it takes, and the HTTP request is held open for all of it.
        Incremental scans are cheap where the provider propagates collection
        etags. This becomes an enqueue once there is a worker to enqueue onto.

        Interrupting it — a reloader restart, a closed laptop — is safe and
        loses at most one document's worth of work; the next pass picks up where
        this one stopped. See kb.sync for how that is arranged.
        """
        with session_factory() as s:
            src = s.get(Source, source_id)
            if src is None:
                raise HTTPException(404, f"no source {source_id!r}")
            kind, config = src.kind, dict(src.config or {})

        connector = _build(kind, config)
        try:
            report = SyncService(session_factory).sync(connector, source_id)
        except Exception as exc:
            raise HTTPException(502, _readable(exc)) from exc
        finally:
            close = getattr(connector, "close", None)
            if callable(close):
                close()

        return {
            "source": source_id,
            "counts": report.counts,
            "events": [str(e) for e in report.events[:200]],
            "truncated": len(report.events) > 200,
            # What this pass had to read, and what a previous one had already
            # done for it. Worth surfacing: on a large corpus it is the
            # difference between "it restarted" and "it started over".
            "hashed": report.hashed,
            "hashes_reused": report.hashes_reused,
            "backfilled": report.backfilled,
            "resumed": report.resumed,
            # Documents a processor could not handle this pass (e.g. the
            # extraction server was down). Not cached; the next pass retries.
            "processing_failed": report.processing_failed,
            "processed": {
                doc: {"computed": r.computed, "reused": r.reused}
                for doc, r in report.processed.items()
            },
        }

    @app.get("/api/kinds", dependencies=api)
    def kinds() -> dict[str, Any]:
        """What can be configured, and the fields each kind understands."""
        return {
            "kinds": [
                {"kind": k, "fields": KIND_SCHEMA.get(k, {})} for k in connector_kinds()
            ]
        }

    def _source_payload(s: Session, src: Source) -> dict[str, Any]:
        config = src.config or {}
        counts = dict(
            s.execute(
                select(Document.status, func.count())
                .where(Document.source_id == src.id)
                .group_by(Document.status)
            ).all()
        )
        caps = src.capabilities or {}
        return {
            "id": src.id,
            "kind": src.kind,
            "name": src.name,
            "capabilities": caps,
            "tier": caps.get("tier"),
            "config": redact(config),
            "credentials": [
                c.as_dict() for c in credential_statuses(config, secret_store)
            ],
            "inline_secrets": inline_secret_keys(config),
            "cursor": src.cursor or {},
            "has_cursor": bool(src.cursor),
            "created_at": _iso(src.created_at),
            "last_synced_at": _iso(src.last_synced_at),
            "documents_active": counts.get(DocumentStatus.ACTIVE.value, 0),
            "documents_tombstoned": counts.get(DocumentStatus.DELETED.value, 0),
        }

    # -- tracking ---------------------------------------------------------

    @app.get("/api/documents", dependencies=api)
    def documents(
        source: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        with session_factory() as s:
            stmt = select(Document)
            if source:
                stmt = stmt.where(Document.source_id == source)
            if status:
                stmt = stmt.where(Document.status == status)
            total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
            rows = list(s.scalars(stmt.order_by(Document.last_seen_at.desc())))

            r = Registry(s)
            items = []
            for doc in rows:
                path = doc.path or ""
                if q and q.lower() not in path.lower():
                    continue
                ver = doc.current_version
                items.append(
                    {
                        "document_id": doc.document_id,
                        "source_id": doc.source_id,
                        "source_object_id": doc.source_object_id,
                        "status": doc.status,
                        "path": path,
                        "name": path.rsplit("/", 1)[-1],
                        "versions": len(doc.versions),
                        "locations": len(doc.locations),
                        "artifacts": len(r.artifacts_for_document(doc)),
                        "size": ver.size if ver else None,
                        "content_hash": ver.content_hash if ver else None,
                        "first_seen_at": _iso(doc.first_seen_at),
                        "last_seen_at": _iso(doc.last_seen_at),
                        "deleted_at": _iso(doc.deleted_at),
                    }
                )
            # Filtering by path happens after load because `q` matches the
            # current location, which lives in a joined history table.
            window = items[offset : offset + limit]
            return {"total": total, "matched": len(items), "documents": window}

    @app.get("/api/documents/{document_id}", dependencies=api)
    def document_detail(document_id: str) -> dict[str, Any]:
        with session_factory() as s:
            doc = s.get(Document, document_id)
            if doc is None:
                # Accept a short prefix, since that is what the UI displays.
                doc = next(
                    (
                        d
                        for d in s.scalars(select(Document))
                        if d.document_id.startswith(document_id)
                    ),
                    None,
                )
            if doc is None:
                raise HTTPException(404, f"no document matching {document_id!r}")

            r = Registry(s)
            current = set(ProcessingService(r).expected())
            return {
                "document_id": doc.document_id,
                "source_id": doc.source_id,
                "source_object_id": doc.source_object_id,
                "status": doc.status,
                "path": doc.path,
                "first_seen_at": _iso(doc.first_seen_at),
                "last_seen_at": _iso(doc.last_seen_at),
                "deleted_at": _iso(doc.deleted_at),
                "locations": [
                    {
                        "path": loc.path,
                        "name": loc.name,
                        "parent_path": loc.parent_path,
                        "is_current": loc.is_current,
                        "valid_from": _iso(loc.valid_from),
                        "valid_to": _iso(loc.valid_to),
                    }
                    for loc in r.location_history(doc.document_id)
                ],
                "versions": [
                    {
                        "version_id": v.version_id,
                        "sequence": v.sequence,
                        "content_hash": v.content_hash,
                        "source_etag": v.source_etag,
                        "size": v.size,
                        "is_current": v.is_current,
                        "created_at": _iso(v.created_at),
                        "modified_at": _iso(v.modified_at),
                    }
                    for v in r.versions(doc.document_id)
                ],
                # Every artifact this content has ever had, the current ones
                # first. Several can share a processor and type: a summary per
                # text extractor that has been used, a docling text per set of
                # options. Only the ones matching the processors as configured
                # now are `current`; the rest are kept, never deleted, and
                # reused if the configuration switches back.
                "artifacts": sorted(
                    (
                        {
                            "id": a.id,
                            "artifact_type": a.artifact_type,
                            "processor": a.processor,
                            "processor_version": a.processor_version,
                            "config_hash": a.config_hash,
                            "content_hash": a.content_hash,
                            "status": a.status,
                            "current": (a.processor, a.processor_version, a.config_hash) in current,
                            "data": a.data,
                            "created_at": _iso(a.created_at),
                        }
                        for a in r.artifacts_for_document(doc)
                    ),
                    key=lambda a: (not a["current"], a["artifact_type"], a["created_at"] or ""),
                ),
                "events": [
                    {
                        "event_type": e.event_type,
                        "path": e.path,
                        "previous_path": e.previous_path,
                        "content_hash": e.content_hash,
                        "detail": e.detail,
                        "occurred_at": _iso(e.occurred_at),
                    }
                    for e in r.events_for(doc.document_id)
                ],
            }

    @app.get("/api/events", dependencies=api)
    def events(limit: int = Query(60, ge=1, le=500)) -> dict[str, Any]:
        with session_factory() as s:
            rows = list(
                s.scalars(select(DocumentEventLog).order_by(DocumentEventLog.id.desc()).limit(limit))
            )
            return {
                "events": [
                    {
                        "document_id": e.document_id,
                        "source_id": e.source_id,
                        "event_type": e.event_type,
                        "path": e.path,
                        "previous_path": e.previous_path,
                        "detail": e.detail,
                        "occurred_at": _iso(e.occurred_at),
                    }
                    for e in rows
                ]
            }

    # -- plugins ----------------------------------------------------------

    @app.get("/api/processors", dependencies=api)
    def processors() -> dict[str, Any]:
        """Registered processors and how much of the corpus each covers.

        The seam future plugins appear through: a vector-store or PageIndex
        processor shows up here with its own coverage the moment it registers,
        so "is it running, and over how much?" is answerable without reading
        any code.
        """
        with session_factory() as s:
            total_content = s.scalar(select(func.count()).select_from(ContentObject)) or 0
            counted = dict(
                s.execute(
                    select(
                        DerivedArtifact.processor,
                        func.count(func.distinct(DerivedArtifact.content_hash)),
                    ).group_by(DerivedArtifact.processor)
                ).all()
            )
            registered = []
            for proc in ProcessingService(Registry(s)).processors:
                covered = counted.pop(proc.name, 0)
                registered.append(
                    {
                        "name": proc.name,
                        "version": proc.version,
                        "artifact_type": proc.artifact_type,
                        "requires": list(proc.requires),
                        "registered": True,
                        "covered": covered,
                        "total": total_content,
                    }
                )
            # Artifacts whose processor is no longer registered — a removed or
            # renamed plugin leaves its outputs behind, and that should be
            # visible rather than silently orphaned.
            for name, covered in counted.items():
                registered.append(
                    {
                        "name": name,
                        "version": "—",
                        "artifact_type": "—",
                        "requires": [],
                        "registered": False,
                        "covered": covered,
                        "total": total_content,
                    }
                )
            return {"processors": registered, "content_objects": total_content}

    # -- settings ---------------------------------------------------------

    @app.get("/api/settings/extraction", dependencies=api)
    def get_extraction_settings() -> dict[str, Any]:
        """Text-extraction settings, with defaults filled and the active choice."""
        from kb.processing import docling

        with session_factory() as s:
            stored = Registry(s).get_setting(docling.SETTING_KEY)
        current = docling.normalise({}, previous=stored)
        active = "docling" if current["enabled"] and current["url"] else "decode"
        return {
            "docling": current,
            "active": active,
            "choices": {
                "table_mode": list(docling.TABLE_MODES),
                "ocr_engine": list(docling.OCR_ENGINES),
            },
        }

    @app.put("/api/settings/extraction/docling", dependencies=api)
    def put_docling_settings(body: dict[str, Any]) -> dict[str, Any]:
        """Save docling settings.

        Saving never requires the server to be reachable — you may configure it
        before starting it. Changing the options (or the docling version behind
        the URL) re-extracts every document on the next pass; changing only the
        URL does not.
        """
        from kb.processing import docling

        with session_factory() as s:
            reg = Registry(s)
            previous = reg.get_setting(docling.SETTING_KEY)
            try:
                value = docling.normalise(body, previous=previous)
            except docling.SettingsError as exc:
                raise HTTPException(422, str(exc)) from exc
            # Record the server's docling version now if it answers, so text is
            # never filed under "unknown" just because a scan ran during an
            # outage. Unreachable is fine: saving does not require the server.
            if value["url"] and not value.get("server_version"):
                try:
                    info = docling.DoclingClient(value["url"]).version()
                    value["server_version"] = str(info.get("docling") or info.get("docling-serve") or "unknown")
                except docling.DoclingError:
                    pass
            reg.put_setting(docling.SETTING_KEY, value)
            s.commit()
        return get_extraction_settings()

    @app.post("/api/settings/extraction/docling/check", dependencies=api)
    def check_docling(body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Can kb reach this docling server? Probes /version, from kb's side.

        Tests the URL in the body if given (so the form can test before saving),
        else the saved one. A successful test of the saved URL records the
        server's docling version, which keys extracted text when the server
        cannot be asked.
        """
        from kb.processing import docling

        with session_factory() as s:
            reg = Registry(s)
            saved = reg.get_setting(docling.SETTING_KEY) or {}
            url = str((body or {}).get("url") or saved.get("url") or "").strip().rstrip("/")
            if not url:
                raise HTTPException(422, "no docling URL to test — enter one first")
            try:
                info = docling.DoclingClient(url).version()
            except docling.DoclingError as exc:
                hint = ""
                if "localhost" in url or "127.0.0.1" in url:
                    hint = (" — note kb tests from its own process: if kb runs in a container, "
                            "localhost is that container, not your machine; try "
                            "http://host.docker.internal:<port>")
                return {"ok": False, "url": url, "message": str(exc) + hint}
            version = str(info.get("docling") or info.get("docling-serve") or "unknown")
            if saved.get("url") == url:
                reg.put_setting(docling.SETTING_KEY, {**saved, "server_version": version})
                s.commit()
        return {"ok": True, "url": url, "docling_version": version, "versions": info,
                "message": f"connected — docling {version}"}

    # -- the page ---------------------------------------------------------

    # The app-facing API: scoped app tokens, not the operator token.
    app.include_router(build_v1_router(session_factory, secret_store))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "authenticated": token is not None}

    @app.exception_handler(404)
    async def not_found(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"error": getattr(exc, "detail", "not found")}, status_code=404)

    # -- the UI, which is a separate application ---------------------------
    #
    # Mounted last, and at the root, so every /api route above wins. The UI is
    # built from web/ and served here only as a convenience: it uses the same
    # public endpoints as any other client, so nothing it can do is privileged.
    # In development it is usually served by Vite on 5173 instead, proxying
    # /api back to this process — hence a missing bundle is a normal state, not
    # an error.
    dist = resolve_dist(web_dist)
    if dist is None:

        @app.get("/", include_in_schema=False)
        def no_ui() -> HTMLResponse:
            return HTMLResponse(missing_page())

    else:
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")

    return app


def app_from_env() -> FastAPI:
    """Entrypoint for `uvicorn kb.api.app:app_from_env --factory`.

    Reads: KB_DATABASE_URL, KB_API_TOKEN, KB_SECRETS_PATH / KB_DATA_DIR (via
    the secret store) and KB_WEB_DIST (via the frontend resolver) — any of which
    may come from a `.env`, loaded here because this is an entrypoint. Variables
    already exported win over the file.

    The secret store is wired in here, not left to the caller: without one the
    UI can display a source but not save its password, which is a confusing way
    to discover a missing argument.
    """
    from kb import env
    from kb.registry.store import create_database
    from kb.secrets import default_store

    for line in env.report(*env.load()):
        print(line, file=sys.stderr)

    _, session_factory = create_database(os.environ.get("KB_DATABASE_URL", "sqlite:///kb.db"))
    return create_app(
        session_factory,
        token=os.environ.get("KB_API_TOKEN") or None,
        secret_store=default_store(),
    )
