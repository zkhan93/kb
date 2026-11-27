"""The app contract (docs/core-design.md §5): scoped tokens, documents,
changes, originals. What MedVault codes against."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from kb import access  # noqa: E402
from kb.api.app import create_app  # noqa: E402
from kb.registry.models import Source  # noqa: E402


@pytest.fixture
def kb(env):
    env.write("Medical/Ammi/lab-march.pdf", "%PDF-1.4 lab results for Ammi")
    env.write("Medical/Abba/rx.pdf", "%PDF-1.4 prescription")
    env.write("Identity/passport.jpg", "not medical")
    env.write("medical/lowercase.pdf", "a different folder on a case-sensitive server")
    env.sync()
    with env.session_factory() as s:
        # The content endpoint builds a connector from stored config, as it
        # would for a real WebDAV source.
        s.get(Source, "local-test").config = {"root": str(env.root)}
        s.commit()

    def token(*grants: str, name: str = "medvault") -> str:
        with env.session_factory() as s:
            _, tok = access.issue(s, name, [access.Grant.parse(g) for g in grants])
            s.commit()
        return tok

    class KB:
        client = TestClient(create_app(env.session_factory))
        issue = staticmethod(token)

        @staticmethod
        def get(url: str, tok: str, **params):
            return KB.client.get(url, params=params, headers={"Authorization": f"Bearer {tok}"})

    KB.env = env
    return KB


def paths(resp) -> list[str]:
    return sorted(d["path"] for d in resp.json()["documents"])


def test_a_token_is_required_and_must_be_valid(kb):
    assert kb.client.get("/v1/documents").status_code == 401
    assert kb.get("/v1/documents", "kbapp_nope_nope").status_code == 401


def test_documents_are_limited_to_the_grant(kb):
    tok = kb.issue("local-test:/Medical")
    assert paths(kb.get("/v1/documents", tok)) == [
        "/Medical/Abba/rx.pdf",
        "/Medical/Ammi/lab-march.pdf",
    ]


def test_grants_are_case_sensitive_like_storage(kb):
    tok = kb.issue("local-test:/medical")
    assert paths(kb.get("/v1/documents", tok)) == ["/medical/lowercase.pdf"]


def test_document_fields_match_the_contract(kb):
    tok = kb.issue("local-test:/Medical/Ammi")
    (doc,) = kb.get("/v1/documents", tok).json()["documents"]
    assert set(doc) == {
        "document_id", "source_id", "path", "name", "status", "content_hash",
        "mime_type", "size", "version_id", "version", "modified_at", "deleted_at",
    }
    assert doc["name"] == "lab-march.pdf"
    assert doc["status"] == "active"
    assert doc["content_hash"].startswith("sha256:")
    assert doc["version"] == 1


def test_path_prefix_narrows_within_the_grant_but_never_widens(kb):
    tok = kb.issue("local-test:/Medical")
    assert paths(kb.get("/v1/documents", tok, path_prefix="/Medical/Ammi")) == [
        "/Medical/Ammi/lab-march.pdf"
    ]
    assert paths(kb.get("/v1/documents", tok, path_prefix="/Identity")) == []


def test_pagination_walks_every_document_once(kb):
    tok = kb.issue("local-test:/")
    seen, cursor = [], None
    while True:
        params = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        body = kb.get("/v1/documents", tok, **params).json()
        seen += [d["document_id"] for d in body["documents"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 4


def test_a_document_outside_the_grant_is_not_found_not_forbidden(kb):
    everything = kb.issue("local-test:/", name="admin-view")
    passport = next(
        d for d in kb.get("/v1/documents", everything).json()["documents"]
        if d["path"] == "/Identity/passport.jpg"
    )
    tok = kb.issue("local-test:/Medical")
    for suffix in ("", "/content"):
        assert kb.get(f"/v1/documents/{passport['document_id']}{suffix}", tok).status_code == 404


def test_detail_carries_history(kb):
    tok = kb.issue("local-test:/Medical")
    doc = kb.get("/v1/documents", tok, path_prefix="/Medical/Ammi").json()["documents"][0]
    (kb.env.root / "Medical/Ammi/lab-march.pdf").rename(kb.env.root / "Medical/Ammi/2026-03 lab.pdf")
    kb.env.sync()
    detail = kb.get(f"/v1/documents/{doc['document_id']}", tok).json()
    assert detail["path"] == "/Medical/Ammi/2026-03 lab.pdf"
    assert [loc["path"] for loc in detail["locations"]] == [
        "/Medical/Ammi/lab-march.pdf",
        "/Medical/Ammi/2026-03 lab.pdf",
    ]
    assert len(detail["versions"]) == 1


def test_original_bytes_stream_through_kb(kb):
    tok = kb.issue("local-test:/Medical")
    doc = kb.get("/v1/documents", tok, path_prefix="/Medical/Ammi").json()["documents"][0]
    resp = kb.get(f"/v1/documents/{doc['document_id']}/content", tok)
    assert resp.status_code == 200
    assert resp.content == b"%PDF-1.4 lab results for Ammi"
    assert resp.headers["etag"] == f'"{doc["content_hash"]}"'
    assert "lab-march.pdf" in resp.headers["content-disposition"]


def test_a_deleted_document_is_gone_not_missing(kb):
    tok = kb.issue("local-test:/Medical")
    doc = kb.get("/v1/documents", tok, path_prefix="/Medical/Abba").json()["documents"][0]
    (kb.env.root / "Medical/Abba/rx.pdf").unlink()
    kb.env.sync()
    assert kb.get(f"/v1/documents/{doc['document_id']}/content", tok).status_code == 410
    assert paths(kb.get("/v1/documents", tok, path_prefix="/Medical/Abba")) == []
    listed = kb.get("/v1/documents", tok, path_prefix="/Medical/Abba", include_deleted=True)
    assert [d["status"] for d in listed.json()["documents"]] == ["deleted"]


def test_changes_replay_from_zero_and_resume_from_a_cursor(kb):
    tok = kb.issue("local-test:/Medical")
    first = kb.get("/v1/changes", tok).json()
    assert sorted((c["type"], c["path"]) for c in first["changes"]) == [
        ("created", "/Medical/Abba/rx.pdf"),
        ("created", "/Medical/Ammi/lab-march.pdf"),
    ]
    (kb.env.root / "Medical/Ammi/lab-march.pdf").write_text("%PDF-1.4 corrected results")
    kb.env.sync()
    later = kb.get("/v1/changes", tok, after=first["next"]).json()
    assert [(c["type"], c["path"]) for c in later["changes"]] == [
        ("changed", "/Medical/Ammi/lab-march.pdf")
    ]
    assert kb.get("/v1/changes", tok, after=later["next"]).json()["changes"] == []


def test_changes_never_leak_bookkeeping_or_other_paths(kb):
    tok = kb.issue("local-test:/Medical")
    kb.env.write("Identity/copy-of-lab.pdf", "%PDF-1.4 lab results for Ammi")  # a duplicate
    kb.env.sync()
    types = {c["type"] for c in kb.get("/v1/changes", tok).json()["changes"]}
    assert types <= {"created", "changed", "renamed", "moved", "deleted", "restored"}
    assert all(
        (c["path"] or c["previous_path"]).startswith("/Medical/")
        for c in kb.get("/v1/changes", tok).json()["changes"]
    )


def test_moving_out_of_scope_is_reported_as_leaving(kb):
    tok = kb.issue("local-test:/Medical")
    start = kb.get("/v1/changes", tok).json()["next"]
    (kb.env.root / "Identity/old-rx.pdf").parent.mkdir(exist_ok=True)
    (kb.env.root / "Medical/Abba/rx.pdf").rename(kb.env.root / "Identity/old-rx.pdf")
    kb.env.sync()
    (change,) = kb.get("/v1/changes", tok, after=start).json()["changes"]
    assert change["type"] == "moved"
    assert change["previous_path"] == "/Medical/Abba/rx.pdf"
    assert change["path"] == "/Identity/old-rx.pdf"  # outside the grant: it left scope
    # …and the document itself is no longer readable.
    assert kb.get(f"/v1/documents/{change['document_id']}", tok).status_code == 404


def test_sources_list_only_granted_sources(kb):
    tok = kb.issue("local-test:/Medical", "local-test:/Identity")
    (src,) = kb.get("/v1/sources", tok).json()["sources"]
    assert src["source_id"] == "local-test"
    assert src["grants"] == ["/Identity", "/Medical"]


def test_a_revoked_token_stops_working(kb):
    tok = kb.issue("local-test:/Medical")
    assert kb.get("/v1/documents", tok).status_code == 200
    with kb.env.session_factory() as s:
        assert access.revoke(s, "medvault")
        s.commit()
    assert kb.get("/v1/documents", tok).status_code == 401


def test_the_app_api_writes_only_its_own_profiles(kb):
    # From the OpenAPI spec: FastAPI wraps included routers, so `app.routes`
    # does not list /v1 at all.
    writes = {
        (method.upper(), path)
        for path, ops in kb.client.app.openapi()["paths"].items()
        if path.startswith("/v1")
        for method in ops
        if method.upper() != "GET"
    }
    assert writes == {("PUT", "/v1/profiles/{name}"), ("POST", "/v1/profiles/{name}/backfill")}


def test_grant_parsing():
    assert access.Grant.parse("nextcloud:/Medical/") == access.Grant("nextcloud", "/Medical")
    assert access.Grant.parse("nextcloud:Medical") == access.Grant("nextcloud", "/Medical")
    assert access.Grant.parse("nextcloud:/") == access.Grant("nextcloud", "/")
    with pytest.raises(ValueError):
        access.Grant.parse("no-colon")


def test_folders_list_one_level_with_counts(kb):
    tok = kb.issue("local-test:/Medical")
    body = kb.get("/v1/folders", tok, path="/Medical").json()
    assert body["path"] == "/Medical"
    assert body["parent"] is None  # "/" is outside the grant
    assert body["document_count"] == 2
    by_name = {f["name"]: f for f in body["folders"]}
    assert set(by_name) == {"Abba", "Ammi"}
    assert by_name["Ammi"] == {"name": "Ammi", "path": "/Medical/Ammi", "document_count": 1}


def test_empty_folders_appear_when_the_provider_reports_them(kb):
    # WebDAV reports directories; the local-folder connector does not, so the
    # tracked folder is recorded the way a WebDAV scan would record it.
    from kb.registry.models import SourceFolder

    with kb.env.session_factory() as s:
        s.add(SourceFolder(source_id="local-test", path="/Medical/Nani", name="Nani"))
        s.commit()
    tok = kb.issue("local-test:/Medical")
    by_name = {f["name"]: f for f in kb.get("/v1/folders", tok, path="/Medical").json()["folders"]}
    assert by_name["Nani"]["document_count"] == 0


def test_folders_without_a_path_start_at_the_grants(kb):
    tok = kb.issue("local-test:/Medical", "local-test:/Identity")
    body = kb.get("/v1/folders", tok).json()
    assert body["path"] is None
    assert [f["path"] for f in body["folders"]] == ["/Identity", "/Medical"]


def test_folders_outside_the_grant_are_not_found(kb):
    tok = kb.issue("local-test:/Medical")
    assert kb.get("/v1/folders", tok, path="/Identity").status_code == 404
    assert kb.get("/v1/folders", tok, path="/").status_code == 404
    sub = kb.get("/v1/folders", tok, path="/Medical/Ammi").json()
    assert sub["parent"] == "/Medical"
