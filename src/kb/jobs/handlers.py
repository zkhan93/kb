"""What each job kind actually does.

Handlers are the seam between the generic queue and the platform's real work.
They are thin: build what is needed, call into the core, let exceptions
propagate so the queue can decide retry-or-park.
"""

from __future__ import annotations

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, sessionmaker

from kb import connectors, secrets
from kb.events import EventType, addressing_key
from kb.registry.models import ContentObject, Document, Profile, Source
from kb.registry.store import Registry
from kb.sync import SyncService


def scan_source(payload: dict, session_factory: sessionmaker[Session]) -> None:
    """Run one sync pass for a configured source.

    This is the file-crunching job: sync lists changes, resolves identity, and
    runs the processor DAG for new content. Splitting the heavy per-document
    processing into its own job kind later is a new handler here, not a change
    to the queue or the worker.
    """
    source_id = payload["source_id"]

    with session_factory() as s:
        src = s.get(Source, source_id)
        if src is None:
            # The source was removed between enqueue and run. Not an error —
            # nothing to do, and retrying will not bring it back.
            return
        kind, config = src.kind, dict(src.config or {})

    # Credentials entered in kb's UI live in the encrypted store, so a worker
    # needs it as much as the API does. Without it, a `store:` reference fails.
    connector = connectors.build(kind, config, secrets.default_store())
    try:
        report = SyncService(session_factory).sync(connector, source_id)
    finally:
        closer = getattr(connector, "close", None)
        if callable(closer):
            closer()

    # A file that is new, changed, moved into a profile's scope or restored may
    # be owed an extraction: queue a pass now rather than waiting for the
    # scheduler. A scan that saw nothing change queues nothing, and neither does
    # any scan while no profile is registered.
    changed = any(e.type is not EventType.UNCHANGED for e in report.events)
    if changed:
        with session_factory() as s:
            has_profiles = s.scalar(select(exists().where(Profile.profile_id.is_not(None))))
        if has_profiles:
            from kb.jobs.queue import JobQueue

            JobQueue(session_factory).enqueue("extract", {}, dedup_key="extract")


class _StorageReader:
    """Fetches a document's bytes with kb's own credential, one connector per source."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.store = secrets.default_store()
        self.open: dict[str, object] = {}

    def __call__(self, doc: Document) -> tuple[bytes, str | None]:
        with self.session_factory() as s:
            src = s.get(Source, doc.source_id)
            if src is None:
                raise RuntimeError(f"source {doc.source_id!r} is no longer configured")
            ver = doc.current_version
            content = s.get(ContentObject, ver.content_hash) if ver else None
            kind, config = src.kind, dict(src.config or {})
        connector = self.open.get(doc.source_id)
        if connector is None:
            connector = self.open[doc.source_id] = connectors.build(kind, config, self.store)
        address = addressing_key(connector.capabilities, doc.source_object_id, doc.path)
        return connector.get_content(address), (content.mime_type if content else None)

    def close(self) -> None:
        for connector in self.open.values():
            closer = getattr(connector, "close", None)
            if callable(closer):
                closer()


def extract_owed(payload: dict, session_factory: sessionmaker[Session], providers=None) -> dict:
    """Run every extraction profiles are owed, and announce results."""
    from kb.extraction.profiles import reconcile
    from kb.extraction.providers import default_providers

    reader = _StorageReader(session_factory)
    try:
        report = reconcile(session_factory, reader, providers or default_providers())
    finally:
        reader.close()
    return report.__dict__
