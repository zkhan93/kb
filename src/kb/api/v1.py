"""`/v1` — the API apps consume. The contract is docs/core-design.md §5.

Every route authenticates an app token and answers only from inside that
token's grants. A document outside them is a 404, so an app cannot probe for
files it may not see. Read-only: nothing here changes the registry or storage.
"""

from __future__ import annotations

import base64
import posixpath
from datetime import datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, sessionmaker

from kb import access
from kb.connectors.factory import build as build_connector
from kb.events import EventType, addressing_key
from kb.extraction import profiles as prof
from kb.registry.models import (
    ContentObject,
    Document,
    DocumentEventLog,
    DocumentLocation,
    DocumentStatus,
    Source,
    SourceFolder,
)
from kb.registry.store import Registry

#: Internal event names → the vocabulary apps see. `Unchanged` and
#: `DuplicateLinked` are bookkeeping and never leave kb.
CHANGE_TYPES: dict[str, str] = {
    EventType.CREATED.value: "created",
    EventType.CONTENT_CHANGED.value: "changed",
    EventType.RENAMED.value: "renamed",
    EventType.MOVED.value: "moved",
    EventType.DELETED.value: "deleted",
    EventType.RESTORED.value: "restored",
    prof.RESULT_READY: "result.ready",
    prof.RESULT_FAILED: "result.failed",
}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except Exception as exc:  # noqa: BLE001 — any malformed cursor is the caller's error
        raise HTTPException(400, "malformed cursor") from exc


def _document_payload(s: Session, doc: Document) -> dict[str, Any]:
    ver = doc.current_version
    content = s.get(ContentObject, ver.content_hash) if ver else None
    path = doc.path or ""
    return {
        "document_id": doc.document_id,
        "source_id": doc.source_id,
        "path": path,
        "name": path.rsplit("/", 1)[-1],
        "status": doc.status,
        "content_hash": ver.content_hash if ver else None,
        "mime_type": content.mime_type if content else None,
        "size": ver.size if ver else None,
        "version_id": ver.version_id if ver else None,
        "version": ver.sequence if ver else None,
        "modified_at": _iso(ver.modified_at) if ver else None,
        "deleted_at": _iso(doc.deleted_at),
    }


