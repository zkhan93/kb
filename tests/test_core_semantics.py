"""The M1 exit test, verbatim from VISION.md.

    upload    -> indexed
    rename    -> intelligence retained
    move      -> intelligence retained
    edit      -> new version, reprocessed
    delete    -> tombstone
    restore   -> history retained
    duplicate -> processing reused

These are the semantics that every other tool gets wrong, and the reason this
project builds sync before retrieval. If they hold, PageIndex and vector search
genuinely are plugins.
"""

from __future__ import annotations

import pytest

from kb.events import EventType
from kb.registry.models import Document, DocumentStatus


def test_upload_is_indexed(env):
    env.write("Finance/tax-2025.txt", "Annual tax return for 2025.\nTotal due: 4210.")
    report = env.sync()

    assert report.counts == {EventType.CREATED.value: 1}
    created = report.of_type(EventType.CREATED)[0]

    r = env.registry()
    doc = r.s.get(Document, created.document_id)
    assert doc.status == DocumentStatus.ACTIVE.value
    assert doc.path == "/Finance/tax-2025.txt"
    assert len(r.versions(doc.document_id)) == 1

    # Processing ran, and produced both artifacts in dependency order.
    result = report.processed[created.document_id]
    assert result.computed == ["extract_text", "summary"]


def test_second_sync_is_a_no_op(env):
    env.write("a.txt", "hello")
    env.sync()
    report = env.sync()

    assert report.counts == {EventType.UNCHANGED.value: 1}
    assert report.processed == {}


def test_rename_retains_intelligence(env):
    p = env.write("Finance/invoice.txt", "Invoice 001\nAmount 500")
    first = env.sync()
    doc_id = first.of_type(EventType.CREATED)[0].document_id

    r = env.registry()
    artifacts_before = {a.id for a in r.artifacts_for_document(r.s.get(Document, doc_id))}
    assert artifacts_before

    p.rename(p.parent / "invoice-renamed.txt")
    report = env.sync()

    assert report.counts == {EventType.RENAMED.value: 1}
    ev = report.of_type(EventType.RENAMED)[0]
    assert ev.document_id == doc_id, "identity must survive a rename"
    assert ev.previous_path == "/Finance/invoice.txt"
    assert ev.path == "/Finance/invoice-renamed.txt"

    # No reprocessing was triggered, and the artifacts are still reachable.
    assert report.processed == {}
    r2 = env.registry()
    doc = r2.s.get(Document, doc_id)
    assert {a.id for a in r2.artifacts_for_document(doc)} == artifacts_before
    assert len(r2.versions(doc_id)) == 1, "a rename must not create a version"


def test_move_retains_intelligence_and_records_history(env):
    p = env.write("Inbox/lease.txt", "Lease agreement 2024")
    first = env.sync()
    doc_id = first.of_type(EventType.CREATED)[0].document_id

    dest = env.root / "Legal" / "lease.txt"
    dest.parent.mkdir(parents=True, exist_ok=True)
    p.rename(dest)
    report = env.sync()

    assert report.counts == {EventType.MOVED.value: 1}
    ev = report.of_type(EventType.MOVED)[0]
    assert ev.document_id == doc_id
    assert ev.previous_path == "/Inbox/lease.txt"
    assert ev.path == "/Legal/lease.txt"
    assert report.processed == {}

    # Location history is append-only: we can still answer "where was it?".
    r = env.registry()
    history = r.location_history(doc_id)
    assert [h.path for h in history] == ["/Inbox/lease.txt", "/Legal/lease.txt"]
    assert history[0].is_current is False and history[0].valid_to is not None
    assert history[1].is_current is True


def test_edit_creates_a_new_version_and_reprocesses(env):
    p = env.write("notes.txt", "Draft one")
    first = env.sync()
    doc_id = first.of_type(EventType.CREATED)[0].document_id
    r = env.registry()
    hash_v1 = r.versions(doc_id)[0].content_hash

    p.write_text("Draft two, substantially revised")
    report = env.sync()

    assert report.counts == {EventType.CONTENT_CHANGED.value: 1}
    ev = report.of_type(EventType.CONTENT_CHANGED)[0]
    assert ev.document_id == doc_id, "an edit is not a new document"

    r2 = env.registry()
    versions = r2.versions(doc_id)
    assert [v.sequence for v in versions] == [1, 2]
    assert versions[0].is_current is False and versions[1].is_current is True
    assert versions[0].content_hash == hash_v1
    assert versions[1].content_hash != hash_v1

    # New bytes, so processors actually ran again.
    assert report.processed[doc_id].computed == ["extract_text", "summary"]


