"""Build a connector from stored source configuration.

The registry stores what a source *is*; this turns that into something that can
be driven. Secret references are resolved here, at the moment of use, so the
platform never holds a credential in memory longer than a scan.
"""

from __future__ import annotations

from typing import Any, Callable

from kb.connectors.local_folder import LocalFolderConnector
from kb.connectors.webdav import WebDavConnector


def _local(config: dict[str, Any]) -> LocalFolderConnector:
    root = config.get("root")
    if not root:
        raise ValueError("local_folder source needs a root")
    return LocalFolderConnector(root, ignore_hidden=config.get("ignore_hidden", True))


#: kind -> builder. A new provider adds one line.
BUILDERS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "local_folder": _local,
    "webdav": WebDavConnector.from_config,
}

#: Config keys each kind understands, for `kb source add` validation and help.
SCHEMA: dict[str, dict[str, str]] = {
    "local_folder": {
        "root": "absolute path to scan (required)",
        "ignore_hidden": "skip dotfiles (default true)",
    },
    "webdav": {
        "base_url": "e.g. https://cloud.example.com/remote.php/dav/files/alice (required)",
        "username": "account name",
        "password_ref": "credential reference, e.g. env:KB_NEXTCLOUD_APP_PASSWORD",
        "root_path": "subdirectory to scan (default /)",
        "flavor": "nextcloud | owncloud | generic — generic has no stable file ids",
        "verify_tls": "set false only for a self-signed internal server",
    },
}


def build(kind: str, config: dict[str, Any]):
    builder = BUILDERS.get(kind)
    if builder is None:
        raise ValueError(
            f"no connector for kind {kind!r}. Available: {', '.join(sorted(BUILDERS))}"
        )
    return builder(config)


def kinds() -> list[str]:
    return sorted(BUILDERS)
