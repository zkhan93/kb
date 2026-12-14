"""Text extraction through an external docling-serve, over HTTP.

kb stays light: no layout models, no OCR engines, no GPU in this process. It
sends a file's bytes to a docling-serve the operator runs somewhere with the
horsepower, and keeps the page-structured markdown that comes back.

Configured from kb's own settings (`extraction.docling`), not the environment,
so pointing kb at a different server is a form submit.

Three properties the rest of kb relies on:

  * **The server's address is not part of the cache key; its version and
    options are.** Moving docling to another host re-extracts nothing.
    Upgrading docling, or turning on forced OCR, re-extracts everything — the
    old text is no longer what this configuration would produce.
  * **Transient failures raise; nothing about them is cached.** An unreachable
    server, a timeout, or a GPU out of memory leaves the document without text,
    and the next sync pass retries it. Caching a failure would freeze it.
  * **Files docling cannot read are answered locally**, and that answer is
    cached: an unsupported format is a property of the bytes, not of the moment.
"""

from __future__ import annotations

import posixpath
import time
from dataclasses import dataclass
from typing import Any

SETTING_KEY = "extraction.docling"

#: Every docling option kb exposes, with its default. Anything here is part of
#: the cache key, so the list is deliberately short: only what changes the text.
OPTION_DEFAULTS: dict[str, Any] = {
    "do_ocr": True,             # OCR regions that are pixels (scans, photos)
    "force_ocr": False,         # OCR every page, ignoring embedded text
    "ocr_engine": "easyocr",
    "table_mode": "fast",       # fast | accurate
    "pdf_backend": "dlparse_v4",
}

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "url": "",
    "timeout_seconds": 600,
    "options": dict(OPTION_DEFAULTS),
    # Recorded by the last successful connection test. Used for the cache key
    # when the server cannot be asked right now.
    "server_version": None,
}

TABLE_MODES = ("fast", "accurate")
OCR_ENGINES = ("easyocr", "tesseract", "tesserocr", "rapidocr", "ocrmac", "auto")

#: Formats docling-serve converts, by file extension. It detects the format from
#: the filename, so office files (all ZIP inside) need their real extension.
SUPPORTED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".xhtml", ".md",
    ".csv", ".adoc", ".asciidoc", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
    ".bmp", ".webp",
}
#: Plain text needs no server: decoded here, exactly.
TEXT_EXTENSIONS = {".txt", ".text", ".log", ".json", ".yaml", ".yml", ".xml", ".ini", ".cfg", ".toml"}

PAGE_BREAK = "<!-- kb:page-break -->"


class SettingsError(ValueError):
    """A settings value the operator must fix. The message says how."""


class DoclingError(RuntimeError):
    """A conversion did not produce text. Transient by assumption: not cached."""


