"""What each job kind actually does.

Handlers are the seam between the generic queue and the platform's real work.
They are thin: build what is needed, call into the core, let exceptions
propagate so the queue can decide retry-or-park.
"""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from kb import connectors
from kb.registry.models import Source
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

    connector = connectors.build(kind, config)
    try:
        SyncService(session_factory).sync(connector, source_id)
    finally:
        closer = getattr(connector, "close", None)
        if callable(closer):
            closer()
