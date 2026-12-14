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
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from kb.jobs.queue import JobQueue
from kb.registry.models import BackfillRequest, Profile, ProfileVersion, Source

DEFAULT_REFRESH_SECONDS = 300

#: With profiles registered, an extraction pass runs at least this often even
#: when nothing visibly changed — the safety net for a run whose worker died.
EXTRACT_SAFETY_NET = timedelta(minutes=10)

#: Finished jobs are deleted at most this often; see JobQueue.prune.
PRUNE_EVERY = 3600.0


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
        self._last_prune: float | None = None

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
        # Not counted: the return value is scans enqueued.
        if self.extraction_due(now):
            self.queue.enqueue("extract", {}, dedup_key="extract")
        self._maybe_prune()
        return enqueued

    def extraction_due(self, now: datetime) -> bool:
        """Whether an extraction pass could have anything to do.

        It used to be queued on every tick, which with no profiles at all
        meant 5,760 pointless jobs a day. Now it is queued only when there can
        be work: profiles exist, and a backfill is waiting, a profile version is
        newer than the last pass, or the safety net has elapsed. New and
        changed files trigger a pass from the scan that found them, not here.
        """
        with self.session_factory() as s:
            if not s.scalar(select(exists().where(Profile.profile_id.is_not(None)))):
                return False
            if s.scalar(select(exists().where(BackfillRequest.done_at.is_(None)))):
                return True
            newest_version = s.scalar(select(func.max(ProfileVersion.created_at)))
        last = self.queue.last_finished("extract")
        if last is None:
            return True
        if newest_version is not None and newest_version > last:
            return True
        return now - last >= EXTRACT_SAFETY_NET

    def _maybe_prune(self) -> None:
        clock = time.monotonic()
        if self._last_prune is not None and clock - self._last_prune < PRUNE_EVERY:
            return
        self._last_prune = clock
        removed = self.queue.prune()
        if removed:
            print(f"scheduler pruned {removed} finished job(s)", file=sys.stderr)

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
