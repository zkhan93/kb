"""Build a connector from stored source configuration.

The registry stores what a source *is*; this turns that into something that can
be driven. Secret references are resolved here, at the moment of use, so the
platform never holds a credential in memory longer than a scan.
"""

from __future__ import annotations

from typing import Any, Callable

from kb.connectors.local_folder import LocalFolderConnector
from kb.connectors.webdav import WebDavConnector


def _local(config: dict[str, Any], store: Any | None = None) -> LocalFolderConnector:
    root = config.get("root")
    if not root:
        raise ValueError("local_folder source needs a root")
    return LocalFolderConnector(root, ignore_hidden=config.get("ignore_hidden", True))


#: kind -> builder. A new provider adds one line.
BUILDERS: dict[str, Callable[..., Any]] = {
    "local_folder": _local,
    "webdav": WebDavConnector.from_config,
}

#: Config keys each kind understands, for `kb source add` validation and help.
#: Keys every source accepts regardless of kind — cross-cutting concerns the
#: platform interprets, not the connector. Kept apart from per-kind SCHEMA so a
#: connector never has to redeclare them.
COMMON_SCHEMA: dict[str, str] = {
    "refresh_seconds": "how often the scheduler enqueues a scan; 0 disables automatic scanning",
}


SCHEMA: dict[str, dict[str, str]] = {
    "local_folder": {
        "root": "absolute path to scan (required)",
        "ignore_hidden": "skip dotfiles (default true)",
    },
    "webdav": {
        "base_url": "e.g. https://cloud.example.com/remote.php/dav/files/alice (required)",
        "username": "account name",
        "password_ref": "credential reference: store:<id>.password (set from the UI), "
        "env:VAR, or file:/path",
        "root_path": "subdirectory to scan (default /)",
        "flavor": "nextcloud | owncloud | opencloud | generic — generic has no stable file ids",
        "verify_tls": "set false only for a self-signed internal server",
    },
}


def build(kind: str, config: dict[str, Any], store: Any | None = None):
    """Instantiate a connector for a stored source.

    `store` backs the `store:` credential scheme; builders that need no secret
    ignore it.
    """
    builder = BUILDERS.get(kind)
    if builder is None:
        raise ValueError(
            f"no connector for kind {kind!r}. Available: {', '.join(sorted(BUILDERS))}"
        )
    return builder(config, store)


def kinds() -> list[str]:
    return sorted(BUILDERS)
