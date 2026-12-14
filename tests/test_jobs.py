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
from kb.credentials import CredentialRef
from kb.events import Capabilities
from kb.registry.models import Source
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
    (job,) = [j for j in q.recent(10) if j.kind == "scan"]
    assert job.payload["source_id"] == "nc"
    assert job.dedup_key == "scan:nc"


def test_a_scan_job_can_resolve_credentials_set_in_the_ui(tmp_path, monkeypatch):
    """A `store:` credential must resolve in a worker, not only in the API."""
    from kb.jobs import handlers
    from kb.secrets import MemorySecretStore

    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    with sf() as s:
        Registry(s).register_source(
            "nc", "webdav", "Nextcloud", Capabilities(),
            config={"base_url": "https://cloud.invalid/dav", "password_ref": "store:nc.password"},
        )
        s.commit()

    store = MemorySecretStore({"nc.password": "app-password"})
    seen = {}

    def fake_build(kind, config, secret_store=None):
        seen["password"] = (
            CredentialRef.parse(config["password_ref"]).resolve(secret_store)
        )
        raise RuntimeError("stop before any network")

    monkeypatch.setattr(handlers.secrets, "default_store", lambda: store)
    monkeypatch.setattr(handlers.connectors, "build", fake_build)
    with pytest.raises(RuntimeError, match="stop before any network"):
        handlers.scan_source({"source_id": "nc"}, sf)
    assert seen["password"] == "app-password"


def test_scheduler_survives_a_source_scanned_in_an_earlier_process(tmp_path):
    """SQLite returns stored datetimes naive; `now` is aware. Regression for a
    crash in `kb up` once any source had been scanned."""
    url = f"sqlite:///{tmp_path/'kb.db'}"
    _, sf = create_database(url)
    with sf() as s:
        src = Registry(s).register_source(
            "nc", "local_folder", "x", Capabilities(), config={"refresh_seconds": 15}
        )
        src.last_synced_at = datetime.now(tz=UTC) - timedelta(seconds=60)
        s.commit()

    engine, fresh = create_database(url)  # a new process: values come from disk
    ensure_schema(engine)
    with fresh() as s:
        loaded = s.get(Source, "nc").last_synced_at
    assert loaded.tzinfo is not None
    assert Scheduler(fresh).tick() == 1


def test_re_registering_with_config_updates_it(tmp_path):
    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    with sf() as s:
        Registry(s).register_source("nc", "local_folder", "x", Capabilities(), config={"root": "/a"})
        Registry(s).register_source("nc", "local_folder", "x", Capabilities(), config={"root": "/a", "refresh_seconds": 15})
        Registry(s).register_source("nc", "local_folder", "x", Capabilities())  # no config: unchanged
        s.commit()
    with sf() as s:
        assert s.get(Source, "nc").config == {"root": "/a", "refresh_seconds": 15}


# -- queue hygiene: extraction only when owed, finished jobs pruned ------------

_TOKENS: dict[str, str] = {}


def _register_profile(sf, name="medvault.labs", prompt="Read it."):
    """Register (or re-register, as a new version) a profile for one app."""
    from kb import access
    from kb.extraction import profiles

    key = str(sf.kw["bind"].url)
    if key not in _TOKENS:
        with sf() as s:
            _, _TOKENS[key] = access.issue(s, "medvault", [access.Grant.parse("nc:/Medical")])
            s.commit()
    tok = _TOKENS[key]
    with sf() as s:
        who = access.authenticate(s, tok)
        profiles.put_profile(s, who, name, {
            "schema": {"type": "object", "properties": {"t": {"type": "string"}}},
            "prompt": {"user": prompt},
            "model": {"provider": "mock"},
        })
        s.commit()
    return tok


@pytest.fixture
def hygiene(tmp_path):
    url = f"sqlite:///{tmp_path/'kb.db'}"
    engine, sf = create_database(url)
    ensure_schema(engine)
    with sf() as s:
        Registry(s).register_source("nc", "local_folder", "nc", Capabilities(),
                                    config={"refresh_seconds": 0})
        s.commit()

    class H:
        pass

    h = H()
    h.url, h.sf = url, sf
    h.queue = JobQueue(sf)

    def reopen():
        # A fresh engine, as a new process would have: values come from disk.
        engine2, sf2 = create_database(url)
        ensure_schema(engine2)
        return sf2

    h.reopen = reopen
    return h


def extract_jobs(sf):
    with sf() as s:
        return s.query(Job).filter(Job.kind == "extract").count()


def test_no_profiles_means_no_extraction_jobs_at_all(hygiene):
    """The bug: an extract job every 15 seconds with nothing to extract."""
    sched = Scheduler(hygiene.sf)
    for _ in range(20):
        sched.tick()
    assert extract_jobs(hygiene.sf) == 0


