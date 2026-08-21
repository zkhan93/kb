"""The connector contract.

Six methods and a capability declaration. That is the entire surface a new
provider must implement. If a source can enumerate objects, hand over bytes,
and expose some change signal (a real feed, or just ETag/mtime for scan-based
reconciliation), it can be a connector.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from kb.events import Capabilities, ChangeBatch, CheckResult, SourceObservation


@runtime_checkable
class SourceConnector(Protocol):
    """A read-only view onto one external content source."""

    #: Stable slug identifying the provider kind, e.g. "dropbox", "local_folder".
    kind: str

    @property
    def capabilities(self) -> Capabilities:
        """Declared once; drives the identity engine's resolution strategy."""
        ...

    def check(self) -> CheckResult:
        """Probe the source cheaply and report what was found.

        Must be safe to call against an unconfigured or unreachable source: a
        failure is a CheckResult with ok=False, not an exception. Must not
        enumerate the corpus — one request is the target.
        """
        ...

    def list_changes(self, cursor: dict[str, Any] | None = None) -> ChangeBatch:
        """Report what changed since `cursor`.

        Providers with a change feed return only deltas and a new cursor.
        Providers without one return a full snapshot with
        `enumeration=Enumeration.COMPLETE`, and the identity engine derives
        deletions by set difference. A connector that skips provably-unchanged
        subtrees must report `Enumeration.PARTIAL` and list the prefixes it did
        walk in `scopes`, or the skipped documents are read as deleted.
        """
        ...

    def get_object(self, object_id: str) -> SourceObservation | None:
        """Current observation for one object, or None if it is gone."""
        ...

    def get_content(self, object_id: str) -> bytes:
        """The object's bytes.

        `object_id` is the connector's *addressing key* — the provider's stable
        id where one exists, otherwise the path (see `SourceObservation.address`).

        May return an *exported representation* rather than the byte-identical
        original — Google Docs and Dropbox Paper files have no native
        downloadable form. Callers must not assume round-trip fidelity.
        """
        ...

    def get_metadata(self, object_id: str) -> dict[str, Any]:
        """Provider-native metadata, passed through verbatim for the record."""
        ...

    def get_permissions(self, object_id: str) -> dict[str, Any] | None:
        """Per-object ACLs, or None when the provider cannot report them."""
        ...

    def resolve_path(self, object_id: str) -> str | None:
        """Current path for an object, or None if it is gone."""
        ...
