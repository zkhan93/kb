"""Text extraction through docling-serve, configured from kb's settings.

A scripted docling-serve (httpx.MockTransport) stands in for the real server:
its async submit/poll/result flow, its slow "started" status, and the failure
mode seen on a real install — a GPU out of memory, reported only as
`task_status: failure`.
"""

from __future__ import annotations

import pytest

httpx = pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from kb.api.app import create_app  # noqa: E402
from kb.connectors.local_folder import LocalFolderConnector  # noqa: E402
from kb.processing import ProcessingService, configured_processors  # noqa: E402
from kb.processing import docling  # noqa: E402
from kb.registry.store import Registry, create_database  # noqa: E402
from kb.sync import SyncService  # noqa: E402

URL = "http://docling.test:5001"


class FakeDocling:
    """Enough of docling-serve 1.x to exercise kb's client."""

    def __init__(self, *, version="2.72.0", polls_before_done=2, fail=False, down=False):
        self.version = version
        self.polls_before_done = polls_before_done
        self.fail = fail
        self.down = down
        self.submitted: list[dict] = []
        self.calls: list[str] = []
        self._polls: dict[str, int] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path
        if path == "/version":
            return httpx.Response(200, json={"docling": self.version, "docling-serve": "1.12.0"})
        if path == "/v1/convert/file/async":
            body = request.content.decode("latin-1")
            self.submitted.append({"body": body})
            task = f"t{len(self.submitted)}"
            self._polls[task] = 0
            return httpx.Response(200, json={"task_id": task, "task_status": "pending"})
        if path.startswith("/v1/status/poll/"):
            task = path.rsplit("/", 1)[1]
            self._polls[task] += 1
            if self._polls[task] <= self.polls_before_done:
                return httpx.Response(200, json={"task_id": task, "task_status": "started"})
            return httpx.Response(200, json={"task_id": task,
                                             "task_status": "failure" if self.fail else "success"})
        if path.startswith("/v1/result/"):
            md = "# Lease\n\nRent 1200 EUR.\n\n<!-- kb:page-break -->\n\nTermination: 3 months."
            return httpx.Response(200, json={
                "document": {"filename": "x.pdf", "md_content": md},
                "status": "success", "errors": [], "processing_time": 0.4,
            })
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def _fresh_version_cache():
    docling._version_cache.clear()
    docling.time_sleep_backup = None
    yield
    docling._version_cache.clear()


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    monkeypatch.setattr(docling.time, "sleep", lambda _s: None)


def enabled(**overrides):
    return docling.normalise({"enabled": True, "url": URL, **overrides})


# -- settings -----------------------------------------------------------------

def test_defaults_are_off_and_complete():
    s = docling.normalise({})
    assert s["enabled"] is False and s["url"] == ""
    assert s["options"] == docling.OPTION_DEFAULTS
    assert s["timeout_seconds"] == 600


@pytest.mark.parametrize("raw, message", [
    ({"enabled": True}, "URL before enabling"),
    ({"url": "localhost:5001"}, "http://"),
    ({"url": URL, "timeout_seconds": 3}, "between 10 and 7200"),
    ({"url": URL, "options": {"table_mode": "slow"}}, "table_mode"),
    ({"url": URL, "options": {"ocr_engine": "magic"}}, "ocr_engine"),
])
def test_bad_settings_are_refused_with_a_reason(raw, message):
    with pytest.raises(docling.SettingsError, match=message):
        docling.normalise(raw)


def test_unknown_options_are_dropped_not_stored():
    s = docling.normalise({"url": URL, "options": {"do_ocr": False, "evil": 1}})
    assert "evil" not in s["options"] and s["options"]["do_ocr"] is False


def test_moving_the_server_forgets_the_old_version():
    first = {**enabled(), "server_version": "2.72.0"}
    assert docling.normalise({"url": URL}, previous=first)["server_version"] == "2.72.0"
    assert docling.normalise({"url": "http://other:5001"}, previous=first)["server_version"] is None


# -- the client ---------------------------------------------------------------

def test_async_convert_splits_pages_and_sends_options():
    fake = FakeDocling(polls_before_done=3)
    conv = docling.DoclingClient(URL, http=fake.client()).convert(
        "lease.pdf", b"%PDF-1.4 fake", {**docling.OPTION_DEFAULTS, "force_ocr": True})

    assert conv.pages == ["# Lease\n\nRent 1200 EUR.", "Termination: 3 months."]
    assert conv.status == "success"
    body = fake.submitted[0]["body"]
    assert 'filename="lease.pdf"' in body, "the extension tells docling the format"
    assert "force_ocr" in body and "true" in body
    assert docling.PAGE_BREAK in body
    assert sum(c.startswith("GET /v1/status/poll/") for c in fake.calls) == 4


