"""Tier 1 semantics, via a test double that behaves like Dropbox.

Stable object ids, an incremental change feed, and hashes in listing metadata.
This exercises the code paths the real Dropbox connector will use, including
the specific wrinkle that deletions arrive carrying a path but no object id.

Written before the Dropbox connector on purpose: when the connector lands it
has a specification to satisfy, not just an API to wrap.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from kb.events import Capabilities, ChangeBatch, EventType, SourceDeletion, SourceObservation
from kb.registry.models import Document, DocumentStatus
from kb.registry.store import Registry, create_database
from kb.sync import SyncService


class FakeDeltaConnector:
    """A tier 1 provider: stable ids, delta feed, free hashes."""

    kind = "fake_delta"

    def __init__(self):
        self.objects: dict[str, dict] = {}
        self._pending: list = []
        self._seq = 0

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(
            stable_object_id=True,
            change_feed=True,
            hash_without_download=True,
            permissions=True,
        )

    # -- test-side helpers ------------------------------------------------

    def put(self, object_id: str, path: str, body: str) -> None:
        h = hashlib.sha256(body.encode()).hexdigest()
        rev = f"rev{self._seq}"
        self._seq += 1
        self.objects[object_id] = {"path": path, "body": body, "hash": h, "rev": rev}
        self._pending.append(self._observe(object_id))

    def move(self, object_id: str, new_path: str) -> None:
        """A move keeps the object id and the rev. Only the path changes."""
        self.objects[object_id]["path"] = new_path
        self._pending.append(self._observe(object_id))

    def delete(self, object_id: str) -> None:
        """Mirrors Dropbox: DeletedMetadata carries a path, not an id."""
        obj = self.objects.pop(object_id)
        self._pending.append(SourceDeletion(source_object_id=None, path=obj["path"]))

    def _observe(self, object_id: str) -> SourceObservation:
        o = self.objects[object_id]
        return SourceObservation(
            path=o["path"],
            name=o["path"].rsplit("/", 1)[-1],
            source_object_id=object_id,
            size=len(o["body"]),
            mime_type="text/plain",
            modified_at=datetime.now(tz=UTC),
            etag=o["rev"],
            content_hash=o["hash"],
        )

    # -- connector interface ----------------------------------------------

    def list_changes(self, cursor: str | None = None) -> ChangeBatch:
        obs = [x for x in self._pending if isinstance(x, SourceObservation)]
        dels = [x for x in self._pending if isinstance(x, SourceDeletion)]
        self._pending = []
        return ChangeBatch(
            observations=obs,
            deletions=dels,
            cursor=f"cursor-{self._seq}",
            is_full_snapshot=False,
        )

    def get_object(self, object_id): return self._observe(object_id) if object_id in self.objects else None
    def get_content(self, object_id): return self.objects[object_id]["body"].encode()
    def get_metadata(self, object_id): return dict(self.objects.get(object_id, {}))
    def get_permissions(self, object_id): return {"read": ["owner"]}
    def resolve_path(self, object_id):
        o = self.objects.get(object_id)
        return o["path"] if o else None


@pytest.fixture
def env(tmp_path):
    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    conn = FakeDeltaConnector()
    svc = SyncService(sf)
    svc.register(conn, "dbx-test", "Fake Dropbox")

    class Env:
        connector = conn
        session_factory = sf

        def sync(self):
            return svc.sync(conn, "dbx-test")

        def registry(self):
            return Registry(sf())

    return Env()


def test_capability_tier_is_one(env):
    assert env.connector.capabilities.tier == 1


def test_delta_batch_only_reports_changes(env):
    env.connector.put("id:aaa", "/Finance/tax.pdf", "tax content")
    env.connector.put("id:bbb", "/Legal/lease.pdf", "lease content")
    assert env.sync().counts == {EventType.CREATED.value: 2}

    # Nothing changed, so the delta feed reports nothing at all — not even
    # UNCHANGED events. This is the whole efficiency argument for tier 1.
    assert env.sync().counts == {}


def test_move_resolves_by_object_id_not_heuristics(env):
    env.connector.put("id:aaa", "/Inbox/contract.pdf", "contract body")
    doc_id = env.sync().of_type(EventType.CREATED)[0].document_id

    env.connector.move("id:aaa", "/Legal/contract.pdf")
    report = env.sync()

    assert report.counts == {EventType.MOVED.value: 1}
    ev = report.of_type(EventType.MOVED)[0]
    assert ev.document_id == doc_id
    assert ev.previous_path == "/Inbox/contract.pdf"
    assert report.processed == {}


def test_rename_and_edit_in_one_batch_are_distinct_events(env):
    env.connector.put("id:aaa", "/notes.txt", "version one")
    doc_id = env.sync().of_type(EventType.CREATED)[0].document_id

    # Same object, new name AND new bytes. A stable id lets us report both
    # truthfully; the tier 3 heuristic would degrade this to delete + create.
    env.connector.objects["id:aaa"]["path"] = "/notes-final.txt"
    env.connector.put("id:aaa", "/notes-final.txt", "version two is different")
    report = env.sync()

    types = {e.type for e in report.events}
    assert EventType.RENAMED in types
    assert EventType.CONTENT_CHANGED in types
    assert all(e.document_id == doc_id for e in report.events)

    r = env.registry()
    assert [v.sequence for v in r.versions(doc_id)] == [1, 2]


def test_delete_without_object_id_resolves_by_path(env):
    env.connector.put("id:aaa", "/Housing/lease-2024.pdf", "old lease")
    doc_id = env.sync().of_type(EventType.CREATED)[0].document_id

    env.connector.delete("id:aaa")
    report = env.sync()

    assert report.counts == {EventType.DELETED.value: 1}
    r = env.registry()
    doc = r.s.get(Document, doc_id)
    assert doc.status == DocumentStatus.DELETED.value
    assert r.artifacts_for_document(doc), "tombstone keeps its intelligence"


def test_cross_source_duplicate_reuses_processing(env, tmp_path):
    """The same bytes arriving from a second provider cost nothing to process."""
    body = "shared investor memo"
    env.connector.put("id:aaa", "/A/memo.txt", body)
    env.sync()

    second = FakeDeltaConnector()
    second.put("id:zzz", "/B/memo-copy.txt", body)
    svc = SyncService(env.session_factory)
    svc.register(second, "dbx-second", "Second account")
    report = svc.sync(second, "dbx-second")

    assert EventType.DUPLICATE_LINKED in {e.type for e in report.events}
    doc_id = report.of_type(EventType.CREATED)[0].document_id
    assert report.processed[doc_id].computed == []
    assert report.processed[doc_id].reused == ["extract_text", "summary"]
