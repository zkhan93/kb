"""Layer 2 — the canonical registry: the platform's spine.

Everything hangs off a platform-issued `document_id`, never a path or filename.
"""

from kb.registry.models import (
    App,
    AppGrant,
    Base,
    ConnectorState,
    ContentObject,
    DerivedArtifact,
    Document,
    DocumentEventLog,
    DocumentLocation,
    DocumentStatus,
    DocumentVersion,
    Source,
    SourceFolder,
)
from kb.registry.store import Registry

__all__ = [
    "App",
    "AppGrant",
    "Base",
    "ConnectorState",
    "ContentObject",
    "DerivedArtifact",
    "Document",
    "DocumentEventLog",
    "DocumentLocation",
    "DocumentStatus",
    "DocumentVersion",
    "Source",
    "SourceFolder",
    "Registry",
]
