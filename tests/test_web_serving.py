"""The seam between the API and the UI, which is now a separate application.

The UI lives in web/ as a Vite build. It is served by this process only as a
convenience, over the same public endpoints any other client uses. These tests
pin the three things that keeps honest: the API never depends on the bundle
existing, the bundle never shadows /api, and a missing build says so.
"""

from __future__ import annotations

import pathlib
import re

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from kb.api.app import create_app  # noqa: E402
from kb.api.web import resolve_dist  # noqa: E402


@pytest.fixture
def built(tmp_path):
    """A stand-in for `npm run build` output."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=app></div>")
    (dist / "assets" / "index-abc123.js").write_text("export default 1;")
    return dist


def test_the_api_works_with_no_ui_built(env, tmp_path):
    """The Python side must never require the frontend to have been built.

    A deployment that only uses the HTTP API, or a test run on a machine with
    no node, must not care that web/dist is absent.
    """
    app = create_app(env.session_factory, web_dist=tmp_path / "nonexistent")
    with TestClient(app) as client:
        assert client.get("/api/overview").status_code == 200

        page = client.get("/")
        assert page.status_code == 200
        # And it tells you what to do rather than 404ing into silence.
        assert "npm run build" in page.text
        assert "/api/docs" in page.text


def test_a_built_bundle_is_served_at_the_root(env, built):
    app = create_app(env.session_factory, web_dist=built)
    with TestClient(app) as client:
        assert client.get("/").text.startswith("<!doctype html>")
        assert client.get("/assets/index-abc123.js").status_code == 200


def test_the_bundle_never_shadows_the_api(env, built):
    """The mount sits at /, so route order is load-bearing.

    If StaticFiles were mounted before the API routes, every endpoint would
    become a 404 served as HTML — a failure that looks like a frontend bug for
    a long time before anyone suspects the mount.
    """
    app = create_app(env.session_factory, web_dist=built)
    with TestClient(app) as client:
        assert client.get("/api/overview").status_code == 200
        assert client.get("/api/health").json()["ok"] is True
        # An unknown /api path is still a JSON 404, not the SPA shell.
        missing = client.get("/api/nope")
        assert missing.status_code == 404
        assert missing.headers["content-type"].startswith("application/json")


def test_a_named_location_is_the_whole_answer(built, tmp_path, monkeypatch):
    """Naming a directory must not be able to serve a different one.

    The search over packaged-then-working-tree is a convenience for the
    unconfigured case only. Once an operator names a location, a wrong name has
    to surface as "no UI" — falling back would serve a stale bundle from the
    repository and look like it worked.
    """
    other = tmp_path / "other"
    other.mkdir()
    (other / "index.html").write_text("env")

    monkeypatch.setenv("KB_WEB_DIST", str(other))
    assert resolve_dist(built) == built  # the argument beats the environment
    assert resolve_dist() == other

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("KB_WEB_DIST", str(empty))
    assert resolve_dist() is None
    assert resolve_dist(tmp_path / "nonexistent") is None


def test_the_working_tree_build_is_found_with_no_configuration(monkeypatch):
    """The zero-config path, which is how this is normally run in development."""
    monkeypatch.delenv("KB_WEB_DIST", raising=False)
    from kb.api.web import IN_TREE

    resolved = resolve_dist()
    if (IN_TREE / "index.html").is_file():
        assert resolved == IN_TREE
    else:
        # Nobody has run `npm run build`; that is a legitimate state.
        assert resolved is None


# -- the frontend's side of the contract --------------------------------------

WEB_SRC = pathlib.Path(__file__).resolve().parents[1] / "web" / "src"


def test_the_frontend_only_uses_relative_api_urls():
    """A hardcoded host works in development and breaks everywhere else.

    The bundle is served from whatever origin the API is on — localhost in
    development, a hostname behind a reverse proxy in a real deployment. An
    absolute URL anywhere in the app silently pins it to one of those.
    """
    if not WEB_SRC.is_dir():
        pytest.skip("no web/ checkout")

    offenders = []
    for path in sorted(WEB_SRC.rglob("*")):
        if path.suffix not in {".ts", ".svelte", ".js"}:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"""["'`]https?://[^"'`]*\bapi\b""", line):
                offenders.append(f"{path.relative_to(WEB_SRC)}:{n}: {line.strip()}")

    assert not offenders, "absolute API URLs in the frontend:\n  " + "\n  ".join(offenders)


def test_the_backend_never_imports_the_frontend():
    """The dependency is one-directional, and cheap to keep that way.

    Python may serve web/dist. It may not read the sources, parse the manifest,
    or shell out to npm — each of those makes the build order matter and turns
    a frontend change into a backend failure.
    """
    src = pathlib.Path(__file__).resolve().parents[1] / "src" / "kb"
    # Naming npm in a help string is fine and useful — that is how an operator
    # learns what to run. Reaching for it is not.
    # Reaching into the frontend's files is forbidden everywhere.
    frontend = ("web/src", "node_modules", "package.json")
    # Shelling out is forbidden everywhere EXCEPT the process supervisor, whose
    # whole job is to launch processes — and which, checked below, spawns only
    # Python entrypoints and names no build tool.
    shell_out = ("subprocess", "os.system")
    offenders = []
    for path in src.rglob("*.py"):
        text = path.read_text()
        rel = path.relative_to(src)
        offenders += [f"{rel}: {kw}" for kw in frontend if kw in text]
        if rel.as_posix() == "extraction/providers.py":
            # The local-AI path renders PDF pages with poppler. That one
            # program, and nothing from the frontend toolchain.
            assert '["pdftoppm"' in text and not any(t in text for t in ("npm", "node", "vite"))
            continue
        if rel.as_posix() != "supervisor.py":
            offenders += [f"{rel}: {kw}" for kw in shell_out if kw in text]
    assert not offenders, f"the backend reached into the frontend: {offenders}"

    # The one process launcher must not become a build runner.
    supervisor = (src / "supervisor.py").read_text()
    for tool in ("npm", "vite", "run build", "web/"):
        assert tool not in supervisor, f"supervisor.py must not invoke {tool!r}"
