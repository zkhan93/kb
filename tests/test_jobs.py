"""The background queue: durable, atomic claim, retry, dedup, reap.

Uses a real SQLite file (not :memory:), because the whole point is several
connections sharing one database, and :memory: gives each connection its own.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kb.jobs import ensure_schema
from kb.jobs.models import Job, JobStatus
from kb.jobs.queue import JobQueue
from kb.jobs.scheduler import Scheduler
from kb.jobs.worker import Worker
from kb.registry.store import Registry, create_database


@pytest.fixture
def q(tmp_path):
    engine, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    ensure_schema(engine)
    queue = JobQueue(sf)
    queue.session_factory = sf
    return queue


# -- queue mechanics ---------------------------------------------------------

def test_enqueue_then_claim_then_ack(q):
    job_id = q.enqueue("scan", {"source_id": "nc"})
    assert job_id is not None
    assert q.counts() == {JobStatus.QUEUED.value: 1}

    claimed = q.claim("w1")
    assert claimed is not None
    assert claimed.id == job_id
    assert claimed.status == JobStatus.RUNNING.value
    assert claimed.claimed_by == "w1"
    assert claimed.attempts == 1

    q.ack(job_id)
    assert q.counts() == {JobStatus.DONE.value: 1}
    assert q.claim("w1") is None, "an acked job is not re-claimable"


def test_claim_is_atomic_no_double_delivery(q):
    q.enqueue("scan", {"source_id": "a"})
    first = q.claim("w1")
    second = q.claim("w2")
    assert first is not None
    assert second is None, "two workers must never hold the same job"


def test_priority_and_age_ordering(q):
    q.enqueue("scan", {"source_id": "old"})
    q.enqueue("scan", {"source_id": "urgent"}, priority=10)
    q.enqueue("scan", {"source_id": "newer"})
    assert q.claim("w1").payload["source_id"] == "urgent", "priority wins"
    assert q.claim("w1").payload["source_id"] == "old", "then oldest first"


def test_dedup_key_prevents_piling_up(q):
    first = q.enqueue("scan", {"source_id": "nc"}, dedup_key="scan:nc")
    second = q.enqueue("scan", {"source_id": "nc"}, dedup_key="scan:nc")
    assert first is not None
    assert second is None, "an equivalent job is already pending"
    assert q.counts() == {JobStatus.QUEUED.value: 1}

    # Once the first completes, the key frees up and a fresh one can queue.
    q.ack(first)
    third = q.enqueue("scan", {"source_id": "nc"}, dedup_key="scan:nc")
    assert third is not None


def test_run_after_hides_a_job_until_its_time(q):
    later = datetime.now(tz=UTC) + timedelta(hours=1)
    q.enqueue("scan", {"source_id": "future"}, run_after=later)
    assert q.claim("w1") is None, "not eligible until run_after"


def test_failure_retries_with_backoff_then_parks(q):
    job_id = q.enqueue("scan", {"source_id": "flaky"}, max_attempts=2)

    q.claim("w1")
    q.fail(job_id, "boom")
    with q.session_factory() as s:
        job = s.get(Job, job_id)
        assert job.status == JobStatus.QUEUED.value, "first failure retries"
        assert job.run_after > datetime.now(tz=UTC).replace(tzinfo=job.run_after.tzinfo), \
            "retry is delayed by backoff"
        assert "boom" in job.last_error
        # make it eligible again for the test
        job.run_after = datetime.now(tz=UTC)
        s.commit()

    q.claim("w1")
    q.fail(job_id, "boom again")
    with q.session_factory() as s:
        job = s.get(Job, job_id)
        assert job.status == JobStatus.FAILED.value, "exhausted retries park as FAILED"
        assert job.finished_at is not None


def test_reap_returns_a_dead_workers_job(q):
    job_id = q.enqueue("scan", {"source_id": "orphan"})
    q.claim("dead-worker")

    # Nothing reclaimed while the claim is fresh.
    assert q.reap_stale(timedelta(minutes=15)) == 0
    assert q.claim("w2") is None

    # Age the claim past the timeout.
    with q.session_factory() as s:
        s.get(Job, job_id).claimed_at = datetime.now(tz=UTC) - timedelta(hours=1)
        s.commit()

    assert q.reap_stale(timedelta(minutes=15)) == 1
    reclaimed = q.claim("w2")
    assert reclaimed is not None and reclaimed.id == job_id


# -- worker dispatch ---------------------------------------------------------

def test_worker_dispatches_to_handler_and_acks(q):
    seen = []

    def handler(payload, _sf):
        seen.append(payload["source_id"])

    q.enqueue("scan", {"source_id": "nc"})
    worker = Worker(q.session_factory, {"scan": handler}, worker_id="t")

    assert worker.run_one() is True
    assert seen == ["nc"]
    assert q.counts() == {JobStatus.DONE.value: 1}
    assert worker.run_one() is False, "queue drained"


def test_worker_records_a_raising_handler_as_a_failure(q):
    def boom(_payload, _sf):
        raise RuntimeError("handler exploded")

    q.enqueue("scan", {"source_id": "x"}, max_attempts=1)
    worker = Worker(q.session_factory, {"scan": boom}, worker_id="t")
    worker.run_one()

    job = q.recent(1)[0]
    assert job.status == JobStatus.FAILED.value
    assert "handler exploded" in job.last_error


def test_worker_parks_a_job_it_has_no_handler_for(q):
    q.enqueue("unknown_kind", {}, max_attempts=1)
    # Worker only advertises "scan", so it should not even claim unknown_kind.
    worker = Worker(q.session_factory, {"scan": lambda *_: None}, worker_id="t")
    assert worker.run_one() is False, "a worker never claims a kind it cannot handle"


# -- scheduler ---------------------------------------------------------------

def test_scheduler_enqueues_due_sources_once(q):
    with q.session_factory() as s:
        r = Registry(s)
        from kb.events import Capabilities

        r.register_source("nc", "webdav", "NC", Capabilities(), config={"refresh_seconds": 60})
        r.register_source("off", "webdav", "Off", Capabilities(), config={"refresh_seconds": 0})
        s.commit()

    sched = Scheduler(q.session_factory)

    # Never-synced source is due; the opted-out one is not.
    assert sched.tick() == 1
    # Second tick before the scan runs: dedup means no pile-up.
    assert sched.tick() == 0
    job = q.recent(1)[0]
    assert job.payload["source_id"] == "nc"
    assert job.dedup_key == "scan:nc"