def test_a_failed_task_raises_rather_than_returning_empty_text():
    fake = FakeDocling(fail=True)
    with pytest.raises(docling.DoclingError, match="server log"):
        docling.DoclingClient(URL, http=fake.client()).convert("a.pdf", b"%PDF", docling.OPTION_DEFAULTS)


def test_an_unreachable_server_raises_a_readable_error():
    fake = FakeDocling(down=True)
    with pytest.raises(docling.DoclingError, match="cannot reach docling"):
        docling.DoclingClient(URL, http=fake.client()).convert("a.pdf", b"%PDF", docling.OPTION_DEFAULTS)


def test_a_conversion_that_never_finishes_times_out(monkeypatch):
    fake = FakeDocling(polls_before_done=10**9)
    clock = iter(range(0, 10**6, 100))
    monkeypatch.setattr(docling.time, "monotonic", lambda: next(clock))
    with pytest.raises(docling.DoclingError, match="did not finish"):
        docling.DoclingClient(URL, timeout_seconds=600, http=fake.client()).convert(
            "a.pdf", b"%PDF", docling.OPTION_DEFAULTS)


def test_version_is_cached_and_falls_back_when_down():
    fake = FakeDocling(version="2.72.0")
    assert docling.live_version(URL, None, http=fake.client()) == "2.72.0"
    assert docling.live_version(URL, None, http=fake.client()) == "2.72.0"
    assert fake.calls.count("GET /version") == 1, "asked once per TTL, not per document"

    docling._version_cache.clear()
    down = FakeDocling(down=True)
    assert docling.live_version(URL, "2.70.0", http=down.client()) == "2.70.0"


# -- the processor ------------------------------------------------------------

class Ctx:
    def __init__(self, filename, data):
        self.filename = filename
        self._data = data
        self.upstream = {}

    def load_content(self):
        return self._data


def test_plain_text_is_decoded_locally_without_calling_docling():
    fake = FakeDocling()
    proc = docling.DoclingProcessor(enabled(), http=fake.client())
    out = proc.run(Ctx("/notes/readme.txt", "héllo".encode()))
    assert out["method"] == "decode" and out["text"] == "héllo"
    assert not any("convert" in c for c in fake.calls)


def test_unsupported_formats_are_answered_locally_and_cacheably():
    fake = FakeDocling()
    proc = docling.DoclingProcessor(enabled(), http=fake.client())
    out = proc.run(Ctx("/media/movie.mp4", b"\x00\x00\x00 ftypmp42"))
    assert out["supported"] is False and ".mp4" in out["reason"]
    assert not any("convert" in c for c in fake.calls)


def test_a_pdf_goes_to_docling_and_comes_back_page_shaped():
    fake = FakeDocling()
    proc = docling.DoclingProcessor(enabled(), http=fake.client())
    out = proc.run(Ctx("/Legal/lease.pdf", b"%PDF-1.4"))
    assert out["method"] == "docling" and out["page_count"] == 2
    assert out["extractor_version"] == "2.72.0"
    assert "Termination" in out["text"]


def test_the_url_is_not_part_of_the_cache_key_but_options_are():
    fake = FakeDocling()
    a = docling.DoclingProcessor(enabled(), http=fake.client())
    b = docling.DoclingProcessor({**enabled(), "url": "http://moved:5001"}, http=fake.client())
    c = docling.DoclingProcessor(enabled(options={"force_ocr": True}), http=fake.client())
    assert a.config == b.config, "moving the server re-extracts nothing"
    assert a.config != c.config, "forcing OCR re-extracts everything"


# -- wiring through settings and sync -----------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "files"
    root.mkdir()
    (root / "lease.pdf").write_bytes(b"%PDF-1.4 lease")
    (root / "notes.txt").write_text("plain notes")
    _, sf = create_database(f"sqlite:///{tmp_path / 'kb.db'}")
    connector = LocalFolderConnector(root)
    svc = SyncService(sf)
    svc.register(connector, "local", "Local")
    fake = FakeDocling()
    # Every DoclingClient the processor builds talks to the fake server.
    monkeypatch.setattr(docling.DoclingClient, "_client", lambda self: fake.client())

    class Env:
        pass

    e = Env()
    e.sf, e.svc, e.connector, e.fake, e.root = sf, svc, connector, fake, root

    def configure(value):
        with sf() as s:
            Registry(s).put_setting(docling.SETTING_KEY, value)
            s.commit()

    e.configure = configure
    return e


def test_settings_choose_the_extractor(env):
    with env.sf() as s:
        names = [p.name for p in configured_processors(Registry(s))]
    assert names == ["extract_text", "summary"], "off by default"

    env.configure(enabled())
    with env.sf() as s:
        names = [p.name for p in configured_processors(Registry(s))]
    assert names == ["docling", "summary"]


