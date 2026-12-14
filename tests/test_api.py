"""The inspector surface: read-only, and never leaks a secret."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from kb.api.app import create_app  # noqa: E402
from kb.credentials import REDACTED, credential_statuses, inline_secret_keys, redact  # noqa: E402
from kb.events import Capabilities  # noqa: E402
from kb.registry.store import Registry  # noqa: E402


@pytest.fixture
def client(env):
    env.write("Finance/tax.txt", "Tax return 2025\nTotal due 4210")
    env.write("Inbox/note.txt", "a note")
    env.sync()
    with env.session_factory() as s:
        Registry(s).register_source(
            "sharepoint-x",
            "sharepoint",
            "SharePoint",
            Capabilities(stable_object_id=True, change_feed=True,
                         hash_without_download=True, permissions=True),
            config={
                "tenant_id": "contoso.onmicrosoft.com",
                "client_id": "8f3c17aa",
                "client_secret_ref": "env:KB_TEST_SECRET",
                "client_secret": "super-secret-value-that-must-never-appear",
            },
        )
        s.commit()
    return TestClient(create_app(env.session_factory))


def test_overview_counts_content_reuse(client):
    body = client.get("/api/overview").json()
    assert body["documents_active"] == 2
    assert body["sources"] == 2
    assert body["artifacts"] > 0


def test_sources_expose_configuration_without_the_secret(client):
    sources = {s["id"]: s for s in client.get("/api/sources").json()["sources"]}
    sp = sources["sharepoint-x"]

    assert sp["tier"] == 1
    assert sp["config"]["tenant_id"] == "contoso.onmicrosoft.com"
    # The reference survives — it is the answer to "where does the secret
    # come from?" — while the value itself is gone.
    assert sp["config"]["client_secret_ref"] == "env:KB_TEST_SECRET"
    assert sp["config"]["client_secret"] == REDACTED
    assert sp["credentials"][0]["ref"] == "env:KB_TEST_SECRET"
    assert sp["credentials"][0]["present"] is False
    # And the inline secret is reported as a misconfiguration.
    assert "client_secret" in sp["inline_secrets"]


def test_no_secret_value_appears_anywhere_in_the_api(client):
    """The whole surface, swept for the plaintext secret."""
    leaked = []
    for path in ("/api/overview", "/api/sources", "/api/sources/sharepoint-x",
                 "/api/documents", "/api/events", "/api/processors"):
        if "super-secret-value" in client.get(path).text:
            leaked.append(path)
    assert not leaked, f"secret leaked from {leaked}"


def test_credential_presence_is_reported_without_reading_the_value(monkeypatch, client):
    monkeypatch.setenv("KB_TEST_SECRET", "resolved-at-runtime")
    body = client.get("/api/sources/sharepoint-x").json()
    cred = body["credentials"][0]
    assert cred["present"] is True
    assert "resolved-at-runtime" not in client.get("/api/sources/sharepoint-x").text


def test_documents_list_and_detail(client):
    listing = client.get("/api/documents").json()
    assert listing["matched"] == 2
    doc = next(d for d in listing["documents"] if d["path"].endswith("tax.txt"))
    assert doc["versions"] == 1 and doc["artifacts"] == 2

    detail = client.get(f"/api/documents/{doc['document_id']}").json()
    assert detail["path"] == "/Finance/tax.txt"
    assert [e["event_type"] for e in detail["events"]] == ["DocumentCreated"]
    assert {a["artifact_type"] for a in detail["artifacts"]} == {"extracted_text", "summary"}


def test_document_detail_accepts_the_short_id_the_ui_shows(client):
    full = client.get("/api/documents").json()["documents"][0]["document_id"]
    assert client.get(f"/api/documents/{full[:8]}").json()["document_id"] == full


def test_filters(client):
    assert client.get("/api/documents?q=tax").json()["matched"] == 1
    assert client.get("/api/documents?status=deleted").json()["matched"] == 0
    assert client.get("/api/documents?source=nope").json()["matched"] == 0


def test_processors_report_coverage(client):
    body = client.get("/api/processors").json()
    by_name = {p["name"]: p for p in body["processors"]}
    assert by_name["summary"]["requires"] == ["extracted_text"]
    assert by_name["extract_text"]["covered"] == body["content_objects"]


def test_bearer_token_is_enforced_when_configured(env):
    guarded = TestClient(create_app(env.session_factory, token="s3cret"))
    assert guarded.get("/api/overview").status_code == 401
    assert guarded.get("/api/overview", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert guarded.get("/api/overview", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    # The page itself stays reachable so the browser can prompt.
    assert guarded.get("/api/health").status_code == 200


def test_history_has_no_write_path(client):
    """Configuration is editable. History is not.

    Source setup became writable so it can be driven from the UI. Nothing about
    the corpus did: no endpoint can create, edit or delete a document, a
    location, a version, an artifact, or an event. The registry is written only
    by the identity engine, in response to what a source actually reported —
    which is what makes the event log trustworthy.
    """
    forbidden = [
        ("post", "/api/documents"),
        ("patch", "/api/documents"),
        ("delete", "/api/documents"),
        ("post", "/api/documents/anything"),
        ("patch", "/api/documents/anything"),
        ("delete", "/api/documents/anything"),
        ("post", "/api/events"),
        ("delete", "/api/events"),
        ("post", "/api/overview"),
        ("put", "/api/overview"),
        ("post", "/api/processors"),
    ]
    for method, path in forbidden:
        status = getattr(client, method)(path).status_code
        assert status in (404, 405), f"{method.upper()} {path} should not exist, got {status}"


def test_the_only_writable_things_are_configuration(client):
    """State the write surface explicitly, so widening it is a deliberate act.

    Three kinds of configuration are writable: an operator's sources, an
    operator's settings (which extraction server to use), and an app's own
    extraction profiles (and its request to re-run them). Nothing that records
    a fact about the corpus is.

    Read from the OpenAPI spec, not `app.routes`: FastAPI wraps included
    routers, so walking routes silently misses everything under /v1.
    """
    routes = {
        (method.upper(), path)
        for path, ops in client.app.openapi()["paths"].items()
        for method in ops
        if method.upper() in {"POST", "PATCH", "PUT", "DELETE"}
    }
    profile_writes = {("PUT", "/v1/profiles/{name}"), ("POST", "/v1/profiles/{name}/backfill")}
    configuration = ("/api/sources", "/api/settings")
    unexpected = {(m, p) for m, p in routes if not p.startswith(configuration)} - profile_writes
    assert not unexpected, f"new write endpoints outside configuration: {unexpected}"
    assert profile_writes <= routes, "the profile routes moved; update this test"


# -- credential module in isolation ------------------------------------------

def test_redaction_rules():
    cfg = {
        "tenant_id": "t", "client_secret": "abc", "refresh_token": "xyz",
        "password": "p", "api_key": "k", "secret_ref": "env:NAME",
        "nested": {"client_secret": "deep"},
    }
    out = redact(cfg)
    assert out["tenant_id"] == "t"
    assert out["secret_ref"] == "env:NAME"
    assert out["nested"]["client_secret"] == REDACTED
    for key in ("client_secret", "refresh_token", "password", "api_key"):
        assert out[key] == REDACTED


def test_malformed_reference_is_ignored_not_crashed():
    assert credential_statuses({"secret_ref": "not-a-ref"}) == []
    assert credential_statuses({"secret_ref": None}) == []
    assert credential_statuses({"secret_ref": "ftp:nope"}) == []


def test_inline_secret_detection_ignores_references():
    assert inline_secret_keys({"secret_ref": "env:A"}) == []
    assert inline_secret_keys({"client_secret": "literal"}) == ["client_secret"]
    assert inline_secret_keys({"client_secret": ""}) == []


# -- source configuration: the only write path -------------------------------

@pytest.fixture
def configurable(client, env, tmp_path):
    """The same seeded registry, but with a secret store and the write path."""
    from kb.secrets import FileSecretStore

    store = FileSecretStore(tmp_path / "secrets" / "secrets.json")
    writable = TestClient(create_app(env.session_factory, secret_store=store))
    writable.store = store
    writable.env = env
    return writable


def test_a_submitted_credential_never_comes_back_out(configurable, tmp_path):
    """The security property this whole indirection exists for.

    A password submitted from the UI must be persisted somewhere it can be used,
    and must be unreachable through the API afterwards — not obscured, not
    redacted on a best-effort basis, but absent from the registry entirely.
    """
    secret = "correct-horse-battery-staple"
    body = {
        "kind": "webdav",
        "name": "OpenCloud",
        "config": {
            "base_url": "https://cloud.example.test/dav/spaces/abc",
            "username": "zeeshan",
            "flavor": "opencloud",
        },
        "secrets": {"password": secret},
    }
    created = configurable.post("/api/sources", json={**body, "id": "opencloud"})
    assert created.status_code == 201, created.text

    # The registry stores a reference, never the value.
    stored = created.json()["config"]
    assert stored["password_ref"] == "store:opencloud.password"
    assert "password" not in stored

    with configurable.env.session_factory() as s:
        from kb.registry.models import Source

        raw = s.get(Source, "opencloud").config
    assert secret not in repr(raw), "the credential reached the registry"

    # No endpoint returns it.
    for path in ("/api/sources", "/api/sources/opencloud", "/api/overview"):
        assert secret not in configurable.get(path).text, f"{path} leaked the credential"

    # It is usable, and the UI can see that it is set without seeing it.
    assert configurable.store.get("opencloud.password") == secret
    creds = configurable.get("/api/sources/opencloud").json()["credentials"]
    assert [c["present"] for c in creds] == [True]
    assert secret not in repr(creds)


def test_a_raw_secret_in_config_is_refused(configurable):
    """Silently accepting it would persist a credential and show it in listings."""
    response = configurable.post(
        "/api/sources",
        json={
            "id": "sloppy",
            "kind": "webdav",
            "config": {
                "base_url": "https://cloud.example.test/dav",
                "password": "pasted-into-the-wrong-field",
            },
        },
    )
    assert response.status_code == 422
    assert "under `secrets`" in response.text


def test_configure_then_check_then_save(configurable, tmp_path):
    """A probe must not persist anything, so a typo costs nothing."""
    root = tmp_path / "docs"
    root.mkdir()
    (root / "a.txt").write_text("hello")

    good = configurable.post(
        "/api/sources/check", json={"kind": "local_folder", "config": {"root": str(root)}}
    ).json()
    assert good["ok"] is True
    assert "1 file" in good["summary"]

    bad = configurable.post(
        "/api/sources/check",
        json={"kind": "local_folder", "config": {"root": str(tmp_path / "nope")}},
    ).json()
    assert bad["ok"] is False
    assert "does not exist" in bad["summary"]

    # Neither probe created a source.
    assert {s["id"] for s in configurable.get("/api/sources").json()["sources"]} == {
        "local-test",
        "sharepoint-x",
    }


def test_scan_now_indexes_and_reports(configurable, tmp_path):
    root = tmp_path / "nfs"
    root.mkdir()
    (root / "memo.txt").write_text("Series B memo")

    configurable.post(
        "/api/sources",
        json={"id": "nfs", "kind": "local_folder", "name": "NFS", "config": {"root": str(root)}},
    )
    report = configurable.post("/api/sources/nfs/sync").json()
    assert report["counts"] == {"DocumentCreated": 1}

    again = configurable.post("/api/sources/nfs/sync").json()
    assert again["counts"] == {"DocumentUnchanged": 1}


def test_deleting_a_tracked_source_needs_an_explicit_purge(configurable, tmp_path):
    """Removing a config must not silently discard the history it accumulated."""
    root = tmp_path / "nfs"
    root.mkdir()
    (root / "memo.txt").write_text("Series B memo")
    configurable.post(
        "/api/sources",
        json={"id": "nfs", "kind": "local_folder", "config": {"root": str(root)}},
    )
    configurable.post("/api/sources/nfs/sync")

    refused = configurable.delete("/api/sources/nfs")
    assert refused.status_code == 409
    assert "purge=true" in refused.text

    purged = configurable.delete("/api/sources/nfs?purge=true").json()
    assert purged["tombstoned_documents"] == 1


def test_changing_a_source_kind_is_refused(configurable):
    response = configurable.patch(
        "/api/sources/sharepoint-x", json={"kind": "webdav", "config": {}}
    )
    assert response.status_code == 422
    assert "cannot change kind" in response.text
