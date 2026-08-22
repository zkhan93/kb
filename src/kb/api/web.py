"""Where the frontend lives, and how the API finds it.

The UI is a separate application: a Vite build under `web/`, with its own
dependencies, its own build, and no import that crosses into this package. It
talks to this API over HTTP like any other client, which is the point — the
same endpoints serve the browser, a script, and eventually an MCP server, so
none of them can quietly become privileged.

That leaves one job here: locate the built bundle and serve it, or say clearly
why it is missing. Nothing in this module knows what a document is.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Bundled into the wheel by `hatch build` after `npm run build` copies here.
PACKAGED = Path(__file__).parent / "web_dist"

#: The working tree: src/kb/api/web.py -> repo root -> web/dist.
IN_TREE = Path(__file__).resolve().parents[3] / "web" / "dist"

BUILD_HINT = """\
The UI has not been built yet. From the repository root:

    cd web && npm install && npm run build

Or develop the two halves separately, which is the usual loop:

    cd web && npm run dev        # http://localhost:5173, proxies /api here
"""


def _is_build(path: Path) -> bool:
    return (path / "index.html").is_file()


def resolve_dist(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    """Find the built frontend.

    A named location — the argument, or KB_WEB_DIST — is the whole answer: if
    it holds no build, the result is None rather than something else. Serving a
    different bundle than the one an operator pointed at is worse than serving
    none, because the mistake is invisible.

    Only when nothing is named do we search: the copy bundled into the wheel,
    then the working tree, so a developer who has run `npm run build` once gets
    a served UI with no configuration at all.
    """
    named = explicit or os.environ.get("KB_WEB_DIST")
    if named:
        path = Path(named)
        return path if _is_build(path) else None

    return next((c for c in (PACKAGED, IN_TREE) if _is_build(c)), None)


def missing_page() -> str:
    """What to show at / when there is no bundle.

    A blank page or a bare 404 here sends people reading Python source to find
    out that they needed to run npm. So the page says it.
    """
    return (
        "<!doctype html><meta charset=utf-8><title>kb · no UI built</title>"
        "<style>body{font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;"
        "max-width:56ch;margin:12vh auto;padding:0 4vw;color:#141922;background:#eaedf2}"
        "@media(prefers-color-scheme:dark){body{color:#e3e8f0;background:#0e1218}}"
        "pre{white-space:pre-wrap}a{color:#3a4ba3}</style>"
        "<h1>kb/register</h1>"
        f"<pre>{BUILD_HINT}</pre>"
        "<p>The API itself is up: "
        "<a href='/api/docs'>/api/docs</a> · <a href='/api/overview'>/api/overview</a></p>"
    )
