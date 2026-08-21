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

from kb.events import (
    Capabilities,
    ChangeBatch,
    Enumeration,
    EventType,
    SourceDeletion,
    SourceObservation,
    canonical_hash,
)
from kb.registry.models import Document, DocumentStatus
from kb.registry.store import Registry, create_database
from kb.sync import SyncService


class FakeDeltaConnector:
    """A tier 1 provider: stable ids, delta feed, free hashes."""

    kind = "fake_delta"

    def __init__(self):
        self.objects: dict[str, dict] = {}
        self.folders: dict[str, dict] = {}
        self._pending: list = []
        self._seq = 0

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(
            stable_object_id=True,
            change_feed=True,
            hash_without_download=True,
            permissions=True,
            addressable_by_id=True,
        )

    # -- test-side helpers ------------------------------------------------

    def put(self, object_id: str, path: str, body: str) -> None:
        h = canonical_hash(body.encode())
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

    def put_folder(self, object_id: str, path: str) -> None:
        self.folders[object_id] = {"path": path}
        self._pending.append(self._observe_folder(object_id))

    def move_folder(self, object_id: str, new_path: str) -> None:
        """Emit the folder entry and NOTHING for its descendants.

        This is the behaviour both Dropbox and Graph actually exhibit, and the
        reason folder identity has to be tracked: the provider silently changes
        the path of every document underneath.
        """
        old_path = self.folders[object_id]["path"]
        self.folders[object_id]["path"] = new_path
        for o in self.objects.values():
            if o["path"].startswith(old_path.rstrip("/") + "/"):
                o["path"] = new_path.rstrip("/") + o["path"][len(old_path.rstrip("/")):]
        for fid, f in self.folders.items():
            if fid != object_id and f["path"].startswith(old_path.rstrip("/") + "/"):
                f["path"] = new_path.rstrip("/") + f["path"][len(old_path.rstrip("/")):]
        self._pending.append(self._observe_folder(object_id))

    def delete_folder(self, object_id: str) -> None:
        """One path-only tombstone. No descendant tombstones, no type tag."""
        folder = self.folders.pop(object_id)
        prefix = folder["path"].rstrip("/") + "/"
        for oid in [k for k, v in self.objects.items() if v["path"].startswith(prefix)]:
            del self.objects[oid]
        for fid in [k for k, v in self.folders.items() if v["path"].startswith(prefix)]:
            del self.folders[fid]
        self._pending.append(SourceDeletion(source_object_id=None, path=folder["path"]))

    def _observe_folder(self, object_id: str) -> SourceObservation:
        path = self.folders[object_id]["path"]
        return SourceObservation(
            path=path,
            name=path.rstrip("/").rsplit("/", 1)[-1],
            source_object_id=object_id,
            is_dir=True,
        )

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

    def list_changes(self, cursor: dict | None = None) -> ChangeBatch:
        obs = [x for x in self._pending if isinstance(x, SourceObservation)]
        dels = [x for x in self._pending if isinstance(x, SourceDeletion)]
        self._pending = []
        return ChangeBatch(
            observations=obs,
            deletions=dels,
            cursor={"delta": f"cursor-{self._seq}"},
            enumeration=Enumeration.DELTA,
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


def test_folder_rename_moves_the_entire_subtree(env):
    """The finding that broke the first draft of the core.

    Providers report a folder rename as a single entry and emit nothing for its
    descendants. Without folder identity tracking, every document underneath
    keeps a path that no longer exists.
    """
    env.connector.put_folder("id:F", "/Projects")
    env.connector.put_folder("id:G", "/Projects/Alpha")
    env.connector.put("id:1", "/Projects/Alpha/spec.txt", "spec body")
    env.connector.put("id:2", "/Projects/Alpha/budget.txt", "budget body")
    env.connector.put("id:3", "/Elsewhere/untouched.txt", "untouched")
    first = env.sync()
    ids = {e.path: e.document_id for e in first.of_type(EventType.CREATED)}
    assert len(ids) == 3

    # One folder entry. No descendant entries at all.
    env.connector.move_folder("id:F", "/Archive/Projects")
    report = env.sync()

    moved = report.of_type(EventType.MOVED)
    assert len(moved) == 2, "both descendants must be rebased"
    by_new = {e.path: e for e in moved}
    assert set(by_new) == {
        "/Archive/Projects/Alpha/spec.txt",
        "/Archive/Projects/Alpha/budget.txt",
    }
    # Identity preserved, cause recorded, nothing reprocessed.
    assert by_new["/Archive/Projects/Alpha/spec.txt"].document_id == ids["/Projects/Alpha/spec.txt"]
    assert by_new["/Archive/Projects/Alpha/spec.txt"].previous_path == "/Projects/Alpha/spec.txt"
    assert all(e.detail["cause"] == "ancestor folder moved" for e in moved)
    assert report.processed == {}

    # The unrelated document is untouched.
    r = env.registry()
    other = r.s.get(Document, ids["/Elsewhere/untouched.txt"])
    assert other.path == "/Elsewhere/untouched.txt"


def test_nested_folder_rename_after_ancestor_move(env):
    """A subfolder rename must resolve against the ancestor's *new* path."""
    env.connector.put_folder("id:F", "/Projects")
    env.connector.put_folder("id:G", "/Projects/Alpha")
    env.connector.put("id:1", "/Projects/Alpha/spec.txt", "spec")
    doc_id = env.sync().of_type(EventType.CREATED)[0].document_id

    env.connector.move_folder("id:F", "/Archive")
    env.sync()
    env.connector.move_folder("id:G", "/Archive/Beta")
    report = env.sync()

    moved = report.of_type(EventType.MOVED)
    assert len(moved) == 1
    assert moved[0].document_id == doc_id
    assert moved[0].previous_path == "/Archive/Alpha/spec.txt"
    assert moved[0].path == "/Archive/Beta/spec.txt"


def test_folder_delete_cascades_to_every_descendant(env):
    """A folder tombstone carries a path, no id, and no file/folder tag.

    The provider will not tell us about the documents underneath, so the
    engine has to work out that they are all gone.
    """
    env.connector.put_folder("id:F", "/Housing")
    env.connector.put_folder("id:G", "/Housing/2024")
    env.connector.put("id:1", "/Housing/2024/lease.txt", "lease body")
    env.connector.put("id:2", "/Housing/deed.txt", "deed body")
    env.connector.put("id:3", "/Other/keep.txt", "keep body")
    first = env.sync()
    ids = {e.path: e.document_id for e in first.of_type(EventType.CREATED)}

    env.connector.delete_folder("id:F")
    report = env.sync()

    deleted = report.of_type(EventType.DELETED)
    assert len(deleted) == 2, "both descendants must be tombstoned"
    assert {e.previous_path for e in deleted} == {
        "/Housing/2024/lease.txt",
        "/Housing/deed.txt",
    }

    r = env.registry()
    for path in ("/Housing/2024/lease.txt", "/Housing/deed.txt"):
        doc = r.s.get(Document, ids[path])
        assert doc.status == DocumentStatus.DELETED.value
        assert r.artifacts_for_document(doc), "tombstones keep their intelligence"
    assert r.s.get(Document, ids["/Other/keep.txt"]).status == DocumentStatus.ACTIVE.value