def test_with_a_profile_extraction_runs_once_then_waits_for_a_reason(hygiene):
    _register_profile(hygiene.sf)
    sched = Scheduler(hygiene.reopen())

    sched.tick()
    assert extract_jobs(hygiene.sf) == 1, "never run under this profile: run now"
    job = hygiene.queue.claim("w", kinds=["extract"])
    hygiene.queue.ack(job.id)

    for _ in range(10):
        sched.tick()
    assert extract_jobs(hygiene.sf) == 1, "nothing changed: no new pass"


def test_a_backfill_request_queues_a_pass(hygiene):
    from kb.extraction import profiles
    from kb.registry.models import Profile

    _register_profile(hygiene.sf)
    sched = Scheduler(hygiene.sf)
    sched.tick()
    hygiene.queue.ack(hygiene.queue.claim("w", kinds=["extract"]).id)

    with hygiene.sf() as s:
        profiles.request_backfill(s, s.query(Profile).one(), None)
        s.commit()
    sched.tick()
    assert extract_jobs(hygiene.sf) == 2


def test_a_changed_profile_queues_a_pass(hygiene):
    _register_profile(hygiene.sf)
    sched = Scheduler(hygiene.sf)
    sched.tick()
    hygiene.queue.ack(hygiene.queue.claim("w", kinds=["extract"]).id)

    _register_profile(hygiene.sf, prompt="Read it more carefully.")  # new version
    sched.tick()
    assert extract_jobs(hygiene.sf) == 2


def test_the_safety_net_runs_a_pass_after_ten_quiet_minutes(hygiene):
    from kb.jobs import scheduler as sched_mod

    _register_profile(hygiene.sf)
    sched = Scheduler(hygiene.sf)
    sched.tick()
    hygiene.queue.ack(hygiene.queue.claim("w", kinds=["extract"]).id)

    later = datetime.now(tz=UTC) + sched_mod.EXTRACT_SAFETY_NET + timedelta(seconds=1)
    assert sched.extraction_due(later) is True


def test_prune_keeps_recent_and_failed_and_unfinished_jobs(hygiene):
    q = hygiene.queue
    now = datetime.now(tz=UTC)
    ids = {name: q.enqueue("scan", {"n": name}) for name in
           ("old_done", "new_done", "old_failed", "very_old_failed", "queued", "running")}
    for name in ("old_done", "new_done", "old_failed", "very_old_failed", "running"):
        with hygiene.sf() as s:
            job = s.get(Job, ids[name])
            job.status = {"old_done": "done", "new_done": "done", "old_failed": "failed",
                          "very_old_failed": "failed", "running": "running"}[name]
            job.finished_at = {"old_done": now - timedelta(days=3), "new_done": now - timedelta(hours=1),
                               "old_failed": now - timedelta(days=3),
                               "very_old_failed": now - timedelta(days=31), "running": None}[name]
            s.commit()

    removed = JobQueue(hygiene.reopen()).prune()

    with hygiene.sf() as s:
        left = {j.payload["n"] for j in s.query(Job)}
    assert removed == 2
    assert left == {"new_done", "old_failed", "queued", "running"}


def test_the_scheduler_prunes_at_most_hourly(hygiene, monkeypatch):
    calls = []
    sched = Scheduler(hygiene.sf)
    monkeypatch.setattr(sched.queue, "prune", lambda: calls.append(1) or 0)
    for _ in range(5):
        sched.tick()
    assert len(calls) == 1


def test_a_scan_that_changed_nothing_queues_no_extraction(hygiene, tmp_path, monkeypatch):
    from kb.jobs import handlers
    from kb.secrets import MemorySecretStore

    root = tmp_path / "files"
    root.mkdir()
    (root / "a.txt").write_text("hello")
    with hygiene.sf() as s:
        Registry(s).register_source("local", "local_folder", "local", Capabilities(),
                                    config={"root": str(root)})
        s.commit()
    monkeypatch.setattr(handlers.secrets, "default_store", lambda: MemorySecretStore({}))

    handlers.scan_source({"source_id": "local"}, hygiene.sf)
    assert extract_jobs(hygiene.sf) == 0, "new file, but no profiles registered"

    _register_profile(hygiene.sf)
    handlers.scan_source({"source_id": "local"}, hygiene.sf)
    assert extract_jobs(hygiene.sf) == 0, "profiles exist, but nothing changed"

    (root / "b.txt").write_text("new")
    handlers.scan_source({"source_id": "local"}, hygiene.sf)
    assert extract_jobs(hygiene.sf) == 1, "a change with profiles registered queues a pass"
