"""The layering rule, enforced.

Architecture documents describe intent; this describes reality, and fails the
build when the two diverge. Every component may import only from the
components below it. A violation here is not a style nit — it means a
component has learned something it was deliberately kept ignorant of.

Kept in sync with docs/architecture.md.
"""

from __future__ import annotations

import pathlib
import re

#: component -> components it may import from
ALLOWED: dict[str, set[str]] = {
    # The shared vocabulary. Depends on nothing, so everything may depend on it.
    "events": set(),
    # Credential references. A leaf utility: it resolves and redacts secrets
    # and must not know what a document is.
    "credentials": set(),
    # `.env` loading. A leaf, and read only at an entrypoint: every other
    # component keeps taking its configuration from os.environ, so there is
    # exactly one config mechanism to reason about.
    "env": set(),
    # A managed secret store. A leaf on purpose: it depends on nothing, so
    # nothing in the platform can reach a credential by accident. Note it is
    # NOT importable from connectors — a connector receives a resolved value or
    # a store handed to it, and never goes looking for secrets itself.
    "secrets": set(),
    # App tokens and grants: who may read what. Policy over the registry's
    # apps table; knows nothing of connectors or HTTP, so the CLI can issue
    # tokens without the web stack.
    "access": {"registry"},
    # AI extraction for app profiles. Reads registry, honours access scopes;
    # never reaches storage — the job handler supplies the bytes.
    "extraction": {"events", "registry", "access"},
    # Layer 1. Knows the outside world and the vocabulary — nothing else.
    # Critically: no knowledge of the registry, so a new provider stays cheap.
    # Connectors resolve their own credential references at point of use —
    # that is precisely their job. They still cannot see the registry.
    "connectors": {"events", "credentials"},
    # The spine. Persistence only; no policy.
    "registry": {"events"},
    # The membrane. Needs registry history to resolve identity.
    # Must NOT import connectors: it works on observations, not providers.
    "identity": {"events", "registry"},
    # Enrichment. Reads and writes artifacts; knows nothing about sources.
    "processing": {"events", "registry"},
    "retrieval": {"events", "registry"},
    # The background queue. Depends on the registry (its table) and, in its
    # handlers, on the orchestrator and connector factory — it drives the core,
    # it is not part of it.
    "jobs": {"events", "registry", "sync", "connectors", "processing", "secrets", "extraction"},
    # The process launcher for `kb up`. It shells out to entrypoints; it
    # imports no platform code, so it depends on nothing.
    "supervisor": set(),
    # The only place the layers meet. May depend on the connector *contract*,
    # never on a concrete connector.
    "sync": {"events", "registry", "identity", "processing", "connectors.base"},
    # Surfaces. Drive the orchestrator; never reach past it into identity.
    "api": {"events", "env", "registry", "sync", "processing", "retrieval", "credentials",
            "secrets", "connectors.factory", "access", "extraction"},
    "mcp": {"events", "env", "registry", "sync", "processing", "retrieval", "credentials",
            "secrets", "connectors.factory", "access", "extraction"},
    "cli": {"events", "env", "registry", "sync", "processing", "retrieval", "connectors",
            "api", "credentials", "secrets", "jobs", "supervisor", "access"},
}

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "kb"


def _component(rel: str) -> str:
    parts = rel.split("/")
    return parts[0] if len(parts) > 1 else parts[0].removesuffix(".py")


def test_no_component_reaches_sideways_or_upward():
    violations: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel == "__init__.py":
            continue
        comp = _component(rel)
        allowed = ALLOWED.get(comp)
        assert allowed is not None, (
            f"{rel} belongs to unknown component {comp!r}: add it to ALLOWED "
            "here and to docs/architecture.md, or it has no defined place in "
            "the architecture"
        )
        text = path.read_text()
        # Both forms, or `import kb.a.b as c` becomes a silent way round the rule.
        targets = [m.group(1) for m in re.finditer(r"^from kb\.([\w.]+) import", text, re.M)]
        targets += [m.group(1) for m in re.finditer(r"^import kb\.([\w.]+)", text, re.M)]
        for target in targets:
            if target.split(".")[0] == comp:
                continue
            if target.split(".")[0] in allowed:
                continue
            if any(target.startswith(a) for a in allowed):
                continue
            violations.append(f"{rel}: {comp} -> kb.{target} (allowed: {sorted(allowed)})")

    assert not violations, "layering violations:\n  " + "\n  ".join(violations)


def test_connectors_never_import_the_registry():
    """The single most important rule.

    A connector that can see the registry will start resolving identity, and
    then every new provider costs a project instead of a weekend.
    """
    offenders = [
        p.relative_to(SRC).as_posix()
        for p in (SRC / "connectors").rglob("*.py")
        if "kb.registry" in p.read_text()
    ]
    assert not offenders, f"connectors must not know the registry exists: {offenders}"
