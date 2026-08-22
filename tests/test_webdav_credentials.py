"""Configuring a WebDAV source from the UI: does the password actually arrive?

Two failures reported from a real Nextcloud, both on the credential path:

  1. "Test connection" returned
     `TypeError: sequence item 1: expected a bytes-like object, NoneType found`
     — httpx being handed `auth=(username, None)`.
  2. "Scan now" on the saved source returned `authentication failed`.

These tests drive the whole path — form body -> API -> secret store -> factory
-> connector -> an HTTP request that checks Basic auth — because every previous
test either built the connector directly or used a server that ignored auth, and
the gap between them is exactly where both bugs lived.
"""

from __future__ import annotations

import base64

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from kb.api.app import create_app  # noqa: E402
from kb.connectors import factory  # noqa: E402
from kb.connectors.webdav import WebDavConnector  # noqa: E402
from kb.secrets import MemorySecretStore  # noqa: E402

BASE = "https://cloud.example.test/remote.php/dav/files/alice"
USER = "alice"
PASSWORD = "xxxxx-app-password-yyyyy"

EMPTY_MULTISTATUS = (
    '<?xml version="1.0"?>'
    '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:response><d:href>/remote.php/dav/files/alice/</d:href><d:propstat><d:prop>"
    "<d:resourcetype><d:collection/></d:resourcetype>"
    '<d:getetag>&quot;root-etag&quot;</d:getetag>'
    "<oc:fileid>1</oc:fileid><oc:permissions>RGDNVW</oc:permissions>"
    "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
    "</d:multistatus>"
).encode()


class AuthChecking:
    """A server that does what a real one does: reject the wrong credentials."""

    def __init__(self, user: str = USER, password: str = PASSWORD):
        self.expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.seen: list[str | None] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            header = request.headers.get("authorization")
            self.seen.append(header)
            if header != self.expected:
                return httpx.Response(401)
            return httpx.Response(207, content=EMPTY_MULTISTATUS)

        return httpx.MockTransport(handler)


@pytest.fixture
def wired(env, monkeypatch):
    """The API, with every httpx.Client routed at an auth-checking server.

    Patching the client rather than injecting one keeps the factory, the
    credential resolution and the constructor on the real code path — which is
    where both bugs were.
    """
    server = AuthChecking()
    real_client = httpx.Client

    def client(*args, **kwargs):
        kwargs["transport"] = server.transport()
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    store = MemorySecretStore()
    return server, store, TestClient(create_app(env.session_factory, secret_store=store))


def body(**overrides):
    payload = {
        "kind": "webdav",
        "name": "Nextcloud",
        "config": {"base_url": BASE, "username": USER, "flavor": "nextcloud"},
        "secrets": {"password": PASSWORD},
    }
    payload.update(overrides)
    return payload


# -- report 1: the unsaved probe ---------------------------------------------

def test_testing_a_connection_uses_the_password_you_just_typed(wired):
    """The reported TypeError.

    `check` inlines the submitted secret as a plain `password` key, and
    `from_config` only ever looked at `password_ref` — so the connector was
    built with no password at all and httpx was handed `auth=(user, None)`.
    Nothing about that failure hinted at the credential path.
    """
    server, _store, client = wired
    res = client.post("/api/sources/check", json=body())

    assert res.status_code == 200, res.json()
    assert res.json()["ok"] is True, res.json()
    assert server.seen and server.seen[-1] == server.expected


def test_a_wrong_password_says_so_plainly(wired):
    server, _store, client = wired
    res = client.post("/api/sources/check", json=body(secrets={"password": "wrong"}))

    assert res.status_code == 200, res.json()
    payload = res.json()
    assert payload["ok"] is False
    assert "authentication" in payload["summary"].lower()


def test_a_probe_never_writes_the_secret_to_the_store(wired):
    """Testing is not saving. A probe that persisted would be a surprise."""
    _server, store, client = wired
    client.post("/api/sources/check", json=body())
    assert store.names() == []


# -- report 2: the saved source ----------------------------------------------

def test_the_saved_password_reaches_the_server_on_a_scan(wired):
    """The full round trip: form -> store -> reference -> connector -> request.

    If this passes, an `authentication failed` from a real server is the
    server's answer and not our plumbing — which is what the error message now
    has to help distinguish.
    """
    server, store, client = wired

    created = client.post("/api/sources", json={"id": "nextcloud", **body()})
    assert created.status_code == 201, created.json()

    # Stored as a reference, outside the registry, and never echoed back.
    assert created.json()["config"]["password_ref"] == "store:nextcloud.password"
    assert "password" not in created.json()["config"]
    assert store.get("nextcloud.password") == PASSWORD
    assert created.json()["credentials"][0]["present"] is True

    probe = client.post("/api/sources/nextcloud/check")
    assert probe.status_code == 200 and probe.json()["ok"] is True, probe.json()

    scan = client.post("/api/sources/nextcloud/sync")
    assert scan.status_code == 200, scan.json()
    assert server.seen[-1] == server.expected


