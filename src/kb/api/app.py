"""Read-only HTTP surface: what is configured, and what is being tracked.

Every endpoint is a GET. There is no write path at all — not "no write path
yet", but by construction, because the thing an operator most needs from an
inspector is confidence that looking cannot break anything.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from kb.credentials import credential_statuses, inline_secret_keys, redact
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

STATIC = Path(__file__).parent / "static"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def create_app(session_factory: sessionmaker[Session], *, token: str | None = None) -> FastAPI:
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
            "credentials": [c.as_dict() for c in credential_statuses(config)],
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
                "artifacts": [
                    {
                        "artifact_type": a.artifact_type,
                        "processor": a.processor,
                        "processor_version": a.processor_version,
                        "config_hash": a.config_hash,
                        "content_hash": a.content_hash,
                        "status": a.status,
                        "data": a.data,
                        "created_at": _iso(a.created_at),
                    }
                    for a in r.artifacts_for_document(doc)
                ],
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

    # -- the page ---------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "authenticated": token is not None}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.exception_handler(404)
    async def not_found(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"error": getattr(exc, "detail", "not found")}, status_code=404)

    return app


def app_from_env() -> FastAPI:
    """Entrypoint for `uvicorn kb.api.app:app_from_env --factory`."""
    from kb.registry.store import create_database

    _, session_factory = create_database(os.environ.get("KB_DATABASE_URL", "sqlite:///kb.db"))
    return create_app(session_factory, token=os.environ.get("KB_API_TOKEN") or None)
