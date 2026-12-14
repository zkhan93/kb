"""The queue: enqueue, claim, ack, fail, reap.

SQLite has one writer, and no `SELECT … FOR UPDATE SKIP LOCKED`. The claim is
built from what SQLite does give us:

  * WAL + busy_timeout (set in registry.store) turn a contended write into a
    short wait instead of an error;
  * a single `UPDATE … WHERE id = (SELECT … LIMIT 1) RETURNING` is atomic under
    the one-writer rule — two workers cannot claim the same row, because the
    second's write blocks until the first commits and then sees status changed.

That is enough for several worker processes on one machine, which is the whole
target. It is not a distributed queue and does not pretend to be.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from kb.jobs.models import Job, JobStatus


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _backoff(attempts: int) -> timedelta:
    """Exponential, capped. 2^n seconds — 2, 4, 8, … up to five minutes."""
    return timedelta(seconds=min(300, 2 ** attempts))


class JobQueue:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    # -- producer side ----------------------------------------------------

    def enqueue(
        self,
        kind: str,
        payload: dict | None = None,
        *,
        dedup_key: str | None = None,
        priority: int = 0,
        run_after: datetime | None = None,
        max_attempts: int = 5,
    ) -> str | None:
        """Add a job. Returns its id, or None if a dedup_key collision meant an
        equivalent job was already queued or running."""
        job = Job(
            kind=kind,
            payload=payload or {},
            dedup_key=dedup_key,
            priority=priority,
            run_after=run_after or _now(),
            max_attempts=max_attempts,
        )
        with self.session_factory() as s:
            s.add(job)
            try:
                s.commit()
            except IntegrityError:
                # The unique dedup_key already exists. That is the feature, not
                # a failure: an identical job is already pending.
                s.rollback()
                return None
            return job.id

    # -- consumer side ----------------------------------------------------

    def claim(self, worker_id: str, kinds: list[str] | None = None) -> Job | None:
        """Atomically take the next eligible job, or None if there is none.

        Eligible = queued, run_after in the past, of a wanted kind. Ordered by
        priority then age, so the queue is fair and a high-priority job wins.
        """
        now = _now()
        with self.session_factory() as s:
            pick = (
                select(Job.id)
                .where(Job.status == JobStatus.QUEUED.value, Job.run_after <= now)
                .order_by(Job.priority.desc(), Job.run_after, Job.created_at)
                .limit(1)
            )
            if kinds:
                pick = pick.where(Job.kind.in_(kinds))

            # One statement: find the head and claim it. The RETURNING makes the
            # claim observable without a second read racing another worker.
            claimed = (
                update(Job)
                .where(Job.id == pick.scalar_subquery())
                .values(
                    status=JobStatus.RUNNING.value,
                    claimed_by=worker_id,
                    claimed_at=now,
                    attempts=Job.attempts + 1,
                    updated_at=now,
                )
                .returning(Job.id)
            )
            job_id = s.execute(claimed).scalar_one_or_none()
            s.commit()
            if job_id is None:
                return None
            return s.get(Job, job_id)

    def ack(self, job_id: str) -> None:
        now = _now()
        with self.session_factory() as s:
            s.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(status=JobStatus.DONE.value, finished_at=now, updated_at=now,
                        dedup_key=None, last_error=None)
            )
            s.commit()

    def fail(self, job_id: str, error: str) -> None:
        """Record a failure. Retry with backoff until max_attempts, then park
        as FAILED — kept, because a failed job is evidence, not litter."""
        now = _now()
        with self.session_factory() as s:
            job = s.get(Job, job_id)
            if job is None:
                return
            if job.attempts >= job.max_attempts:
                job.status = JobStatus.FAILED.value
                job.finished_at = now
                job.dedup_key = None  # let a fresh equivalent job be queued
            else:
                job.status = JobStatus.QUEUED.value
                job.run_after = now + _backoff(job.attempts)
                job.claimed_by = None
                job.claimed_at = None
            job.last_error = error[:4000]
            job.updated_at = now
            s.commit()

    def reap_stale(self, older_than: timedelta = timedelta(minutes=15)) -> int:
        """Return jobs whose worker died mid-run to the queue.

        A RUNNING job whose claim is older than the visibility timeout is
        assumed abandoned. This is why a killed worker loses no work: the job
        simply becomes claimable again on the next reap.
        """
        cutoff = _now() - older_than
        with self.session_factory() as s:
            rows = list(
                s.scalars(
                    select(Job).where(
                        Job.status == JobStatus.RUNNING.value, Job.claimed_at < cutoff
                    )
                )
            )
            for job in rows:
                job.status = JobStatus.QUEUED.value
                job.claimed_by = None
                job.claimed_at = None
                job.run_after = _now()
                job.last_error = "reclaimed after worker went silent"
            s.commit()
            return len(rows)

    def prune(
        self,
        *,
        keep_done: timedelta = timedelta(days=2),
        keep_failed: timedelta = timedelta(days=30),
    ) -> int:
        """Delete finished jobs past their retention. Returns how many went.

        A finished job is history about the queue, not about the corpus — the
        corpus's own history lives in the registry. Without this the table
        grows for ever: a scan every five minutes per source is 288 rows a
        source a day. Failed jobs are kept far longer, because a failure is the
        evidence someone will come looking for. Queued and running jobs are
        never touched.
        """
        now = _now()
        with self.session_factory() as s:
            done = s.execute(
                delete(Job).where(
                    Job.status == JobStatus.DONE.value, Job.finished_at < now - keep_done
                )
            ).rowcount
            failed = s.execute(
                delete(Job).where(
                    Job.status == JobStatus.FAILED.value, Job.finished_at < now - keep_failed
                )
            ).rowcount
            s.commit()
        return (done or 0) + (failed or 0)

    def last_finished(self, kind: str) -> datetime | None:
        """When a job of this kind last finished, if one is still on record."""
        with self.session_factory() as s:
            return s.scalar(
                select(func.max(Job.finished_at)).where(
                    Job.kind == kind, Job.status == JobStatus.DONE.value
                )
            )

    # -- observability ----------------------------------------------------

    def counts(self) -> dict[str, int]:
        with self.session_factory() as s:
            rows = s.execute(
                text("SELECT status, COUNT(*) FROM jobs GROUP BY status")
            ).all()
            return {status: n for status, n in rows}

    def recent(self, limit: int = 50) -> list[Job]:
        with self.session_factory() as s:
            return list(
                s.scalars(select(Job).order_by(Job.updated_at.desc()).limit(limit))
            )