def build_router(session_factory: sessionmaker[Session], secret_store: Any | None) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["v1"])

    def principal(request: Request) -> access.Principal:
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip()
        if not token:
            raise HTTPException(401, "missing app token")
        with session_factory() as s:
            who = access.authenticate(s, token)
        if who is None:
            raise HTTPException(401, "invalid or revoked app token")
        return who

    def visible_document(s: Session, who: access.Principal, document_id: str) -> Document:
        doc = s.get(Document, document_id)
        if doc is None or not who.can_see(doc.source_id, doc.path):
            raise HTTPException(404, "no such document")
        return doc

    @router.get("/sources")
    def sources(who: access.Principal = Depends(principal)) -> dict[str, Any]:
        with session_factory() as s:
            out = []
            for source_id in sorted(who.source_ids()):
                src = s.get(Source, source_id)
                if src is None:
                    continue
                out.append(
                    {
                        "source_id": src.id,
                        "name": src.name,
                        "kind": src.kind,
                        "grants": sorted(g.path_prefix for g in who.grants if g.source_id == src.id),
                    }
                )
            return {"sources": out}

    @router.get("/documents")
    def documents(
        source_id: str | None = None,
        path_prefix: str | None = None,
        include_deleted: bool = False,
        limit: int = Query(200, ge=1, le=1000),
        cursor: str | None = None,
        who: access.Principal = Depends(principal),
    ) -> dict[str, Any]:
        with session_factory() as s:
            stmt = (
                select(Document)
                .join(
                    DocumentLocation,
                    and_(
                        DocumentLocation.document_id == Document.document_id,
                        DocumentLocation.is_current.is_(True),
                    ),
                )
                .where(who.visible(Document.source_id, DocumentLocation.path))
            )
            if source_id:
                stmt = stmt.where(Document.source_id == source_id)
            if path_prefix:
                stmt = stmt.where(
                    access.column_under(DocumentLocation.path, access.normalise_prefix(path_prefix))
                )
            if not include_deleted:
                stmt = stmt.where(Document.status == DocumentStatus.ACTIVE.value)
            if cursor:
                stmt = stmt.where(Document.document_id > _decode_cursor(cursor))
            rows = list(s.scalars(stmt.order_by(Document.document_id).limit(limit + 1)))
            more = len(rows) > limit
            rows = rows[:limit]
            return {
                "documents": [_document_payload(s, d) for d in rows],
                "next_cursor": _encode_cursor(rows[-1].document_id) if more else None,
            }

    @router.get("/documents/{document_id}")
    def document(document_id: str, who: access.Principal = Depends(principal)) -> dict[str, Any]:
        with session_factory() as s:
            doc = visible_document(s, who, document_id)
            r = Registry(s)
            payload = _document_payload(s, doc)
            payload["locations"] = [
                {"path": loc.path, "valid_from": _iso(loc.valid_from), "valid_to": _iso(loc.valid_to)}
                for loc in r.location_history(doc.document_id)
            ]
            payload["versions"] = [
                {
                    "version_id": v.version_id,
                    "version": v.sequence,
                    "content_hash": v.content_hash,
                    "size": v.size,
                    "created_at": _iso(v.created_at),
                }
                for v in r.versions(doc.document_id)
            ]
            return payload

    @router.get("/changes")
    def changes(
        after: int = Query(0, ge=0),
        limit: int = Query(500, ge=1, le=5000),
        source_id: str | None = None,
        who: access.Principal = Depends(principal),
    ) -> dict[str, Any]:
        with session_factory() as s:
            E = DocumentEventLog
            stmt = (
                select(E)
                .where(E.id > after, E.event_type.in_(list(CHANGE_TYPES)))
                .where(who.visible(E.source_id, E.path, E.previous_path))
            )
            if source_id:
                stmt = stmt.where(E.source_id == source_id)
            rows = list(s.scalars(stmt.order_by(E.id).limit(limit + 1)))
            more = len(rows) > limit
            rows = rows[:limit]
            out = []
            for e in rows:
                result = e.event_type in (prof.RESULT_READY, prof.RESULT_FAILED)
                if result and (e.detail or {}).get("app_id") != who.app_id:
                    continue  # another app's profile: not this app's business
                item = {
                    "seq": e.id,
                    "type": CHANGE_TYPES[e.event_type],
                    "document_id": e.document_id,
                    "source_id": e.source_id,
                    "path": e.path,
                    "previous_path": e.previous_path,
                    "version_id": e.version_id,
                    "content_hash": e.content_hash,
                    "occurred_at": _iso(e.occurred_at),
                }
                if result:
                    item |= {k: e.detail.get(k) for k in ("profile", "profile_version", "run_id")}
                out.append(item)
            # `next` advances past filtered rows too, so a cursor never stalls.
            return {"changes": out, "next": rows[-1].id if rows else after, "has_more": more}

    @router.get("/folders")
    def folders(
        source_id: str | None = None,
        path: str | None = None,
        who: access.Principal = Depends(principal),
    ) -> dict[str, Any]:
        """One level of the folder tree, for pickers. Empty folders included.

        With no `path`, lists the token's grant roots on the source, so an app
        can start browsing without knowing its own grants.
        """
        granted = sorted(who.source_ids())
        if source_id is None:
            if len(granted) != 1:
                raise HTTPException(400, f"source_id is required; this token reads {granted}")
            source_id = granted[0]
        if source_id not in granted:
            raise HTTPException(404, "no such source")
        roots = sorted(g.path_prefix for g in who.grants if g.source_id == source_id)

        with session_factory() as s:
            if path is None:
                where, children = None, {r: posixpath.basename(r) or "/" for r in roots}
                base = roots
            else:
                where = access.normalise_prefix(path)
                if not who.can_see(source_id, where):
                    raise HTTPException(404, "no such folder")
                children, base = {}, [where]

            folder_paths = []
            doc_paths = []
            for prefix in base:
                folder_paths += s.scalars(
                    select(SourceFolder.path).where(
                        SourceFolder.source_id == source_id,
                        access.column_under(SourceFolder.path, prefix),
                    )
                ).all()
                doc_paths += s.scalars(
                    select(DocumentLocation.path)
                    .join(Document, Document.document_id == DocumentLocation.document_id)
                    .where(
                        Document.source_id == source_id,
                        Document.status == DocumentStatus.ACTIVE.value,
                        DocumentLocation.is_current.is_(True),
                        access.column_under(DocumentLocation.path, prefix),
                    )
                ).all()

            if where is not None:
                # Direct children: tracked folders, plus folders implied by the
                # path of a document further down (some providers list no dirs).
                depth = 0 if where == "/" else where.count("/")
                for p in folder_paths + [posixpath.dirname(d) for d in doc_paths]:
                    parts = p.rstrip("/").split("/")
                    if len(parts) > depth + 1 and access.path_under(p, where):
                        child = "/".join(parts[: depth + 2])
                        if child != where:
                            children[child] = parts[depth + 1]

            def count(prefix: str) -> int:
                return sum(1 for d in doc_paths if access.path_under(d, prefix))

            parent = posixpath.dirname(where) if where not in (None, "/") else None
            if parent is not None and not who.can_see(source_id, parent):
                parent = None
            return {
                "source_id": source_id,
                "path": where,
                "parent": parent,
                "document_count": count(where) if where is not None else len(set(doc_paths)),
                "folders": [
                    {"name": name, "path": child, "document_count": count(child)}
                    for child, name in sorted(children.items())
                ],
            }

    # -- profiles and results --------------------------------------------

    def own_profile(s: Session, who: access.Principal, name: str) -> Any:
        profile = prof.get_profile(s, who.app_id, name)
        if profile is None:
            raise HTTPException(404, f"no profile {name!r} for this app")
        return profile

    def profile_payload(s: Session, profile: Any) -> dict[str, Any]:
        version = prof.current_version(s, profile)
        return {
            "name": profile.name,
            "version": version.definition_hash if version else None,
            "definition": version.definition if version else None,
            "scope": profile.scope,
            "counts": prof.counts(s, profile),
        }

    @router.put("/profiles/{name}")
    def put_profile(
        name: str, body: dict[str, Any] = Body(...), who: access.Principal = Depends(principal)
    ) -> dict[str, Any]:
        with session_factory() as s:
            try:
                profile, version, changed = prof.put_profile(s, who, name, body)
            except prof.ProfileError as exc:
                raise HTTPException(422, str(exc)) from exc
            s.commit()
            payload = profile_payload(s, profile)
            return {"name": name, "version": version.definition_hash, "changed": changed,
                    "scope": payload["scope"], "counts": payload["counts"]}

    @router.get("/profiles/{name}")
    def get_profile(name: str, who: access.Principal = Depends(principal)) -> dict[str, Any]:
        with session_factory() as s:
            return profile_payload(s, own_profile(s, who, name))

    @router.post("/profiles/{name}/backfill")
    def backfill(
        name: str,
        body: dict[str, Any] | None = Body(None),
        who: access.Principal = Depends(principal),
    ) -> dict[str, Any]:
        with session_factory() as s:
            profile = own_profile(s, who, name)
            queued = prof.request_backfill(s, profile, (body or {}).get("path_prefix"))
            s.commit()
            return {"queued": queued}

    @router.get("/documents/{document_id}/results/{name}")
    def result(document_id: str, name: str, who: access.Principal = Depends(principal)) -> dict[str, Any]:
        with session_factory() as s:
            doc = visible_document(s, who, document_id)
            profile = own_profile(s, who, name)
            status, run = prof.document_result(s, profile, doc)
            version = s.get(prof.ProfileVersion, run.profile_version_id) if run else None
            return {"status": status, "run": prof.run_payload(run, version) if run else None}

    @router.get("/documents/{document_id}/content")
    def content(document_id: str, who: access.Principal = Depends(principal)) -> Response:
        with session_factory() as s:
            doc = visible_document(s, who, document_id)
            if doc.status == DocumentStatus.DELETED.value:
                raise HTTPException(410, "the document was deleted from storage")
            src = s.get(Source, doc.source_id)
            if src is None:
                raise HTTPException(410, "the document's source is no longer configured")
            payload = _document_payload(s, doc)
            kind, config, object_id, path = src.kind, dict(src.config), doc.source_object_id, doc.path

        # Storage is read at request time with kb's own credential; nothing is
        # cached, and the app never sees the credential.
        connector = None
        try:
            connector = build_connector(kind, config, secret_store)
            address = addressing_key(connector.capabilities, object_id, path)
            data = connector.get_content(address)
        except Exception as exc:  # noqa: BLE001 — any storage failure is a bad gateway
            raise HTTPException(502, f"could not read the original from storage: {exc}") from exc
        finally:
            close = getattr(connector, "close", None)
            if callable(close):
                close()

        return Response(
            content=data,
            media_type=payload["mime_type"] or "application/octet-stream",
            headers={
                "Content-Disposition": f"inline; filename*=UTF-8''{quote(payload['name'])}",
                "ETag": f'"{payload["content_hash"]}"',
            },
        )

    return router
