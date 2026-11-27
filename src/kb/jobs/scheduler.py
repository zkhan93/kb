"""The scheduler: enqueue periodic scans, deduplicated.

Deliberately dumb. Every tick it enqueues a scan for each configured source
whose refresh interval has elapsed, using a dedup_key so a slow scan never
stacks up behind ten copies of itself. It holds no state of its own beyond what
is already in the database, so it can be killed and restarted freely.

Per-source cadence comes from the source config (`refresh_seconds`), falling
back to a global default. A source can opt out with refresh_seconds <= 0.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from kb.jobs.queue import JobQueue
from kb.registry.models import Source

DEFAULT_REFRESH_SECONDS = 300


class Scheduler:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        tick_seconds: float = 15.0,
        default_refresh: int = DEFAULT_REFRESH_SECONDS,
    ) -> None:
        self.session_factory = session_factory
        self.queue = JobQueue(session_factory)
        self.tick_seconds = tick_seconds
        self.default_refresh = default_refresh
        self._stop = False

    def stop(self, *_a) -> None:
        self._stop = True

    def _due(self, src: Source, now: datetime) -> bool:
        refresh = int((src.config or {}).get("refresh_seconds", self.default_refresh))
        if refresh <= 0:
            return False  # opted out of automatic scanning
        if src.last_synced_at is None:
            return True   # never scanned
        age = (now - src.last_synced_at).total_seconds()
        return age >= refresh

    def tick(self) -> int:
        """Enqueue scans for all due sources. Returns how many were enqueued.

        The dedup_key means a source already queued or mid-scan is skipped, so
        calling this every 15s while a scan takes 5 minutes enqueues once, not
        twenty times.
        """
        now = datetime.now(tz=UTC)
        enqueued = 0
        with self.session_factory() as s:
            sources = list(s.scalars(select(Source)))
        for src in sources:
            if self._due(src, now):
                job_id = self.queue.enqueue(
                    "scan",
                    {"source_id": src.id},
                    dedup_key=f"scan:{src.id}",
                )
                if job_id is not None:
                    enqueued += 1
        # Profiles registered or backfills requested since the last pass. A
        # pass with nothing owed reads a few rows and calls no model. Not
        # counted: the return value is scans enqueued.
        self.queue.enqueue("extract", {}, dedup_key="extract")
        return enqueued

    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        print(f"scheduler up, tick={self.tick_seconds}s", file=sys.stderr)
        while not self._stop:
            n = self.tick()
            if n:
                print(f"scheduler enqueued {n} scan(s)", file=sys.stderr)
            # Sleep in short slices so a stop signal is honoured promptly.
            slept = 0.0
            while slept < self.tick_seconds and not self._stop:
                time.sleep(min(1.0, self.tick_seconds - slept))
                slept += 1.0
        print("scheduler stopped", file=sys.stderr)


def main() -> int:
    """`python -m kb.jobs.scheduler` — one scheduler process."""
    from kb import env
    from kb.registry.store import create_database

    env.load()
    url = os.environ.get("KB_DATABASE_URL", "sqlite:///kb.db")
    from kb.jobs import ensure_schema

    engine, sf = create_database(url)
    ensure_schema(engine)
    Scheduler(sf).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
