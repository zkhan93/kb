"""Read a `.env` file, once, at the edge of the process.

Nothing else in the platform reads this file. Every component keeps taking its
configuration from `os.environ` — the two entrypoints (`kb.cli` and the API's
`app_from_env`) call `load()` before anything else runs, and after that a `.env`
is indistinguishable from an exported variable. That is deliberate: config
resolution stays one mechanism, and a library user who imports `kb` gets no
surprise file reads.

The rule that matters: **the real environment always wins.** A variable already
set is never overwritten, so

    KB_API_TOKEN=other-token kb serve

does what it looks like it does even with a `.env` sitting next to it.

This is also where `env:` credential references get their values from in
practice. `password_ref=env:KB_NEXTCLOUD_APP_PASSWORD` resolves against the
process environment (see `credentials.py`), so before this module existed the
reference worked only if you remembered to export the variable in every shell.
Which means a `.env` here holds real secrets, and is treated accordingly: it is
never printed, never logged, and its permissions are checked.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Where to stop walking up. Beyond a project root we would be picking up a
#: stranger's file — loading `~/.env` because someone ran `kb` from their home
#: directory is a genuinely bad surprise.
ROOT_MARKERS = ("pyproject.toml", ".git")

MAX_DEPTH = 12


def find(start: str | os.PathLike[str] | None = None) -> Path | None:
    """The nearest `.env`, searching upward but never past a project root."""
    if override := os.environ.get("KB_ENV_FILE"):
        path = Path(override).expanduser()
        return path if path.is_file() else None

    here = Path(start) if start else Path.cwd()
    for directory in [here, *here.parents][:MAX_DEPTH]:
        candidate = directory / ".env"
        if candidate.is_file():
            return candidate
        if any((directory / marker).exists() for marker in ROOT_MARKERS):
            break
    return None


def parse(text: str) -> tuple[dict[str, str], list[int]]:
    """`KEY=VALUE` lines. Comments, blanks and a leading `export` are fine.

    Returns the values and the line numbers that made no sense, so a typo is
    reported rather than silently dropping the variable it was meant to set.
    No interpolation: `$OTHER` stays literal, because a config file that
    evaluates is a config file that surprises.
    """
    values: dict[str, str] = {}
    malformed: list[int] = []

    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key or any(c in key for c in " \t\"'"):
            malformed.append(number)
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value

    return values, malformed


def load(path: str | os.PathLike[str] | None = None) -> tuple[list[str], list[str]]:
    """Apply a `.env` to `os.environ`, without overwriting anything.

    Returns `(applied_keys, warnings)`. Keys, never values — the caller may
    print what was loaded, and must not be able to print a secret by accident.
    """
    found = Path(path) if path else find()
    if found is None or not found.is_file():
        return [], []

    warnings: list[str] = []
    try:
        mode = found.stat().st_mode
    except OSError:
        mode = 0
    if mode & 0o077:
        # It holds credentials by design, so the same standard as the secret
        # store applies. A warning rather than a refusal: it is the operator's
        # machine, and failing to start over a permission bit is worse.
        warnings.append(f"{found} is readable by others — chmod 600 it")

    values, malformed = parse(found.read_text())
    if malformed:
        warnings.append(
            f"{found}: ignored unparseable line(s) {', '.join(map(str, malformed))} "
            "— expected KEY=VALUE"
        )

    applied = [key for key in values if key not in os.environ]
    for key in applied:
        os.environ[key] = values[key]
    return applied, warnings


def report(applied: list[str], warnings: list[str]) -> list[str]:
    """Lines worth printing at startup. Deliberately names no value."""
    lines = [f"warning: {w}" for w in warnings]
    if applied:
        lines.append(f"loaded {len(applied)} setting(s) from .env: {', '.join(sorted(applied))}")
    return lines
