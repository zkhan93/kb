"""WebDAV connector, driven against a scripted server.

Uses httpx.MockTransport so the XML parsing, Depth:1 traversal, and capability
declarations are exercised for real without needing a Nextcloud instance. The
scenario that matters most is a rename: `oc:fileid` holds while the path moves,
which is the whole reason this connector declares stable identity.
"""

from __future__ import annotations

import hashlib

import pytest

httpx = pytest.importorskip("httpx")

from kb.connectors.webdav import WebDavConnector, WebDavError  # noqa: E402
from kb.events import Enumeration, EventType, addressing_key  # noqa: E402
from kb.registry.models import Document  # noqa: E402
from kb.registry.store import Registry, create_database  # noqa: E402
from kb.sync import SyncService  # noqa: E402

BASE = "https://cloud.example.test/remote.php/dav/files/alice"
DAV_PREFIX = "/remote.php/dav/files/alice"


def multistatus(entries: list[dict]) -> bytes:
    """Render a PROPFIND 207 body the way Nextcloud does."""
    parts = ['<?xml version="1.0"?>',
             '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">']
    for e in entries:
        props = [f"<d:getetag>&quot;{e['etag']}&quot;</d:getetag>"] if e.get("etag") else []
        if e.get("is_dir"):
            props.append("<d:resourcetype><d:collection/></d:resourcetype>")
        else:
            props.append("<d:resourcetype/>")
            props.append(f"<d:getcontentlength>{e.get('size', 0)}</d:getcontentlength>")
            props.append(f"<d:getcontenttype>{e.get('mime', 'text/plain')}</d:getcontenttype>")
        props.append("<d:getlastmodified>Fri, 21 Aug 2026 10:00:00 GMT</d:getlastmodified>")
        if e.get("fileid"):
            props.append(f"<oc:fileid>{e['fileid']}</oc:fileid>")
        props.append("<oc:permissions>RGDNVW</oc:permissions>")
        parts.append(
            f"<d:response><d:href>{DAV_PREFIX}{e['href']}</d:href>"
            f"<d:propstat><d:prop>{''.join(props)}</d:prop>"
            f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        )
    parts.append("</d:multistatus>")
    return "".join(parts).encode()


class FakeServer:
    """A minimal WebDAV tree addressed by path, as the protocol requires."""

    def __init__(self):
        # path -> (fileid, etag, body) for files; dirs listed separately
        self.files: dict[str, tuple[str, str, bytes]] = {}
        self.dirs: set[str] = {"/"}
        self.gets = 0

    def put(self, path: str, fileid: str, etag: str, body: bytes) -> None:
        self.files[path] = (fileid, etag, body)
        self._ensure_parents(path)

    def move(self, old: str, new: str) -> None:
        """Rename keeps fileid and etag — only the path changes."""
        self.files[new] = self.files.pop(old)
        self._ensure_parents(new)

    def delete(self, path: str) -> None:
        self.files.pop(path, None)

    def dir_etag(self, d: str) -> str:
        """Nextcloud-style propagation.

        A collection's etag reflects every descendant, not just direct children:
        "when a file changes, the etag of every parent folder up to the root
        must also change". Deriving it from the descendant set reproduces that
        faithfully — a constant etag would let the connector skip forever.
        """
        prefix = "/" if d == "/" else d.rstrip("/") + "/"
        parts = [
            f"{p}:{etag}"
            for p, (_fid, etag, _body) in sorted(self.files.items())
            if p.startswith(prefix)
        ]
        if not parts:
            return "empty"
        return hashlib.md5("|".join(parts).encode()).hexdigest()[:12]

    def _ensure_parents(self, path: str) -> None:
        parent = path.rsplit("/", 1)[0] or "/"
        while parent and parent != "/":
            self.dirs.add(parent)
            parent = parent.rsplit("/", 1)[0] or "/"

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            rel = path[len(DAV_PREFIX):] or "/"
            rel = "/" + rel.strip("/") if rel.strip("/") else "/"

            if request.method == "PROPFIND":
                if rel not in self.dirs and rel not in self.files:
                    return httpx.Response(404)
                depth = request.headers.get("Depth", "1")
                is_collection = rel in self.dirs
                entries = [{
                    "href": rel if rel != "/" else "/",
                    "is_dir": is_collection,
                    "fileid": self.files.get(rel, ("dir-" + rel, "", b""))[0],
                    "etag": self.dir_etag(rel) if is_collection else self.files[rel][1],
                }]
                if depth == "1" and rel in self.dirs:
                    prefix = "/" if rel == "/" else rel + "/"
                    for d in sorted(self.dirs):
                        if d != rel and d.startswith(prefix) and "/" not in d[len(prefix):]:
                            entries.append({"href": d, "is_dir": True,
                                            "fileid": "dir-" + d,
                                            "etag": self.dir_etag(d)})
                    for f, (fid, etag, body) in sorted(self.files.items()):
                        if f.startswith(prefix) and "/" not in f[len(prefix):]:
                            entries.append({"href": f, "is_dir": False, "fileid": fid,
                                            "etag": etag, "size": len(body)})
                return httpx.Response(207, content=multistatus(entries))

            if request.method == "GET":
                self.gets += 1
                if rel in self.files:
                    return httpx.Response(200, content=self.files[rel][2])
                return httpx.Response(404)
            return httpx.Response(405)

        return httpx.MockTransport(handler)

    def connector(self, **kw) -> WebDavConnector:
        return WebDavConnector(
            BASE, client=httpx.Client(transport=self.transport(), base_url=BASE), **kw
        )


