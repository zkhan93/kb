"""Profiles and results (docs/core-design.md §5.6): AI is paid once per content,
stale is never re-run unasked, and apps hear about every result."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from kb import access  # noqa: E402
from kb.api.app import create_app  # noqa: E402
from kb.extraction.profiles import reconcile  # noqa: E402
from kb.extraction.providers import AnthropicProvider, ExtractionError, Result  # noqa: E402

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "page": {"type": ["integer", "null"]}},
    "required": ["title", "page"],
    "additionalProperties": False,
}


def profile_body(prompt="Read the lab report.", provider="mock", scope=None, **model):
    body = {
        "schema": SCHEMA,
        "prompt": {"system": "You read medical documents.", "user": prompt},
        "model": {"provider": provider, **model},
    }
    if scope is not None:
        body["scope"] = scope
    return body


class CountingProvider:
    """Stands in for a model: records each call, answers from the bytes."""

    name = "mock"

    def __init__(self):
        self.calls: list[bytes] = []
        self.fail_next = False

    def extract(self, data, mime_type, definition):
        self.calls.append(data)
        if self.fail_next:
            self.fail_next = False
            raise ExtractionError("the model was unavailable")
        return Result(output={"title": data.decode()[:20], "page": 1}, model_used="fake-1",
                      tokens_in=10, tokens_out=5)


@pytest.fixture
def kb(env):
    env.write("Medical/Ammi/lab.pdf", "%PDF ammi lab")
    env.write("Medical/Abba/rx.pdf", "%PDF abba rx")
    env.sync()
    provider = CountingProvider()

    def load(doc):
        return (env.root / doc.path.lstrip("/")).read_bytes(), "application/pdf"

    class KB:
        client = TestClient(create_app(env.session_factory))
        model = provider

        @staticmethod
        def issue(*grants, name="medvault"):
            with env.session_factory() as s:
                _, tok = access.issue(s, name, [access.Grant.parse(g) for g in grants])
                s.commit()
            return tok

        @staticmethod
        def call(method, url, tok, **kw):
            return KB.client.request(method, url, headers={"Authorization": f"Bearer {tok}"}, **kw)

        @staticmethod
        def reconcile():
            return reconcile(env.session_factory, load, {"mock": provider})

        @staticmethod
        def doc(tok, path):
            docs = KB.call("GET", "/v1/documents", tok, params={"include_deleted": True}).json()["documents"]
            return next(d for d in docs if d["path"] == path)

        @staticmethod
        def result(tok, path, name="medvault-mock"):
            d = KB.doc(tok, path)
            return KB.call("GET", f"/v1/documents/{d['document_id']}/results/{name}", tok).json()

        @staticmethod
        def results_in_feed(tok, after=0):
            return [c for c in KB.call("GET", "/v1/changes", tok, params={"after": after}).json()["changes"]
                    if c["type"].startswith("result.")]

    KB.env = env
    return KB


def test_put_is_idempotent_and_versioned_by_definition(kb):
    tok = kb.issue("local-test:/Medical")
    first = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body()).json()
    assert first["changed"] is True and len(first["version"]) == 16
    assert first["counts"] == {"current": 0, "stale": 0, "pending": 2, "failed": 0}
    again = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body()).json()
    assert again["changed"] is False and again["version"] == first["version"]
    changed = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body("Read it carefully.")).json()
    assert changed["changed"] is True and changed["version"] != first["version"]


def test_bad_profiles_are_refused_with_a_reason(kb):
    tok = kb.issue("local-test:/Medical")
    outside = profile_body(scope=[{"source_id": "local-test", "path_prefix": "/Identity"}])
    resp = kb.call("PUT", "/v1/profiles/p", tok, json=outside)
    assert resp.status_code == 422 and "outside this app's grants" in resp.json()["detail"]
    assert kb.call("PUT", "/v1/profiles/p", tok, json=profile_body(provider="gpt")).status_code == 422
    assert kb.call("PUT", "/v1/profiles/Bad Name", tok, json=profile_body()).status_code == 422


def test_one_run_per_content_and_every_document_hears_about_it(kb):
    tok = kb.issue("local-test:/Medical")
    kb.env.write("Medical/Ammi/copy-of-lab.pdf", "%PDF ammi lab")  # same bytes, second document
    kb.env.sync()
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    report = kb.reconcile()
    assert len(kb.model.calls) == 2  # lab (shared by both copies) and rx
    assert report.ran == 2
    a, b = kb.result(tok, "/Medical/Ammi/lab.pdf"), kb.result(tok, "/Medical/Ammi/copy-of-lab.pdf")
    assert a["status"] == b["status"] == "current"
    assert a["run"]["run_id"] == b["run"]["run_id"]
    assert a["run"]["output"] == {"title": "%PDF ammi lab", "page": 1}
    assert a["run"]["model_used"] == "fake-1" and a["run"]["tokens"] == {"in": 10, "out": 5}
    ready = kb.results_in_feed(tok)
    assert sorted(c["path"] for c in ready) == [
        "/Medical/Abba/rx.pdf", "/Medical/Ammi/copy-of-lab.pdf", "/Medical/Ammi/lab.pdf",
    ]
    assert {c["type"] for c in ready} == {"result.ready"}
    assert all(c["profile"] == "medvault-mock" and c["run_id"] for c in ready)
    # A second pass has nothing to do and announces nothing twice.
    kb.reconcile()
    assert len(kb.model.calls) == 2 and len(kb.results_in_feed(tok)) == 3


def test_reorganising_folders_never_costs_a_run(kb):
    tok = kb.issue("local-test:/Medical")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.reconcile()
    (kb.env.root / "Medical/Ammi/2026").mkdir()
    (kb.env.root / "Medical/Ammi/lab.pdf").rename(kb.env.root / "Medical/Ammi/2026/lab.pdf")
    kb.env.sync()
    kb.reconcile()
    assert len(kb.model.calls) == 2
    assert kb.result(tok, "/Medical/Ammi/2026/lab.pdf")["status"] == "current"


def test_a_new_document_with_known_bytes_is_announced_without_a_run(kb):
    tok = kb.issue("local-test:/Medical")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.reconcile()
    seen = kb.call("GET", "/v1/changes", tok).json()["next"]
    kb.env.write("Medical/Abba/rx-again.pdf", "%PDF abba rx")
    kb.env.sync()
    report = kb.reconcile()
    assert len(kb.model.calls) == 2 and report.reused == 1
    (ready,) = kb.results_in_feed(tok, after=seen)
    assert ready["path"] == "/Medical/Abba/rx-again.pdf"


def test_a_changed_prompt_leaves_old_results_stale_until_backfill(kb):
    tok = kb.issue("local-test:/Medical")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.reconcile()
    old_version = kb.result(tok, "/Medical/Ammi/lab.pdf")["run"]["profile_version"]

    resp = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body("v2 prompt")).json()
    assert resp["counts"] == {"current": 0, "stale": 2, "pending": 0, "failed": 0}
    kb.env.write("Medical/Ammi/new.pdf", "%PDF brand new")
    kb.env.sync()
    kb.reconcile()
    assert len(kb.model.calls) == 3  # only the new file
    stale = kb.result(tok, "/Medical/Ammi/lab.pdf")
    assert stale["status"] == "stale" and stale["run"]["profile_version"] == old_version
    assert kb.result(tok, "/Medical/Ammi/new.pdf")["run"]["profile_version"] == resp["version"]

    queued = kb.call("POST", "/v1/profiles/medvault-mock/backfill", tok, json={"path_prefix": "/Medical/Ammi"}).json()
    assert queued == {"queued": 1}
    kb.reconcile()
    assert len(kb.model.calls) == 4
    fresh = kb.result(tok, "/Medical/Ammi/lab.pdf")
    assert fresh["status"] == "current" and fresh["run"]["trigger"] == "backfill"
    assert kb.result(tok, "/Medical/Abba/rx.pdf")["status"] == "stale"  # outside the backfill


def test_a_changed_model_is_a_new_version(kb):
    tok = kb.issue("local-test:/Medical")
    a = kb.call("PUT", "/v1/profiles/p", tok, json=profile_body(name="model-a")).json()
    b = kb.call("PUT", "/v1/profiles/p", tok, json=profile_body(name="model-b")).json()
    assert a["version"] != b["version"]


def test_scope_edits_never_make_anything_stale(kb):
    tok = kb.issue("local-test:/Medical")
    ammi = [{"source_id": "local-test", "path_prefix": "/Medical/Ammi"}]
    abba = [{"source_id": "local-test", "path_prefix": "/Medical/Abba"}]
    first = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body(scope=ammi)).json()
    kb.reconcile()
    assert len(kb.model.calls) == 1
    moved = kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body(scope=ammi + abba)).json()
    assert moved["changed"] is False and moved["version"] == first["version"]
    assert moved["counts"]["stale"] == 0 and moved["counts"]["pending"] == 1
    kb.reconcile()
    assert len(kb.model.calls) == 2  # Abba's file entered the scope and ran
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body(scope=abba))
    left = kb.result(tok, "/Medical/Ammi/lab.pdf")
    assert left["status"] == "out_of_scope" and left["run"]["status"] == "done"


def test_failures_are_reported_and_retried_only_on_backfill(kb):
    tok = kb.issue("local-test:/Medical/Ammi")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.model.fail_next = True
    kb.reconcile()
    failed = kb.result(tok, "/Medical/Ammi/lab.pdf")
    assert failed["status"] == "failed" and failed["run"]["error"] == "the model was unavailable"
    assert [c["type"] for c in kb.results_in_feed(tok)] == ["result.failed"]
    kb.reconcile()
    assert len(kb.model.calls) == 1  # no automatic retry loop on a paid model
    kb.call("POST", "/v1/profiles/medvault-mock/backfill", tok, json={})
    kb.reconcile()
    retried = kb.result(tok, "/Medical/Ammi/lab.pdf")
    assert retried["status"] == "current" and retried["run"]["attempt"] == 2
    assert [c["type"] for c in kb.results_in_feed(tok)] == ["result.failed", "result.ready"]


def test_delete_and_restore_costs_nothing(kb):
    tok = kb.issue("local-test:/Medical")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.reconcile()
    data = (kb.env.root / "Medical/Abba/rx.pdf").read_bytes()
    (kb.env.root / "Medical/Abba/rx.pdf").unlink()
    kb.env.sync()
    (kb.env.root / "Medical/Abba/rx.pdf").write_bytes(data)
    kb.env.sync()
    kb.reconcile()
    assert len(kb.model.calls) == 2
    assert kb.result(tok, "/Medical/Abba/rx.pdf")["status"] == "current"


def test_apps_see_only_their_own_profiles_and_results(kb):
    medvault = kb.issue("local-test:/Medical")
    other = kb.issue("local-test:/Medical", name="other-app")
    kb.call("PUT", "/v1/profiles/medvault-mock", medvault, json=profile_body())
    kb.reconcile()
    assert kb.call("GET", "/v1/profiles/medvault-mock", other).status_code == 404
    assert kb.results_in_feed(other) == []
    d = kb.doc(other, "/Medical/Ammi/lab.pdf")
    assert kb.call("GET", f"/v1/documents/{d['document_id']}/results/medvault-mock", other).status_code == 404


def test_profile_status_reports_counts(kb):
    tok = kb.issue("local-test:/Medical")
    kb.call("PUT", "/v1/profiles/medvault-mock", tok, json=profile_body())
    kb.reconcile()
    body = kb.call("GET", "/v1/profiles/medvault-mock", tok).json()
    assert body["counts"] == {"current": 2, "stale": 0, "pending": 0, "failed": 0}
    assert body["definition"]["model"] == {"provider": "mock"}
    assert body["scope"] == [{"source_id": "local-test", "path_prefix": "/Medical"}]


# -- the Anthropic provider, against a stand-in client ----------------------------


class FakeAnthropic:
    def __init__(self, stop_reason="end_turn", text='{"title": "Lipids", "page": 2}'):
        self.sent = None
        self.stop_reason, self.text = stop_reason, text
        self.beta = self
        self.messages = self

    def create(self, **kwargs):
        self.sent = kwargs

        class Block:
            type = "text"
            text = self.text

        class Usage:
            input_tokens, output_tokens = 1200, 80

        class Response:
            stop_reason = self.stop_reason
            stop_details = None
            content = [Block()]
            model = "claude-opus-5-5"
            usage = Usage()

        return Response()


def test_anthropic_request_carries_schema_effort_and_fallback():
    fake = FakeAnthropic()
    definition = {"schema": SCHEMA, "prompt": {"system": "sys", "user": "go"},
                  "model": {"provider": "anthropic", "name": "claude-opus-5-5", "effort": "high"}}
    result = AnthropicProvider(client=fake).extract(b"%PDF-1.4", "application/pdf", definition)
    assert result.output == {"title": "Lipids", "page": 2}
    assert result.model_used == "claude-opus-5-5" and result.tokens_in == 1200
    sent = fake.sent
    assert sent["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "high"}
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert sent["messages"][0]["content"][0]["type"] == "document"


def test_anthropic_refusal_and_truncation_fail_the_run():
    definition = {"schema": SCHEMA, "prompt": {}, "model": {"provider": "anthropic"}}
    with pytest.raises(ExtractionError, match="declined"):
        AnthropicProvider(client=FakeAnthropic("refusal")).extract(b"%PDF", "application/pdf", definition)
    with pytest.raises(ExtractionError, match="cut off"):
        AnthropicProvider(client=FakeAnthropic("max_tokens")).extract(b"%PDF", "application/pdf", definition)
    with pytest.raises(ExtractionError, match="PDF, JPEG or PNG"):
        AnthropicProvider(client=FakeAnthropic()).extract(b"II*", "image/heic", definition)


def test_identical_definitions_in_different_profiles_share_one_call(kb):
    """One profile per person, same schema/prompt/model: the same report in two
    people's folders costs one call, and each profile still gets its own run."""
    tok = kb.issue("local-test:/Medical")
    kb.env.write("Medical/Abba/lab-copy.pdf", "%PDF ammi lab")  # Ammi's report, also in Abba's folder
    kb.env.sync()
    ammi = profile_body(scope=[{"source_id": "local-test", "path_prefix": "/Medical/Ammi"}])
    abba = profile_body(scope=[{"source_id": "local-test", "path_prefix": "/Medical/Abba"}])
    a = kb.call("PUT", "/v1/profiles/medvault-p1", tok, json=ammi).json()
    b = kb.call("PUT", "/v1/profiles/medvault-p2", tok, json=abba).json()
    assert a["version"] == b["version"]  # same definition, same hash
    report = kb.reconcile()
    assert sorted(kb.model.calls) == [b"%PDF abba rx", b"%PDF ammi lab"]  # lab read once
    assert report.shared == 1
    first = kb.result(tok, "/Medical/Ammi/lab.pdf", "medvault-p1")["run"]
    copy = kb.result(tok, "/Medical/Abba/lab-copy.pdf", "medvault-p2")["run"]
    assert copy["output"] == first["output"] and copy["run_id"] != first["run_id"]
    assert copy["trigger"] == "shared" and copy["tokens"] == {"in": None, "out": None}
    assert copy["model_used"] == first["model_used"]
    feed = {(c["profile"], c["path"]) for c in kb.results_in_feed(tok)}
    assert ("medvault-p2", "/Medical/Abba/lab-copy.pdf") in feed


def test_different_definitions_do_not_share(kb):
    tok = kb.issue("local-test:/Medical/Ammi")
    kb.call("PUT", "/v1/profiles/claude-ish", tok, json=profile_body(name="model-a"))
    kb.call("PUT", "/v1/profiles/local-ish", tok, json=profile_body(name="model-b"))
    kb.reconcile()
    assert len(kb.model.calls) == 2  # same file, two definitions, two calls


def test_an_empty_scope_means_nothing_not_everything(kb):
    """`scope: []` covers no documents. Only an *absent* scope defaults to the
    app's grants — sending `[]` must never fan out across every folder."""
    tok = kb.issue("local-test:/Medical")
    body = kb.call("PUT", "/v1/profiles/medvault-p9", tok, json=profile_body(scope=[])).json()
    assert body["scope"] == []
    assert body["counts"] == {"current": 0, "stale": 0, "pending": 0, "failed": 0}
    kb.reconcile()
    assert kb.model.calls == []
