"""The worker loop: claim a job, run its handler, ack or fail.

A handler is `(payload: dict, session_factory) -> None`. Raising is how a
handler reports failure; the queue decides retry-or-park. Handlers must be
idempotent, because at-least-once is the honest delivery guarantee — a worker
can die after finishing the work but before the ack, and the job will run again.

Run several of these as separate processes for parallel file-crunching; the
queue's atomic claim keeps them from treading on each other.
"""

from __future__ import annotations

import os
import signal
import sys
import time
import traceback
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from kb.jobs.queue import JobQueue

Handler = Callable[[dict, "sessionmaker[Session]"], None]


class Worker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        handlers: dict[str, Handler],
        *,
        worker_id: str | None = None,
        idle_sleep: float = 1.0,
        reap_every: float = 60.0,
    ) -> None:
        self.session_factory = session_factory
        self.handlers = handlers
        self.queue = JobQueue(session_factory)
        self.worker_id = worker_id or f"worker-{os.getpid()}"
        self.idle_sleep = idle_sleep
        self.reap_every = reap_every
        self._stop = False
        self._last_reap = 0.0

    def stop(self, *_a) -> None:
        """Finish the current job, then exit. Wired to SIGTERM/SIGINT so a
        container stop is graceful rather than a killed job."""
        self._stop = True

    def install_signal_handlers(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)

    def run_one(self) -> bool:
        """Claim and run a single job. True if one ran, False if the queue was
        empty. Exposed separately so tests can drive the loop deterministically."""
        job = self.queue.claim(self.worker_id, kinds=list(self.handlers))
        if job is None:
            return False

        handler = self.handlers.get(job.kind)
        if handler is None:
            # Nothing here can run it — do not spin on it forever.
            self.queue.fail(job.id, f"no handler for kind {job.kind!r}")
            return True

        try:
            handler(job.payload, self.session_factory)
        except Exception:  # noqa: BLE001 — a handler failure must not kill the worker
            self.queue.fail(job.id, traceback.format_exc())
        else:
            self.queue.ack(job.id)
        return True

    def run_forever(self) -> None:
        self.install_signal_handlers()
        print(f"{self.worker_id} up, handling: {', '.join(sorted(self.handlers))}",
              file=sys.stderr)
        while not self._stop:
            now = time.monotonic()
            if now - self._last_reap > self.reap_every:
                self.queue.reap_stale()
                self._last_reap = now
            if not self.run_one():
                time.sleep(self.idle_sleep)
        print(f"{self.worker_id} stopped", file=sys.stderr)


def default_handlers() -> dict[str, Handler]:
    """Wire job kinds to what they do. Kept here so the worker module is the one
    place that knows the catalogue of background work."""
    from kb.jobs.handlers import extract_owed, scan_source

    return {"scan": scan_source, "extract": extract_owed}


def main() -> int:
    """`python -m kb.jobs.worker` — one worker process."""
    from kb import env
    from kb.registry.store import create_database

    env.load()
    url = os.environ.get("KB_DATABASE_URL", "sqlite:///kb.db")
    from kb.jobs import ensure_schema

    engine, sf = create_database(url)
    ensure_schema(engine)
    Worker(sf, default_handlers()).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