# -- capabilities ------------------------------------------------------------

def test_nextcloud_has_exact_identity_but_expensive_change_detection():
    caps = FakeServer().connector().capabilities
    assert caps.stable_object_id is True, "oc:fileid survives rename and move"
    assert caps.change_feed is False, "PROPFIND has no since-cursor mechanism"
    assert caps.hash_without_download is False, "no usable hash in listing metadata"
    assert caps.addressable_by_id is False, "WebDAV addresses resources by path only"
    assert caps.tier == 2


def test_generic_server_falls_back_to_content_hashing():
    caps = FakeServer().connector(flavor="generic").capabilities
    assert caps.stable_object_id is False
    assert caps.tier == 3


def test_identity_and_addressing_are_separate_concerns():
    """The bug this capability exists to prevent.

    WebDAV hands out a durable id and then refuses it as a locator, so
    addressing must not simply prefer whichever id is populated.
    """
    caps = FakeServer().connector().capabilities
    assert addressing_key(caps, "12345", "/Docs/a.txt") == "/Docs/a.txt"


# -- listing -----------------------------------------------------------------

def test_recursive_scan_walks_collections_with_depth_one():
    srv = FakeServer()
    srv.put("/Finance/tax.txt", "101", "e1", b"tax body")
    srv.put("/Finance/2025/receipt.txt", "102", "e2", b"receipt body")
    srv.put("/top.txt", "103", "e3", b"top body")

    batch = srv.connector().list_changes()
    files = {o.path: o for o in batch.observations if not o.is_dir}

    assert set(files) == {"/Finance/tax.txt", "/Finance/2025/receipt.txt", "/top.txt"}
    assert batch.is_full_snapshot is True, "no change feed exists"
    assert files["/Finance/tax.txt"].source_object_id == "101"
    assert files["/Finance/tax.txt"].etag == "e1", "quotes stripped"
    assert files["/Finance/tax.txt"].size == len(b"tax body")
    assert files["/Finance/tax.txt"].modified_at is not None
    assert files["/Finance/tax.txt"].content_hash is None, "not available without reading"

    # Folders are emitted so subtree moves can be detected.
    dirs = {o.path for o in batch.observations if o.is_dir}
    assert "/Finance" in dirs and "/Finance/2025" in dirs


def test_a_server_without_fileids_is_rejected_rather_than_silently_wrong():
    """Claiming ids we do not have sends identity down a lookup path with
    nothing to look up, which would read every file as new on every scan."""
    srv = FakeServer()
    srv.put("/a.txt", "", "e1", b"body")          # no oc:fileid
    with pytest.raises(WebDavError, match="flavor"):
        srv.connector(flavor="nextcloud").list_changes()
    # Declared honestly, the same server scans fine.
    assert len(srv.connector(flavor="generic").list_changes().observations) == 1


