"""Interrupting a scan.

A first scan over a real corpus is long, and things that take an hour get
killed: a laptop sleeps, uvicorn's reloader restarts on a saved file, someone
hits Ctrl-C. What matters is what the next attempt has to do again.

The expensive work is bytes: hashing reads every file once, and each processor
reads it again. These tests pin what survives an interruption at each stage,
and — just as important — what deliberately does not.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from sqlalchemy import select

from kb.events import EventType
from kb.registry.models import Document, HashLedger
from kb.registry.store import Registry


class Boom(RuntimeError):
    """Stands in for the process going away."""


class Flaky:
    """A connector that dies after N content reads, counting as it goes.

    It also strips the content hash out of its listings, which is what makes it
    a faithful stand-in for the providers that matter here. `local_folder`
    reports a hash directly — a local read is cheap — but WebDAV, Dropbox and
    Graph do not, so their hashes cost a download each and are exactly the work
    an interrupted scan must not throw away.
    """

    def __init__(self, inner, die_after: int | None = None, report_hashes: bool = False):
        self.inner = inner
        self.die_after = die_after
        self.report_hashes = report_hashes
        self.reads = 0

    kind = property(lambda self: self.inner.kind)
    capabilities = property(lambda self: self.inner.capabilities)

    def list_changes(self, cursor):
        batch = self.inner.list_changes(cursor)
        if self.report_hashes:
            return batch
        return replace(
            batch,
            observations=[replace(o, content_hash=None) for o in batch.observations],
        )

    def get_content(self, address):
        if self.die_after is not None and self.reads >= self.die_after:
            raise Boom("killed mid-scan")
        self.reads += 1
        return self.inner.get_content(address)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def corpus(env):
    for i in range(6):
        env.write(f"Docs/file{i}.txt", f"document number {i}\nwith a body")
    return env


def ledger(env, source_id="local-test"):
    with env.session_factory() as s:
        return {
            row.address: row.content_hash
            for row in s.scalars(
                select(HashLedger).where(HashLedger.source_id == source_id)
            )
        }


def documents(env):
    with env.session_factory() as s:
        return list(s.scalars(select(Document)))


# -- stage 1: hashing ---------------------------------------------------------

def test_hashes_survive_an_interruption_and_are_not_recomputed(corpus):
    """The stage that moves bytes commits per file, so nothing read is lost."""
    flaky = Flaky(corpus.connector, die_after=3)
    with pytest.raises(Boom):
        corpus.svc.sync(flaky, "local-test")

    # Three files were read, and all three hashes are on disk.
    assert flaky.reads == 3
    assert len(ledger(corpus)) == 3
    # Identity is all-or-nothing, so nothing is tracked yet.
    assert documents(corpus) == []

    # The second attempt reads only what the first never got to.
    resumed = Flaky(corpus.connector)
    report = corpus.svc.sync(resumed, "local-test")

    assert report.hashes_reused == 3, "the three hashes already computed"
    assert report.hashed == 3, "only the remaining three files were read"
    assert report.resumed is True
    assert report.counts == {EventType.CREATED.value: 6}


def test_an_unchanged_second_pass_reads_no_bytes_at_all(corpus):
    corpus.svc.sync(Flaky(corpus.connector), "local-test")

    second = Flaky(corpus.connector)
    report = corpus.svc.sync(second, "local-test")

    assert second.reads == 0, "an idle pass must not touch a single file"
    assert report.hashed == 0
    assert report.counts == {EventType.UNCHANGED.value: 6}


def test_an_edited_file_is_rehashed_and_the_rest_are_not(corpus):
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    corpus.write("Docs/file2.txt", "edited body, different length")

    flaky = Flaky(corpus.connector)
    report = corpus.svc.sync(flaky, "local-test")

    assert report.hashed == 1, "the etag changed for exactly one file"
    assert report.hashes_reused == 5
    assert report.counts[EventType.CONTENT_CHANGED.value] == 1


# -- stage 2: identity, deliberately atomic -----------------------------------

def test_identity_is_all_or_nothing(corpus, monkeypatch):
    """The one stage that must NOT be resumable.

    Deletions are inferred from absence, so applying half a listing would
    tombstone documents that are merely in the half we never reached. Partial
    identity is not progress, it is corruption.
    """
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    before = {d.document_id for d in documents(corpus)}
    corpus.write("Docs/new.txt", "a seventh file")

    def explode(*args, **kwargs):
        raise Boom("killed between apply and commit")

    monkeypatch.setattr(Registry, "save_cursor", explode)
    with pytest.raises(Boom):
        corpus.svc.sync(Flaky(corpus.connector), "local-test")

    monkeypatch.undo()
    assert {d.document_id for d in documents(corpus)} == before, "no half-applied pass"
    # But its hash was still computed and kept — that stage had already finished.
    assert len(ledger(corpus)) == 7


# -- stage 3: processing, reconciled ------------------------------------------

def test_processing_interrupted_is_repaired_by_the_next_pass(corpus):
    """Artifacts are committed per document, and the gap is re-driven.

    Processing runs after the identity transaction commits, so an interruption
    here leaves documents recorded but unprocessed — and the next pass sees no
    change to trigger them. Driving off "what is missing" closes that hole.
    """
    # Hash everything first, so the reads that follow are processing reads only.
    corpus.svc.sync(Flaky(corpus.connector), "local-test", process=False)
    assert all(len(r.artifacts) == 0 for r in artifacts_per_doc(corpus))

    flaky = Flaky(corpus.connector, die_after=2)
    with pytest.raises(Boom):
        corpus.svc.sync(flaky, "local-test")

    done = [r for r in artifacts_per_doc(corpus) if r.artifacts]
    assert 0 < len(done) < 6, "some documents processed, not all"

    report = corpus.svc.sync(Flaky(corpus.connector), "local-test")

    assert report.backfilled > 0, "the unprocessed documents were picked up"
    assert all(len(r.artifacts) == 2 for r in artifacts_per_doc(corpus))


def test_a_deleted_artifact_is_recomputed_without_any_change(corpus):
    """The same mechanism repairs loss that no sync caused."""
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    with corpus.session_factory() as s:
        registry = Registry(s)
        doc = registry.active_documents("local-test")[0]
        for artifact in registry.artifacts_for_document(doc):
            s.delete(artifact)
        s.commit()
        orphaned = doc.document_id

    report = corpus.svc.sync(Flaky(corpus.connector), "local-test")

    assert report.backfilled == 1
    assert orphaned in report.processed
    with corpus.session_factory() as s:
        registry = Registry(s)
        doc = s.get(Document, orphaned)
        assert len(registry.artifacts_for_document(doc)) == 2


class DocArtifacts:
    def __init__(self, document_id, artifacts):
        self.document_id = document_id
        self.artifacts = artifacts


def artifacts_per_doc(env, source_id="local-test"):
    with env.session_factory() as s:
        registry = Registry(s)
        return [
            DocArtifacts(d.document_id, registry.artifacts_for_document(d))
            for d in registry.active_documents(source_id)
        ]


# -- the ledger is a cache, and stays small -----------------------------------

def test_the_ledger_holds_one_row_per_live_file(corpus):
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    assert len(ledger(corpus)) == 6

    # An edit replaces the row rather than adding one: this is a cache of the
    # current bytes, not a history.
    corpus.write("Docs/file0.txt", "changed")
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    assert len(ledger(corpus)) == 6

    (corpus.root / "Docs" / "file1.txt").unlink()
    corpus.svc.sync(Flaky(corpus.connector), "local-test")
    assert len(ledger(corpus)) == 5, "pruned on a complete enumeration"


def test_a_hash_is_never_remembered_without_an_etag_to_validate_it(env):
    """A cached hash with nothing to check it against is a wrong answer waiting."""
    with env.session_factory() as s:
        registry = Registry(s)
        registry.remember_hash("local-test", "/a.txt", None, "sha256:abc")
        s.commit()
    assert ledger(env) == {}

    with env.session_factory() as s:
        registry = Registry(s)
        registry.remember_hash("local-test", "/a.txt", "etag-1", "sha256:abc")
        s.commit()
    assert ledger(env) == {"/a.txt": "sha256:abc"}

    with env.session_factory() as s:
        registry = Registry(s)
        assert registry.cached_hash("local-test", "/a.txt", "etag-1") == "sha256:abc"
        assert registry.cached_hash("local-test", "/a.txt", "etag-2") is None
        assert registry.cached_hash("local-test", "/a.txt", None) is None
