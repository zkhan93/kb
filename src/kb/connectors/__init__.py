"""Layer 1 — the integration layer.

Connectors are the platform's only contract with the outside world. They are
deliberately dumb: enumerate, diff against a cursor, fetch bytes, emit raw
observations. A connector knows nothing about the canonical registry, which is
what keeps a new provider a weekend of work rather than a project.
"""

from kb.connectors.base import SourceConnector
from kb.connectors.factory import COMMON_SCHEMA, SCHEMA, build, kinds
from kb.connectors.local_folder import LocalFolderConnector
from kb.connectors.webdav import WebDavConnector

__all__ = [
    "SourceConnector",
    "LocalFolderConnector",
    "WebDavConnector",
    "build",
    "kinds",
    "SCHEMA",
    "COMMON_SCHEMA",
]