def test_delete_leaves_a_tombstone_with_intelligence_intact(env):
    p = env.write("Housing/lease-2024.txt", "Old lease")
    first = env.sync()
    doc_id = first.of_type(EventType.CREATED)[0].document_id

    p.unlink()
    report = env.sync()

    assert report.counts == {EventType.DELETED.value: 1}
    ev = report.of_type(EventType.DELETED)[0]
    assert ev.previous_path == "/Housing/lease-2024.txt"

    r = env.registry()
    doc = r.s.get(Document, doc_id)
    assert doc is not None, "we never DELETE FROM documents"
    assert doc.status == DocumentStatus.DELETED.value
    assert doc.deleted_at is not None
    # "Where did that old lease go?" is still answerable.
    assert [h.path for h in r.location_history(doc_id)] == ["/Housing/lease-2024.txt"]
    assert r.artifacts_for_document(doc), "intelligence survives the tombstone"


def test_restore_reactivates_the_same_document(env):
    p = env.write("passport.txt", "Passport renewal details")
    first = env.sync()
    doc_id = first.of_type(EventType.CREATED)[0].document_id

    p.unlink()
    env.sync()

    p.write_text("Passport renewal details")
    report = env.sync()

    assert report.counts == {EventType.RESTORED.value: 1}
    ev = report.of_type(EventType.RESTORED)[0]
    assert ev.document_id == doc_id, "a restore must not mint a new identity"

    r = env.registry()
    doc = r.s.get(Document, doc_id)
    assert doc.status == DocumentStatus.ACTIVE.value
    assert doc.deleted_at is None
    assert len(r.versions(doc_id)) == 1, "restoring identical bytes adds no version"


def test_duplicate_reuses_processing(env):
    body = "Quarterly report\nRevenue up 12 percent"
    env.write("Reports/q1.txt", body)
    first = env.sync()
    assert first.counts == {EventType.CREATED.value: 1}

    # The same bytes at a second path — the cross-provider case, simulated.
    env.write("Archive/q1-copy.txt", body)
    report = env.sync()

    assert report.counts == {
        EventType.CREATED.value: 1,
        EventType.DUPLICATE_LINKED.value: 1,
        EventType.UNCHANGED.value: 1,
    }
    dup = report.of_type(EventType.DUPLICATE_LINKED)[0]
    new_doc_id = report.of_type(EventType.CREATED)[0].document_id
    assert dup.document_id == new_doc_id

    # Every processor was a cache hit: identical content is never re-processed.
    result = report.processed[new_doc_id]
    assert result.computed == []
    assert result.reused == ["extract_text", "summary"]


def test_repeated_syncs_do_not_accumulate_event_log_noise(env):
    """The event log records history, not sync activity.

    A scan-based source re-lists every file on every pass. If each pass wrote
    an Unchanged row per document, the log would grow without bound and the
    events that matter would be unfindable.
    """
    env.write("a.txt", "content")
    doc_id = env.sync().of_type(EventType.CREATED)[0].document_id

    for _ in range(5):
        report = env.sync()
        assert report.counts == {EventType.UNCHANGED.value: 1}, "still reported"

    r = env.registry()
    logged = [e.event_type for e in r.events_for(doc_id)]
    assert logged == [EventType.CREATED.value], f"log should hold only history, got {logged}"


def test_an_empty_listing_never_wipes_the_corpus(env):
    """A transient empty listing must cost a sync cycle, not the corpus.

    Every scan-based sync engine either has this guard or has had this outage.
    Onyx #1161 records 976 documents deleted when a network connection dropped;
    FSCrawler swallows a listing failure and feeds the partial result straight
    into a deletion decision. We had the same bug.
    """
    from kb.events import ChangeBatch, Enumeration
    from kb.identity import SuspiciousDeletionError

    for n in range(30):
        env.write(f"Finance/doc{n}.txt", f"investor document {n}")
    assert env.sync().counts == {EventType.CREATED.value: 30}

    # A mount not ready, an auth blip, a provider returning 200 with no items.
    env.connector.list_changes = lambda cursor=None: ChangeBatch(
        observations=[], deletions=[], cursor={"scanned": "x"},
        enumeration=Enumeration.COMPLETE
    )
    with pytest.raises(SuspiciousDeletionError, match="no observations at all"):
        env.sync()

    # Nothing was committed: the corpus and the cursor are untouched.
    r = env.registry()
    assert len(r.active_documents("local-test")) == 30


def test_a_plausible_bulk_deletion_is_refused_until_confirmed(env):
    """Even a non-empty listing cannot delete most of the corpus by surprise."""
    from kb.identity import SuspiciousDeletionError

    for n in range(30):
        env.write(f"docs/doc{n}.txt", f"body {n}")
    env.sync()

    for n in range(25):
        (env.root / "docs" / f"doc{n}.txt").unlink()
    with pytest.raises(SuspiciousDeletionError, match="limit 25%"):
        env.sync()

    r = env.registry()
    assert len(r.active_documents("local-test")) == 30, "refused, so nothing changed"


def test_a_small_deletion_still_works(env):
    """The guard must not block ordinary deletions."""
    for n in range(30):
        env.write(f"docs/doc{n}.txt", f"body {n}")
    env.sync()

    (env.root / "docs" / "doc0.txt").unlink()
    (env.root / "docs" / "doc1.txt").unlink()
    report = env.sync()
    assert report.counts[EventType.DELETED.value] == 2
