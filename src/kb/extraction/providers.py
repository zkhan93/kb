"""The models that read a file for a profile. One small class per provider.

Each takes the file's bytes and the profile definition, and returns JSON
matching the profile's schema plus the provenance kb records: which model
actually answered and what it cost in tokens. Ported from MedVault's
extractors, which proved the prompts and the shapes.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
PDF = "application/pdf"
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"


class ExtractionError(Exception):
    """The run failed. The message is shown to the app, so write it for a person."""


class UnsupportedFile(ExtractionError):
    """This provider cannot read this kind of file; retrying will not help."""


@dataclass
class Result:
    output: dict[str, Any]
    model_used: str
    tokens_in: int | None = None
    tokens_out: int | None = None


class Provider(Protocol):
    name: str

    def extract(self, data: bytes, mime_type: str, definition: dict[str, Any]) -> Result: ...


def sniff_mime(data: bytes, fallback: str | None) -> str:
    """Storage servers often say octet-stream; the first bytes don't lie."""
    head = data[:12]
    if head.startswith(b"%PDF-"):
        return PDF
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return fallback or "application/octet-stream"


def _validate(output: Any, schema: dict[str, Any]) -> dict[str, Any]:
    try:
        import jsonschema
    except ModuleNotFoundError:  # validation is a safety net, not a requirement
        return output
    try:
        jsonschema.validate(output, schema)
    except jsonschema.ValidationError as exc:
        raise ExtractionError(f"the model's output did not match the schema: {exc.message}") from exc
    return output


class AnthropicProvider:
    """Claude, reading the PDF or image directly, with schema-constrained output."""

    name = "anthropic"

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ModuleNotFoundError as exc:
                raise ExtractionError('the anthropic provider needs: pip install -e ".[ai]"') from exc
            self._client = anthropic.Anthropic()
        return self._client

    def extract(self, data: bytes, mime_type: str, definition: dict[str, Any]) -> Result:
        b64 = base64.standard_b64encode(data).decode()
        if mime_type == PDF:
            source = {"type": "document", "source": {"type": "base64", "media_type": PDF, "data": b64}}
        elif mime_type in IMAGE_TYPES:
            source = {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": b64}}
        else:
            raise UnsupportedFile(f"Claude can't read {mime_type}. Save it as PDF, JPEG or PNG.")

        model = definition.get("model", {})
        prompt = definition.get("prompt", {})
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": definition["schema"]},
        }
        if model.get("effort"):
            output_config["effort"] = model["effort"]

        response = self._get_client().beta.messages.create(
            model=model.get("name") or DEFAULT_ANTHROPIC_MODEL,
            max_tokens=16000,
            system=prompt.get("system") or "",
            output_config=output_config,
            # On a safety-classifier decline, the API re-runs on a fallback
            # model within the same call; `response.model` says who answered.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{
                "role": "user",
                "content": [source, {"type": "text", "text": prompt.get("user") or "Extract the data."}],
            }],
        )
        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            raise ExtractionError(f"Claude declined to read this document ({category or 'no category'})")
        if response.stop_reason == "max_tokens":
            raise ExtractionError("extraction was cut off: the document produced more data than fits in one response")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if not text:
            raise ExtractionError("Claude returned no structured output")
        try:
            output = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExtractionError(f"Claude's output was not valid JSON: {exc}") from exc
        return Result(
            output=_validate(output, definition["schema"]),
            model_used=response.model,
            tokens_in=response.usage.input_tokens,
            tokens_out=response.usage.output_tokens,
        )


class OllamaProvider:
    """A local vision model. Nothing leaves the machine. PDFs become page images."""

    name = "ollama"

    def __init__(self, url: str | None = None, max_pages: int | None = None) -> None:
        self.url = (url or os.environ.get("KB_OLLAMA_URL") or "http://localhost:11434").rstrip("/")
        self.max_pages = max_pages or int(os.environ.get("KB_OLLAMA_MAX_PAGES", "10"))

    def _pages(self, data: bytes) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="kb-ollama-") as tmp:
            pdf = Path(tmp) / "in.pdf"
            pdf.write_bytes(data)
            try:
                subprocess.run(
                    ["pdftoppm", "-png", "-r", "150", "-l", str(self.max_pages), str(pdf), str(Path(tmp) / "page")],
                    check=True, capture_output=True, timeout=120,
                )
            except FileNotFoundError as exc:
                raise ExtractionError("reading PDFs locally needs poppler's pdftoppm installed") from exc
            except subprocess.CalledProcessError as exc:
                raise ExtractionError(f"could not render the PDF: {exc.stderr.decode(errors='replace')[:200]}") from exc
            return [base64.standard_b64encode(p.read_bytes()).decode() for p in sorted(Path(tmp).glob("page*.png"))]

    def extract(self, data: bytes, mime_type: str, definition: dict[str, Any]) -> Result:
        import httpx

        if mime_type == PDF:
            images = self._pages(data)
        elif mime_type in IMAGE_TYPES:
            images = [base64.standard_b64encode(data).decode()]
        else:
            raise UnsupportedFile(f"can't read {mime_type}. Save it as PDF, JPEG or PNG.")

        model = definition.get("model", {}).get("name")
        if not model:
            raise ExtractionError("an ollama profile must name its model")
        prompt = definition.get("prompt", {})
        try:
            resp = httpx.post(
                f"{self.url}/api/chat",
                json={
                    "model": model,
                    "stream": False,
                    "format": definition["schema"],
                    "options": {"temperature": 0},
                    "messages": [
                        {"role": "system", "content": prompt.get("system") or ""},
                        {"role": "user", "content": prompt.get("user") or "Extract the data.", "images": images},
                    ],
                },
                timeout=600,
            )
        except httpx.HTTPError as exc:
            raise ExtractionError(f"could not reach Ollama at {self.url}: {exc}") from exc
        if resp.status_code != 200:
            raise ExtractionError(f"Ollama returned {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        try:
            output = json.loads((body.get("message") or {}).get("content") or "null")
        except json.JSONDecodeError as exc:
            raise ExtractionError(f"Ollama's output was not valid JSON: {exc}") from exc
        return Result(
            output=_validate(output, definition["schema"]),
            model_used=model,
            tokens_in=body.get("prompt_eval_count"),
            tokens_out=body.get("eval_count"),
        )


def minimal_instance(schema: dict[str, Any]) -> Any:
    """The smallest value that satisfies a (simple) JSON Schema."""
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return minimal_instance(schema[key][0])
    kind = schema.get("type")
    if isinstance(kind, list):
        if "null" in kind:
            return None
        kind = kind[0]
    if kind == "object":
        props = schema.get("properties", {})
        return {k: minimal_instance(props[k]) for k in schema.get("required", []) if k in props}
    if kind == "array":
        return []
    if kind == "string":
        return ""
    if kind in ("number", "integer"):
        return 0
    if kind == "boolean":
        return False
    return None


class MockProvider:
    """For development: schema-valid output with no model and no cost."""

    name = "mock"

    def extract(self, data: bytes, mime_type: str, definition: dict[str, Any]) -> Result:
        return Result(output=minimal_instance(definition["schema"]), model_used="mock")


PROVIDERS = ("anthropic", "ollama", "mock")


def default_providers() -> dict[str, Provider]:
    return {"anthropic": AnthropicProvider(), "ollama": OllamaProvider(), "mock": MockProvider()}