def test_root_path_scopes_the_scan():
    srv = FakeServer()
    srv.put("/Shared/keep.txt", "1", "e1", b"keep")
    srv.put("/Other/skip.txt", "2", "e2", b"skip")
    batch = srv.connector(root_path="/Shared").list_changes()
    assert [o.path for o in batch.observations if not o.is_dir] == ["/Shared/keep.txt"]


def test_get_content_and_metadata_by_path():
    srv = FakeServer()
    srv.put("/doc.txt", "7", "e1", b"the bytes")
    c = srv.connector()
    assert c.get_content("/doc.txt") == b"the bytes"
    assert c.get_metadata("/doc.txt")["fileid"] == "7"
    assert c.resolve_path("/doc.txt") == "/doc.txt"
    # oc:permissions is the caller's own rights, not an ACL — hence
    # capabilities.permissions is False while this still reports the string.
    assert c.get_permissions("/doc.txt") == {"caller_rights": "RGDNVW"}


def test_authentication_failure_is_explained_not_raw():
    def handler(request):
        return httpx.Response(401)
    c = WebDavConnector(BASE, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(WebDavError, match="app password"):
        c.list_changes()


# -- the whole point: identity through the real engine -----------------------

@pytest.fixture
def wired(tmp_path):
    srv = FakeServer()
    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    svc = SyncService(sf)

    class Wired:
        server = srv
        session_factory = sf
        source_id = "nc"

        @property
        def connector(self):
            """A fresh connector. Cursor state lives in the registry, not here,
            so this is exactly what the orchestrator does each pass."""
            return srv.connector()

        def scan(self):
            c = srv.connector()
            svc.register(c, "nc", "Nextcloud")
            return svc.sync(c, "nc")

        def registry(self):
            return Registry(sf())

    return Wired()


def _cursor(wired) -> dict | None:
    """The cursor the last sync persisted — what the next pass will be handed."""
    with wired.session_factory() as session:
        source = Registry(session).get_source(wired.source_id)
        return (source.cursor or None) if source else None


def test_rename_keeps_identity_because_fileid_holds(wired):
    wired.server.put("/Inbox/lease.txt", "555", "e1", b"lease agreement body")
    first = wired.scan()
    doc_id = first.of_type(EventType.CREATED)[0].document_id

    wired.server.move("/Inbox/lease.txt", "/Inbox/lease-2024.txt")
    report = wired.scan()

    assert report.counts == {EventType.RENAMED.value: 1}
    ev = report.of_type(EventType.RENAMED)[0]
    assert ev.document_id == doc_id, "oc:fileid is why this is exact, not a guess"
    assert ev.previous_path == "/Inbox/lease.txt"
    assert report.processed == {}, "a rename must not re-read the file"


def test_move_across_folders_keeps_identity(wired):
    wired.server.put("/Inbox/deed.txt", "777", "e1", b"deed body")
    doc_id = wired.scan().of_type(EventType.CREATED)[0].document_id

    wired.server.move("/Inbox/deed.txt", "/Legal/deed.txt")
    report = wired.scan()

    assert report.counts == {EventType.MOVED.value: 1}
    assert report.of_type(EventType.MOVED)[0].document_id == doc_id
    r = wired.registry()
    assert [l.path for l in r.location_history(doc_id)] == ["/Inbox/deed.txt", "/Legal/deed.txt"]


def test_edit_produces_a_new_version_via_etag_then_hash(wired):
    wired.server.put("/notes.txt", "888", "e1", b"first draft")
    doc_id = wired.scan().of_type(EventType.CREATED)[0].document_id

    wired.server.put("/notes.txt", "888", "e2", b"second draft, longer")
    report = wired.scan()

    assert report.counts == {EventType.CONTENT_CHANGED.value: 1}
    r = wired.registry()
    assert [v.sequence for v in r.versions(doc_id)] == [1, 2]


def test_unchanged_etag_avoids_reading_the_file(wired):
    """The cheap path, asserted by counting downloads.

    Without a hash in listing metadata the ETag is the only thing standing
    between an idle scan and re-downloading the whole corpus.
    """
    wired.server.put("/big.txt", "999", "e1", b"x" * 5000)
    wired.scan()
    after_first = wired.server.gets
    assert after_first > 0, "the first scan must read the file to hash it"

    report = wired.scan()
    # Better than UNCHANGED: the root marker matched, so the tree was never
    # walked and no events were produced at all.
    assert report.counts == {}
    assert wired.server.gets == after_first, "an unchanged ETag must cost zero downloads"
    assert report.processed == {}


def test_changed_etag_with_identical_bytes_costs_one_read_then_no_version(wired):
    """A touched-but-unmodified file: the ETag moved, the bytes did not.

    We have to read it to find that out — there is no hash in the listing — but
    it must not create a version or re-run a processor.
    """
    wired.server.put("/touched.txt", "222", "e1", b"same bytes")
    doc_id = wired.scan().of_type(EventType.CREATED)[0].document_id
    baseline = wired.server.gets

    wired.server.put("/touched.txt", "222", "e2", b"same bytes")   # new etag only
    report = wired.scan()

    assert wired.server.gets == baseline + 1, "exactly one read to confirm"
    assert report.counts == {EventType.UNCHANGED.value: 1}
    assert len(wired.registry().versions(doc_id)) == 1
    assert report.processed == {}


def test_deletion_is_detected_by_absence_from_the_snapshot(wired):
    wired.server.put("/gone.txt", "111", "e1", b"body")
    doc_id = wired.scan().of_type(EventType.CREATED)[0].document_id

    del wired.server.files["/gone.txt"]
    report = wired.scan()

    assert report.counts == {EventType.DELETED.value: 1}
    r = wired.registry()
    doc = r.s.get(Document, doc_id)
    assert doc.status == "deleted"
    assert r.artifacts_for_document(doc), "tombstone keeps its intelligence"


def test_the_same_bytes_from_nfs_and_webdav_are_processed_once(tmp_path):
    """The requirement that motivated this platform.

    A document sitting on a local NFS mount *and* in OpenCloud must be
    extracted, summarised and embedded exactly once. This is the property no
    other self-hostable tool has: RAGFlow keys derived work on
    (kb_id, connector_id, source_id), so the same PDF in two places is
    embedded twice.
    """
    from kb.connectors.local_folder import LocalFolderConnector
    from kb.events import EventType
    from kb.registry.store import Registry, create_database
    from kb.sync import SyncService

    body = b"Series B term sheet. Valuation 40M pre-money.\n"

    # Source 1: an NFS mount, indexed as a plain directory.
    nfs = tmp_path / "nfs"
    (nfs / "Finance").mkdir(parents=True)
    (nfs / "Finance" / "term-sheet.pdf").write_bytes(body)

    # Source 2: the same document, already filed in OpenCloud.
    server = FakeServer()
    server.put("/Investors/2026/term-sheet.pdf", fileid="00991", etag="e1", body=body)

    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    svc = SyncService(sf)

    local = LocalFolderConnector(nfs)
    svc.register(local, "nfs", "NFS share")
    first = svc.sync(local, "nfs")
    assert first.counts == {EventType.CREATED.value: 1}
    doc_a = first.of_type(EventType.CREATED)[0]
    assert first.processed[doc_a.document_id].computed == ["extract_text", "summary"]

    cloud = server.connector()
    svc.register(cloud, "opencloud", "OpenCloud")
    second = svc.sync(cloud, "opencloud")

    # A distinct document — different provider, different path, its own identity.
    doc_b = second.of_type(EventType.CREATED)[0]
    assert doc_b.document_id != doc_a.document_id
    # ...but the platform recognised the bytes and reused every artifact.
    assert EventType.DUPLICATE_LINKED in {e.type for e in second.events}
    assert second.processed[doc_b.document_id].computed == []
    assert second.processed[doc_b.document_id].reused == ["extract_text", "summary"]

    # One content object, one set of artifacts, reachable from both documents.
    with sf() as s:
        r = Registry(s)
        from kb.registry.models import Document

        a = s.get(Document, doc_a.document_id)
        b = s.get(Document, doc_b.document_id)
        assert a.current_version.content_hash == b.current_version.content_hash
        ids_a = {art.id for art in r.artifacts_for_document(a)}
        ids_b = {art.id for art in r.artifacts_for_document(b)}
        assert ids_a == ids_b and len(ids_a) == 2


def test_opencloud_is_recognised_as_id_bearing():
    """OpenCloud/oCIS expose oc:fileid on the /dav/spaces endpoint.

    The id embeds the space (`storageid$spaceid!opaqueid`), so it is durable
    within a space and mints afresh across one — cross-space MOVE is refused by
    both storage drivers. Hash pairing covers that boundary.
    """
    caps = FakeServer().connector(flavor="opencloud").capabilities
    assert caps.stable_object_id is True
    assert caps.change_feed is False


def test_a_provider_native_hash_is_refused_not_stored(tmp_path):
    """Identity must never be keyed on a provider's own hash algorithm.

    Dropbox reports a 4 MiB block-tree of SHA-256 digests; Graph offers only
    quickXorHash; Nextcloud's oc:checksums may be SHA1 or MD5. Any of those
    landing in content_objects.content_hash would fork the namespace, so the
    same bytes from two providers would get two content objects and two sets of
    artifacts — defeating the whole point.
    """
    import pytest

    from kb.events import Capabilities, ChangeBatch, SourceObservation
    from kb.registry.store import create_database
    from kb.sync import SyncService

    class BadConnector:
        kind = "bad"

        @property
        def capabilities(self):
            return Capabilities(
                stable_object_id=True, change_feed=True, hash_without_download=True
            )

        def list_changes(self, cursor=None):
            return ChangeBatch(
                observations=[
                    SourceObservation(
                        path="/a.pdf",
                        name="a.pdf",
                        source_object_id="id:1",
                        size=4,
                        etag="rev1",
                        # A bare Dropbox-style digest, with no algorithm tag.
                        content_hash="a1b2c3d4e5f6",
                    )
                ],
                cursor={"c": 1},
            )

        def get_object(self, oid): return None
        def get_content(self, oid): return b"data"
        def get_metadata(self, oid): return {}
        def get_permissions(self, oid): return None
        def resolve_path(self, oid): return "/a.pdf"

    _, sf = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    conn = BadConnector()
    svc = SyncService(sf)
    svc.register(conn, "bad", "bad")

    with pytest.raises(ValueError, match="non-canonical content hash"):
        svc.sync(conn, "bad")


def test_an_unchanged_tree_costs_one_request_and_deletes_nothing(wired):
    """The whole point of etag propagation — and its safety property.

    An unchanged root marker means every descendant is unchanged, so we walk
    nothing. Critically, walking nothing must not read as "everything is gone":
    the batch reports PARTIAL with no scopes, so absence is evidence of nothing.
    """
    wired.server.put("/Finance/a.pdf", "1", "e1", b"aaa")
    wired.server.put("/Finance/b.pdf", "2", "e2", b"bbb")
    wired.server.put("/Legal/c.pdf", "3", "e3", b"ccc")
    first = wired.scan()
    assert first.counts == {EventType.CREATED.value: 3}

    batch = wired.connector.list_changes(_cursor(wired))
    assert batch.enumeration is Enumeration.PARTIAL
    assert batch.scopes == [], "we enumerated nothing, so nothing is covered"
    assert batch.observations == []

    report = wired.scan()
    assert report.counts == {}, "no events at all"

    r = wired.registry()
    assert len(r.active_documents(wired.source_id)) == 3, "nothing tombstoned"


def test_only_the_changed_subtree_is_walked(wired):
    """A change in one folder must not cost a walk of its siblings."""
    wired.server.put("/Finance/a.pdf", "1", "e1", b"aaa")
    wired.server.put("/Legal/c.pdf", "3", "e3", b"ccc")
    wired.scan()

    # Touch one file. Its folder's etag propagates; the sibling's does not.
    wired.server.put("/Finance/a.pdf", "1", "e1-v2", b"aaa-changed")

    batch = wired.connector.list_changes(_cursor(wired))
    assert batch.enumeration is Enumeration.PARTIAL
    walked = {p.rstrip("/") for p in batch.scopes}
    assert "/Finance" in walked
    assert "/Legal" not in walked, "an unchanged sibling must be skipped"

    observed = {o.path for o in batch.observations if not o.is_dir}
    assert observed == {"/Finance/a.pdf"}

    # And the skipped document survives, because /Legal was never covered.
    report = wired.scan()
    assert report.counts == {EventType.CONTENT_CHANGED.value: 1}
    r = wired.registry()
    assert len(r.active_documents(wired.source_id)) == 2


def test_a_deletion_inside_a_walked_subtree_is_still_detected(wired):
    """Skipping must not cost correctness where we did look."""
    wired.server.put("/Finance/a.pdf", "1", "e1", b"aaa")
    wired.server.put("/Finance/b.pdf", "2", "e2", b"bbb")
    wired.server.put("/Legal/c.pdf", "3", "e3", b"ccc")
    wired.scan()

    wired.server.delete("/Finance/b.pdf")
    report = wired.scan()

    # /Finance was walked, so its surviving sibling is observed and reported
    # UNCHANGED, and the missing one is deleted. /Legal was skipped entirely,
    # so its document produces no event at all — the two are distinguishable,
    # which is exactly what the enumeration model buys.
    assert report.counts == {
        EventType.DELETED.value: 1,
        EventType.UNCHANGED.value: 1,
    }
    deleted = report.of_type(EventType.DELETED)
    assert [e.previous_path for e in deleted] == ["/Finance/b.pdf"]
    assert [e.path for e in report.of_type(EventType.UNCHANGED)] == ["/Finance/a.pdf"]

    r = wired.registry()
    assert len(r.active_documents(wired.source_id)) == 2


# -- interruption, on the provider this was built for ------------------------

def test_an_interrupted_first_scan_does_not_re_download(wired):
    """The reason the hash ledger exists, measured in GETs.

    WebDAV reports no usable hash in its listing, so every file costs a
    download to identify. Without somewhere durable to keep the answer, a scan
    killed near the end starts from zero — which on a real corpus is the
    difference between minutes and hours.
    """
    for i in range(6):
        wired.server.put(f"/Docs/f{i}.txt", str(100 + i), f"e{i}", f"body {i}".encode())

    class Killed(RuntimeError):
        pass

    connector = wired.server.connector()
    svc = SyncService(wired.session_factory)
    svc.register(connector, "nc", "Nextcloud")

    # Die partway through hashing.
    real_get = connector.get_content
    budget = {"left": 3}

    def limited(address):
        if budget["left"] == 0:
            raise Killed("killed mid-scan")
        budget["left"] -= 1
        return real_get(address)

    connector.get_content = limited
    with pytest.raises(Killed):
        svc.sync(connector, "nc")

    downloaded_before = wired.server.gets
    assert downloaded_before == 3

    # Resume with a fresh connector, as the orchestrator would.
    resumed = wired.server.connector()
    report = svc.sync(resumed, "nc")

    assert report.hashes_reused == 3, "the three hashes the killed pass committed"
    assert report.counts == {EventType.CREATED.value: 6}

    # Three downloads to finish hashing, then six for processing: the resumed
    # pass never re-reads a file it had already hashed.
    #
    # Those six are a separate, known waste — the processors download content
    # that hashing has already read in this same pass. Artifacts are keyed by
    # content hash rather than by document, so the fix is to process while the
    # bytes are in hand; it is pinned here so the number moves visibly when it
    # is fixed.
    assert wired.server.gets == downloaded_before + 3 + 6

    # And an idle pass afterwards reads nothing and lists once.
    idle = wired.server.connector()
    quiet = svc.sync(idle, "nc")
    assert quiet.hashed == 0
