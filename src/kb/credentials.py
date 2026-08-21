"""Credential references — the platform stores pointers, never secrets.

A source's stored configuration says *which* credential to use and *where to
find it*. The value itself lives in the process environment or a mounted file
and is resolved at request time by the connector that needs it.

This exists because the configuration inspector has to answer "what is
SharePoint connected with?" for an operator, and that question must be
answerable without the answer being readable. A registry row that contains a
refresh token is a credential store, and this is not a credential store.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REDACTED = "••••••••"

#: Config keys whose *values* must never leave the process.
SECRET_KEY = re.compile(
    r"(secret|token|password|passwd|credential|private_key|client_secret|api_key)",
    re.I,
)

#: Keys that merely *point* at a secret and are safe — indeed useful — to show.
REF_KEY = re.compile(r"_ref$|^refs?$", re.I)

#: Recognised credential schemes.
#:
#: `env` and `file` suit immutable deployments, where configuration is baked in
#: and nothing should be settable at runtime. Neither can be written from a web
#: form, which is why `store` exists: a managed store the API can write to, so a
#: source is configurable end to end from the UI without a secret ever entering
#: the registry database or an API response. See kb.secrets.
SCHEMES = frozenset({"env", "file", "store"})


@dataclass(frozen=True)
class CredentialRef:
    """A pointer to a secret. Never the secret."""

    scheme: str
    name: str

    @classmethod
    def parse(cls, raw: str) -> CredentialRef | None:
        if not isinstance(raw, str) or ":" not in raw:
            return None
        scheme, _, name = raw.partition(":")
        if scheme not in SCHEMES or not name:
            return None
        return cls(scheme=scheme, name=name)

    def __str__(self) -> str:
        return f"{self.scheme}:{self.name}"

    def resolve(self, store: Any | None = None) -> str | None:
        """Read the secret. Connectors call this; nothing else should.

        `store` is required for the `store:` scheme and ignored otherwise, so a
        caller that never configures a managed secret needs no store at all.
        """
        if self.scheme == "env":
            return os.environ.get(self.name)
        if self.scheme == "file":
            path = Path(self.name).expanduser()
            return path.read_text().strip() if path.is_file() else None
        if self.scheme == "store":
            if store is None:
                raise ValueError(
                    f"credential {self!s} needs a secret store, but none was "
                    "supplied. Pass one to the connector factory."
                )
            return store.get(self.name)
        return None

    def present(self, store: Any | None = None) -> bool:
        """Whether the secret resolves, without reading it into a return value."""
        if self.scheme == "env":
            return bool(os.environ.get(self.name))
        if self.scheme == "file":
            return Path(self.name).expanduser().is_file()
        if self.scheme == "store":
            return store is not None and store.get(self.name) is not None
        return False


@dataclass(frozen=True)
class CredentialStatus:
    """What the inspector is allowed to know about one credential."""

    key: str
    ref: str
    scheme: str
    location: str
    present: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "ref": self.ref,
            "scheme": self.scheme,
            "location": self.location,
            "present": self.present,
        }


def redact(config: dict[str, Any]) -> dict[str, Any]:
    """Copy config with every secret value replaced.

    Reference keys survive: `secret_ref: "env:KB_DROPBOX_TOKEN"` is not a
    secret, it is the answer to "where does the secret come from?".
    """
    out: dict[str, Any] = {}
    for key, value in config.items():
        if isinstance(value, dict):
            out[key] = redact(value)
        elif REF_KEY.search(key):
            out[key] = value
        elif SECRET_KEY.search(key):
            out[key] = REDACTED
        else:
            out[key] = value
    return out


def credential_statuses(
    config: dict[str, Any], store: Any | None = None
) -> list[CredentialStatus]:
    """Every credential this source references, and whether it resolves."""
    found: list[CredentialStatus] = []
    for key, value in config.items():
        if not REF_KEY.search(key):
            continue
        for raw in value if isinstance(value, list) else [value]:
            ref = CredentialRef.parse(raw)
            if ref is None:
                continue
            found.append(
                CredentialStatus(
                    key=key,
                    ref=str(ref),
                    scheme=ref.scheme,
                    location=ref.name,
                    present=ref.present(store),
                )
            )
    return found


def inline_secret_keys(config: dict[str, Any]) -> list[str]:
    """Keys holding a secret inline instead of a reference.

    Surfaced so the inspector can warn. A secret pasted into source config is
    stored in the database, appears in backups, and is exactly what the
    reference indirection exists to prevent.
    """
    return [
        key
        for key, value in config.items()
        if SECRET_KEY.search(key) and not REF_KEY.search(key) and value not in (None, "")
    ]