def test_editing_without_retyping_the_password_keeps_it(wired):
    """The form sends no secret when the field is left blank.

    If a blank field cleared the credential, every unrelated edit would silently
    break the next scan.
    """
    server, store, client = wired
    client.post("/api/sources", json={"id": "nextcloud", **body()})

    edited = client.patch(
        "/api/sources/nextcloud",
        json={"kind": "webdav", "name": "Renamed", "config": {}, "secrets": {}},
    )
    assert edited.status_code == 200, edited.json()
    assert store.get("nextcloud.password") == PASSWORD

    scan = client.post("/api/sources/nextcloud/sync")
    assert scan.status_code == 200, scan.json()
    assert server.seen[-1] == server.expected


# -- the failure modes, said clearly -----------------------------------------

def test_a_username_with_no_password_is_a_clear_error_not_a_typeerror():
    """Whatever the caller does, it must never reach httpx as `auth=(u, None)`."""
    with pytest.raises(Exception) as exc:
        factory.build("webdav", {"base_url": BASE, "username": USER})
    message = str(exc.value)
    assert "TypeError" not in message
    assert "password" in message.lower()


def test_an_unresolvable_reference_names_the_reference():
    with pytest.raises(Exception) as exc:
        factory.build(
            "webdav",
            {"base_url": BASE, "username": USER, "password_ref": "env:KB_DEFINITELY_UNSET"},
            MemorySecretStore(),
        )
    assert "env:KB_DEFINITELY_UNSET" in str(exc.value)


def test_anonymous_access_is_still_allowed():
    """A public share needs no credentials, and must not be forced to invent any."""
    connector = WebDavConnector(BASE)
    assert connector.base_url == BASE


def test_an_unusable_configuration_answers_the_probe_rather_than_erroring(wired):
    """The exact shape the operator hit.

    A configuration the connector cannot be built from is an answer to "can I
    use this source?" — so it belongs in the probe box, in plain language, not
    as a raw exception string behind a 422.
    """
    _server, _store, client = wired
    res = client.post(
        "/api/sources/check",
        json=body(config={"username": USER}, secrets={"password": PASSWORD}),
    )

    assert res.status_code == 200, res.json()
    payload = res.json()
    assert payload["ok"] is False
    assert "base_url" in payload["summary"]
    assert payload["capabilities"] is None


# -- reading what the server actually said ------------------------------------

def dav_error(exception: str = "", message: str = "", hint: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<d:error xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns" '
        'xmlns:o="http://owncloud.org/ns">'
        f"<s:exception>{exception}</s:exception>"
        f"<s:message>{message}</s:message>"
        f'<o:hint xmlns:o="o:">{hint}</o:hint>'
        "</d:error>"
    ).encode()


def connector_answering(status: int, body: bytes) -> WebDavConnector:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, content=body))
    return WebDavConnector(
        BASE,
        username=USER,
        password=PASSWORD,
        client=httpx.Client(transport=transport, base_url=BASE),
    )


def test_a_forbidden_password_login_is_reported_as_needing_an_app_password():
    """The real cause of the reported failure, from a real Nextcloud 34.

    Nextcloud forbids the account password for WebDAV once 2FA is on and answers
    with a bare 401 — no WWW-Authenticate, no message — whose only clue is the
    exception name in the body. Without reading it, the operator is left
    checking a username and a URL that were both already correct.
    """
    connector = connector_answering(
        401, dav_error("OCA\\DAV\\Connector\\Sabre\\Exception\\PasswordLoginForbidden")
    )
    result = connector.check()

    assert result.ok is False
    assert "app password" in result.summary
    assert "Devices & sessions" in result.summary
    assert "PasswordLoginForbidden" in result.summary


def test_an_unrecognised_server_message_is_still_passed_through():
    connector = connector_answering(401, dav_error("SomethingNew", "have a nice day"))
    result = connector.check()
    assert "SomethingNew" in result.summary
    assert "have a nice day" in result.summary


def test_a_bare_401_falls_back_to_what_to_check(wired):
    """No body to read, so name the account, the credential source, and the
    two things that are usually wrong."""
    server, _store, client = wired
    res = client.post("/api/sources/check", json=body(secrets={"password": "wrong"}))
    summary = res.json()["summary"]

    assert "as 'alice'" in summary
    assert "app password" in summary
    assert "remote.php/dav/files" in summary


def test_a_non_207_response_reports_the_server_message_too():
    """A 403, a 423 and a 507 look identical without the body."""
    connector = connector_answering(507, dav_error("InsufficientStorage", "quota exceeded"))
    result = connector.check()
    assert "507" in result.summary
    assert "quota exceeded" in result.summary


def test_a_body_that_is_not_a_dav_error_is_ignored_not_crashed():
    connector = connector_answering(401, b"<html>Gateway login required</html>")
    result = connector.check()
    assert result.ok is False
    assert result.summary  # falls back to the checklist rather than raising


def test_a_failed_scan_reports_the_cause_without_a_class_name(wired):
    """The toast the operator reads should start with the problem.

    "WebDavError: authentication failed..." spends its first and most-read words
    naming a Python class.
    """
    _server, _store, client = wired
    client.post("/api/sources", json={"id": "nextcloud", **body(secrets={"password": "wrong"})})

    scan = client.post("/api/sources/nextcloud/sync")

    assert scan.status_code == 502
    detail = scan.json()["detail"]
    assert detail.startswith("authentication failed")
    assert "WebDavError" not in detail
