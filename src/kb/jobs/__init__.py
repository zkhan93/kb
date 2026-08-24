"""The lightweight background task system.

A durable queue that lives in the same SQLite file as everything else — no
Redis, no Celery, no second service. Jobs survive a restart, retry with
backoff, and are claimed atomically so several worker processes can share the
one database.

Three moving parts:

  * queue.py     — enqueue / claim / ack / fail / reap over a `jobs` table
  * worker.py    — a loop that claims a job and dispatches it to a handler
  * scheduler.py — enqueues periodic scans, deduplicated so they never pile up

The queue is deliberately generic. Today the only job kind is "scan", which
runs one sync pass; splitting heavy per-document processing into its own job
kind later is a new handler, not a new system.
"""

from kb.jobs.queue import JobQueue, JobStatus
from kb.jobs.worker import Worker

__all__ = ["JobQueue", "JobStatus", "Worker"]


def ensure_schema(engine) -> None:
    """Create the jobs table on an existing database.

    Kept out of registry.create_database on purpose: the registry must not
    import jobs (jobs depends on registry, not the other way round). Instead the
    entrypoints that use the queue — the worker, the scheduler, `kb up` — call
    this after opening the database. Importing the model registers Job on the
    shared Base; create_all is idempotent, so this is safe to call repeatedly.
    """
    from kb.jobs import models as _models  # noqa: F401 — registers Job on Base
    from kb.registry.models import Base

    Base.metadata.create_all(engine)