def test_a_scan_extracts_through_docling(env):
    env.configure(enabled())
    report = env.svc.sync(env.connector, "local")
    assert report.processing_failed == {}
    with env.sf() as s:
        reg = Registry(s)
        texts = {}
        for doc in reg.active_documents("local"):
            art = next(a for a in reg.artifacts_for_document(doc) if a.artifact_type == "extracted_text")
            texts[doc.path] = art.data
    assert texts["/lease.pdf"]["method"] == "docling" and texts["/lease.pdf"]["page_count"] == 2
    assert texts["/notes.txt"]["method"] == "decode"
    converts = [c for c in env.fake.calls if c.endswith("/v1/convert/file/async")]
    assert len(converts) == 1, "only the PDF was sent; the text file was decoded here"


def test_docling_down_does_not_sink_the_scan_and_is_retried(env):
    # The normal flow: settings were saved while docling answered, so its
    # version is on record when a later scan finds it down.
    env.configure({**enabled(), "server_version": "2.72.0"})
    env.fake.down = True
    first = env.svc.sync(env.connector, "local")
    # Only the PDF needs the server; the text file is decoded here and is
    # unaffected by the outage. The scan itself completes.
    assert len(first.processing_failed) == 1
    assert "cannot reach docling" in next(iter(first.processing_failed.values()))

    env.fake.down = False
    docling._version_cache.clear()
    second = env.svc.sync(env.connector, "local")
    assert second.processing_failed == {}
    assert second.backfilled == 1, "nothing was cached for the failure, so it was retried"


def test_switching_extractor_re_derives_the_summary_too(env):
    """Defect #3: a downstream key must name its upstream producer."""
    with env.sf() as s:
        before = ProcessingService(Registry(s)).cache_keys()["summary"]
    env.configure(enabled())
    with env.sf() as s:
        after = ProcessingService(Registry(s)).cache_keys()["summary"]
    assert before != after, "the summary must not survive a change of the text under it"


# -- the API ------------------------------------------------------------------

@pytest.fixture
def api(env):
    return TestClient(create_app(env.sf))


def test_api_reports_defaults_then_saves_and_validates(api):
    got = api.get("/api/settings/extraction").json()
    assert got["active"] == "decode" and got["docling"]["enabled"] is False
    assert "accurate" in got["choices"]["table_mode"]

    bad = api.put("/api/settings/extraction/docling", json={"enabled": True})
    assert bad.status_code == 422 and "URL" in bad.json()["detail"]

    ok = api.put("/api/settings/extraction/docling", json={"enabled": True, "url": URL})
    assert ok.status_code == 200 and ok.json()["active"] == "docling"


def test_api_check_records_the_version_of_the_saved_server(api, env):
    api.put("/api/settings/extraction/docling", json={"enabled": True, "url": URL})
    r = api.post("/api/settings/extraction/docling/check").json()
    assert r["ok"] is True and r["docling_version"] == "2.72.0"
    assert api.get("/api/settings/extraction").json()["docling"]["server_version"] == "2.72.0"


def test_api_check_explains_localhost_inside_a_container(api, env):
    env.fake.down = True
    r = api.post("/api/settings/extraction/docling/check", json={"url": "http://localhost:5001"}).json()
    assert r["ok"] is False and "host.docker.internal" in r["message"]


def test_saving_records_the_servers_version_when_it_answers(api):
    saved = api.put("/api/settings/extraction/docling", json={"enabled": True, "url": URL}).json()
    assert saved["docling"]["server_version"] == "2.72.0"


def test_document_detail_marks_which_results_are_current(env, api):
    """After switching extractor, a document carries results from both. The
    detail must say which are current, and give each a unique id: the UI keyed
    them by processor + type, which collided and blanked the whole drawer."""
    env.svc.sync(env.connector, "local")            # local decoder
    env.configure({**enabled(), "server_version": "2.72.0"})
    env.svc.sync(env.connector, "local")            # now docling

    doc = next(d for d in api.get("/api/documents").json()["documents"] if d["path"] == "/lease.pdf")
    arts = api.get(f"/api/documents/{doc['document_id']}").json()["artifacts"]

    assert len({a["id"] for a in arts}) == len(arts), "every artifact has its own id"
    current = {(a["processor"], a["artifact_type"]) for a in arts if a["current"]}
    old = {(a["processor"], a["artifact_type"]) for a in arts if not a["current"]}
    assert current == {("docling", "extracted_text"), ("summary", "summary")}
    assert ("extract_text", "extracted_text") in old and ("summary", "summary") in old
    assert [a["current"] for a in arts] == sorted((a["current"] for a in arts), reverse=True), \
        "current results come first"
