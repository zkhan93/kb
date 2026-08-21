"""The processing framework — design rule 4 and 5.

The core platform knows nothing about vectors, PageIndex, or LLMs. It knows
one thing:

    A new content version exists. Which processors want to process it?

Processors declare dependencies; the platform runs the resulting DAG. Outputs
are immutable and cached by

    content_hash + processor + processor_version + config_hash

which buys three properties for free:

  * a rename or move recomputes nothing;
  * the same bytes in a second provider recompute nothing;
  * bumping the summariser's version recomputes summaries only — not OCR.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from kb.registry.store import Registry

ContentLoader = Callable[[], bytes]


def config_hash(config: dict[str, Any] | None) -> str:
    if not config:
        return ""
    blob = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


@dataclass
class ProcessingContext:
    content_hash: str
    mime_type: str | None
    load_content: ContentLoader
    upstream: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Outputs of already-completed processors, keyed by artifact_type."""


class Processor(Protocol):
    name: str
    version: str
    artifact_type: str
    requires: tuple[str, ...]
    config: dict[str, Any] | None

    def run(self, ctx: ProcessingContext) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# M1 processors. Deliberately trivial: the point of the core milestone is to
# prove the *semantics* (identity, caching, DAG ordering), not the quality of
# the intelligence. Docling, OCR, and the local LLM slot in behind these same
# interfaces without the framework changing.
# ---------------------------------------------------------------------------


class ExtractTextProcessor:
    name = "extract_text"
    version = "v1"
    artifact_type = "extracted_text"
    requires: tuple[str, ...] = ()
    config: dict[str, Any] | None = None

    def run(self, ctx: ProcessingContext) -> dict[str, Any]:
        raw = ctx.load_content()
        try:
            text = raw.decode("utf-8")
            decoded = True
        except UnicodeDecodeError:
            # Real extraction (Docling, Tika, OCR) replaces this branch.
            text = ""
            decoded = False
        return {"text": text, "chars": len(text), "decoded": decoded}


class SummaryProcessor:
    name = "summary"
    version = "v1"
    artifact_type = "summary"
    requires = ("extracted_text",)
    config: dict[str, Any] | None = None

    def run(self, ctx: ProcessingContext) -> dict[str, Any]:
        text = ctx.upstream["extracted_text"]["text"]
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        return {
            "summary_short": first_line[:200],
            "word_count": len(text.split()),
            "model": "stub",
        }


@dataclass
class ProcessingResult:
    computed: list[str] = field(default_factory=list)
    """Processors that actually ran."""
    reused: list[str] = field(default_factory=list)
    """Processors whose cached artifact was reused — the whole point."""
    skipped: list[str] = field(default_factory=list)
    """Processors whose dependencies were unavailable."""


class ProcessingService:
    def __init__(self, registry: Registry, processors: list[Processor] | None = None) -> None:
        self.r = registry
        self.processors = processors if processors is not None else [
            ExtractTextProcessor(),
            SummaryProcessor(),
        ]

    def _ordered(self) -> list[Processor]:
        """Topological sort by declared artifact dependencies."""
        produced: set[str] = set()
        remaining = list(self.processors)
        ordered: list[Processor] = []
        while remaining:
            ready = [p for p in remaining if set(p.requires) <= produced]
            if not ready:
                # Unsatisfiable dependencies: emit the rest in declared order
                # and let them be skipped at run time.
                ordered.extend(remaining)
                break
            for p in ready:
                ordered.append(p)
                produced.add(p.artifact_type)
                remaining.remove(p)
        return ordered

    def process(
        self, content_hash: str, load_content: ContentLoader, mime_type: str | None = None
    ) -> ProcessingResult:
        """Run the DAG for one content object, reusing whatever is cached."""
        result = ProcessingResult()
        ctx = ProcessingContext(
            content_hash=content_hash, mime_type=mime_type, load_content=load_content
        )

        for proc in self._ordered():
            if not set(proc.requires) <= set(ctx.upstream):
                result.skipped.append(proc.name)
                continue

            ch = config_hash(proc.config)
            cached = self.r.get_artifact(content_hash, proc.name, proc.version, ch)
            if cached is not None:
                ctx.upstream[proc.artifact_type] = cached.data
                result.reused.append(proc.name)
                continue

            data = proc.run(ctx)
            self.r.put_artifact(
                content_hash=content_hash,
                artifact_type=proc.artifact_type,
                processor=proc.name,
                processor_version=proc.version,
                data=data,
                config_hash=ch,
            )
            ctx.upstream[proc.artifact_type] = data
            result.computed.append(proc.name)

        return result