def normalise(raw: dict[str, Any] | None, *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate a settings submission, filling defaults. Raises SettingsError."""
    raw = raw or {}
    base = {**DEFAULTS, **(previous or {})}
    out: dict[str, Any] = {
        "enabled": bool(raw.get("enabled", base["enabled"])),
        "url": str(raw.get("url", base["url"]) or "").strip().rstrip("/"),
        "timeout_seconds": raw.get("timeout_seconds", base["timeout_seconds"]),
        "server_version": base.get("server_version"),
    }
    if out["url"] and not out["url"].startswith(("http://", "https://")):
        raise SettingsError("the docling URL must start with http:// or https://")
    if out["enabled"] and not out["url"]:
        raise SettingsError("set the docling URL before enabling it")
    try:
        out["timeout_seconds"] = int(out["timeout_seconds"])
    except (TypeError, ValueError) as exc:
        raise SettingsError("timeout_seconds must be a whole number of seconds") from exc
    if not 10 <= out["timeout_seconds"] <= 7200:
        raise SettingsError("timeout_seconds must be between 10 and 7200")

    opts_in = raw.get("options") or {}
    opts = {**OPTION_DEFAULTS, **(base.get("options") or {}), **opts_in}
    opts = {k: opts[k] for k in OPTION_DEFAULTS}  # drop anything unknown
    opts["do_ocr"] = bool(opts["do_ocr"])
    opts["force_ocr"] = bool(opts["force_ocr"])
    if opts["table_mode"] not in TABLE_MODES:
        raise SettingsError(f"table_mode must be one of {', '.join(TABLE_MODES)}")
    if opts["ocr_engine"] not in OCR_ENGINES:
        raise SettingsError(f"ocr_engine must be one of {', '.join(OCR_ENGINES)}")
    out["options"] = opts

    # A different server may run a different docling; forget the old version
    # rather than file new text under it.
    if previous and previous.get("url") != out["url"]:
        out["server_version"] = None
    return out


# -- the client -------------------------------------------------------------


@dataclass
class Conversion:
    pages: list[str]
    markdown: str
    status: str
    errors: list[str]
    processing_time: float | None


class DoclingClient:
    """docling-serve's async API: submit, poll, fetch.

    The async path, not the synchronous one, because a synchronous request gives
    up after the server's own short wait and a long PDF will always outlast it.
    """

    def __init__(self, url: str, *, timeout_seconds: int = 600, http: Any | None = None) -> None:
        self.url = url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._http = http

    def _client(self):
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=httpx.Timeout(30.0, read=60.0))
        return self._http

    def version(self) -> dict[str, Any]:
        """The server's component versions. Raises DoclingError if unreachable."""
        try:
            r = self._client().get(f"{self.url}/version")
        except Exception as exc:  # noqa: BLE001 — any transport failure reads the same to an operator
            raise DoclingError(f"cannot reach docling at {self.url}: {exc}") from exc
        if r.status_code != 200:
            raise DoclingError(f"docling at {self.url} answered /version with HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as exc:
            raise DoclingError(f"{self.url}/version did not return JSON — is this a docling-serve?") from exc

    def convert(self, filename: str, data: bytes, options: dict[str, Any]) -> Conversion:
        http = self._client()
        form: dict[str, str] = {
            "to_formats": "md",
            "image_export_mode": "placeholder",
            "md_page_break_placeholder": PAGE_BREAK,
            "do_ocr": str(bool(options["do_ocr"])).lower(),
            "force_ocr": str(bool(options["force_ocr"])).lower(),
            "ocr_engine": options["ocr_engine"],
            "table_mode": options["table_mode"],
            "pdf_backend": options["pdf_backend"],
            "document_timeout": str(self.timeout_seconds),
        }
        try:
            r = http.post(
                f"{self.url}/v1/convert/file/async",
                data=form,
                files={"files": (filename, data, "application/octet-stream")},
            )
        except Exception as exc:  # noqa: BLE001
            raise DoclingError(f"cannot reach docling at {self.url}: {exc}") from exc
        if r.status_code != 200:
            raise DoclingError(f"docling rejected the file: HTTP {r.status_code} {r.text[:200]}")
        task_id = r.json().get("task_id")
        if not task_id:
            raise DoclingError("docling accepted the file but returned no task id")

        deadline = time.monotonic() + self.timeout_seconds
        status = "pending"
        while time.monotonic() < deadline:
            try:
                p = http.get(f"{self.url}/v1/status/poll/{task_id}", params={"wait": 5})
            except Exception as exc:  # noqa: BLE001
                raise DoclingError(f"lost contact with docling while it worked: {exc}") from exc
            if p.status_code != 200:
                raise DoclingError(f"docling status check failed: HTTP {p.status_code}")
            status = p.json().get("task_status", "")
            if status in ("success", "failure"):
                break
            time.sleep(1.0)
        else:
            raise DoclingError(f"docling did not finish within {self.timeout_seconds}s (last status: {status})")

        if status == "failure":
            # docling-serve reports *why* only in its own log (e.g. CUDA out of
            # memory). Treated as transient: the next pass retries.
            raise DoclingError("docling failed to convert this file — its server log has the reason")

        res = http.get(f"{self.url}/v1/result/{task_id}")
        if res.status_code != 200:
            raise DoclingError(f"docling finished but its result was not available: HTTP {res.status_code}")
        body = res.json()
        doc = body.get("document") or {}
        md = doc.get("md_content") or ""
        conv_status = body.get("status") or "unknown"
        errors = [str(e.get("error_message") or e) if isinstance(e, dict) else str(e) for e in body.get("errors") or []]
        if conv_status not in ("success", "partial_success"):
            raise DoclingError(f"docling could not convert this file ({conv_status}): {'; '.join(errors)[:300]}")
        pages = [p.strip() for p in md.split(PAGE_BREAK)]
        return Conversion(
            pages=pages,
            markdown="\n\n".join(pages),
            status=conv_status,
            errors=errors,
            processing_time=body.get("processing_time"),
        )


# -- version, cached ----------------------------------------------------------

_VERSION_TTL = 600.0
_version_cache: dict[str, tuple[float, str]] = {}


def live_version(url: str, fallback: str | None, *, http: Any | None = None) -> str:
    """The docling version to file text under.

    Asked of the server at most every ten minutes, so an upgrade is noticed
    without a /version call per document. When the server cannot be reached,
    the version recorded at the last connection test stands in.
    """
    now = time.monotonic()
    hit = _version_cache.get(url)
    if hit and now - hit[0] < _VERSION_TTL:
        return hit[1]
    try:
        info = DoclingClient(url, http=http).version()
        version = str(info.get("docling") or info.get("docling-serve") or "unknown")
    except DoclingError:
        return fallback or "unknown"
    _version_cache[url] = (now, version)
    return version


# -- the processor ------------------------------------------------------------


class DoclingProcessor:
    """Produces `extracted_text` through docling-serve.

    Same artifact type as the local fallback, so everything downstream (the
    summary, search, MCP page reads) is indifferent to which one ran — only the
    cache keys differ, which is exactly what makes switching re-extract.
    """

    name = "docling"
    artifact_type = "extracted_text"
    requires: tuple[str, ...] = ()

    def __init__(self, settings: dict[str, Any], *, http: Any | None = None) -> None:
        self.settings = settings
        self._http = http
        self.version = live_version(settings["url"], settings.get("server_version"), http=http)
        # Options change the text; the URL does not. See the module docstring.
        self.config = dict(settings["options"])

    def run(self, ctx) -> dict[str, Any]:
        ext = posixpath.splitext((ctx.filename or "").lower())[1]
        base = {"extractor": "docling", "extractor_version": self.version}

        if ext in TEXT_EXTENSIONS or (not ext and _is_utf8(ctx.load_content())):
            text = _decode(ctx.load_content())
            return {**base, "supported": True, "method": "decode", "text": text,
                    "pages": [text], "page_count": 1, "chars": len(text)}

        if ext not in SUPPORTED_EXTENSIONS:
            return {**base, "supported": False, "method": "none", "text": "", "pages": [],
                    "page_count": 0, "chars": 0,
                    "reason": f"docling does not read {ext or 'files without an extension'}"}

        client = DoclingClient(self.settings["url"], timeout_seconds=self.settings["timeout_seconds"], http=self._http)
        conv = client.convert(posixpath.basename(ctx.filename), ctx.load_content(), self.config)
        return {**base, "supported": True, "method": "docling", "text": conv.markdown,
                "pages": conv.pages, "page_count": len(conv.pages), "chars": len(conv.markdown),
                "status": conv.status, "errors": conv.errors,
                "processing_time": conv.processing_time}


def _is_utf8(data: bytes) -> bool:
    try:
        data[:65536].decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\x00" not in data[:65536]


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")
