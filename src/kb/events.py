"""The unified vocabulary between Layer 1 (connectors) and Layer 2 (knowledgebase).

Layer 1 emits *raw source observations*: "at this path, in this source, there is an
object that looks like this." It makes no claim about identity.

The identity engine turns those into *canonical document events*: "this is DOC-123
being moved", "this is new content for DOC-456".

Connectors depend on this module. They depend on nothing else in the platform.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

# ---------------------------------------------------------------------------
# Content hashing
#
# Every hash that reaches the registry is namespaced by its algorithm, because
# providers do not agree on one. Dropbox's `content_hash` is a 4 MiB block-tree
# of SHA-256 digests, not flat SHA-256; Graph offers only `quickXorHash`;
# Nextcloud's `oc:checksums` may be SHA1, MD5 or ADLER32 and is client-supplied.
#
# Without a namespace those all land in one primary key, and the same bytes
# arriving from two providers produce two content objects — silently defeating
# the one property this platform exists to provide. The prefix makes that
# collision impossible to write by accident.
#
# The rule: identity is always the CANONICAL hash. A cheap provider hash is a
# change-detection *hint*, never identity — the same discipline as etags.
# ---------------------------------------------------------------------------

CANONICAL_HASH_ALGORITHM = "sha256"

#: Algorithms we accept as identity. A provider-specific hash is deliberately
#: absent: it may inform change detection, but must never key a content object.
CANONICAL_ALGORITHMS = frozenset({CANONICAL_HASH_ALGORITHM})


def namespaced_hash(hexdigest: str, algorithm: str = CANONICAL_HASH_ALGORITHM) -> str:
    """Tag a bare digest with the algorithm that produced it."""
    return f"{algorithm}:{hexdigest}"


def canonical_hash(data: bytes) -> str:
    return namespaced_hash(hashlib.sha256(data).hexdigest())


def is_canonical_hash(value: str) -> bool:
    algorithm, _, digest = value.partition(":")
    return bool(digest) and algorithm in CANONICAL_ALGORITHMS


# ---------------------------------------------------------------------------
# Capabilities — what a provider can actually do.
#
# Providers differ along exactly three axes that matter for identity
# resolution. A connector declares its axes; the identity engine picks its
# resolution strategy accordingly. This is what makes "integrates with
# anything" honest rather than marketing.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Capabilities:
    """What this connector's provider offers.

    stable_object_id
        The provider issues an ID that survives rename *and* move. When true,
        identity resolution is a lookup. When false, it is a heuristic.
    change_feed
        The provider can report "what changed since cursor X" without a full
        enumeration. When false, every sync is a full snapshot.
    hash_without_download
        The provider reports a usable content hash in listing metadata, so
        content-change detection costs no bytes.
    permissions
        The provider can report per-object ACLs.
    """

    stable_object_id: bool = False
    change_feed: bool = False
    hash_without_download: bool = False
    permissions: bool = False
    propagating_collection_marker: bool = False
    """A collection's etag/marker changes when ANY descendant changes, so an
    unchanged marker proves the whole subtree is unchanged and can be skipped.

    True for Nextcloud/ownCloud/oCIS, whose own desktop clients rely on it:
    "when a file changes, the etag of every parent folder up to the root must
    also change, giving the client a trail to follow down to the changed file."

    Deliberately NOT implied by having collection etags at all. A local
    directory's mtime changes only for *direct* children, so it does not
    propagate and must never be used this way. Nor does it hold for
    external-storage mounts even on Nextcloud, where out-of-band writes never
    touch an etag — which is why a skipped scan yields PARTIAL, not COMPLETE.
    """
    addressable_by_id: bool = False
    """Whether get_content / get_metadata accept the provider's object id.

    Deliberately separate from `stable_object_id`, because the two come apart:
    WebDAV exposes a durable `oc:fileid` that identity resolution can rely on,
    but the protocol addresses resources only by path, so fetching by that id
    is impossible. Conflating them produces 404s on every download.

    Not part of `tier` — this is a mechanical detail of the protocol, not a
    statement about what identity information the provider offers.
    """

    @property
    def tier(self) -> int:
        """1 = thin translation, 2 = partial, 3 = full heuristic machinery.

        Tier 1 providers (Dropbox, Graph, Drive, Box) give us everything.
        Tier 3 (plain SFTP, a local folder) give us nothing but paths and bytes.
        The core must be correct at both extremes.
        """
        core = (self.stable_object_id, self.change_feed, self.hash_without_download)
        if all(core):
            return 1
        if any(core):
            return 2
        return 3

    def as_dict(self) -> dict[str, Any]:
        return {
            "stable_object_id": self.stable_object_id,
            "change_feed": self.change_feed,
            "hash_without_download": self.hash_without_download,
            "permissions": self.permissions,
            "addressable_by_id": self.addressable_by_id,
            "tier": self.tier,
        }


@dataclass
class CheckResult:
    """What a connector learned from one cheap probe of its source.

    Exists because configuring a source and discovering it does not work are
    usually separated by a long first scan. A precheck collapses that: the UI
    can say "authenticated, Nextcloud, file ids present, tier 2" before anything
    is persisted. `unstructured`, Airbyte and Nango all converged on the same
    method independently, which is a strong signal for something that looks
    optional.
    """

    ok: bool
    summary: str
    """One line, written for the person configuring the source, not for a log."""
    detail: dict[str, Any] = field(default_factory=dict)
    capabilities: Capabilities | None = None
    """What the connector will actually claim once configured — which may differ
    from the declared default if, say, the server turns out not to issue ids."""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "summary": self.summary,
            "detail": self.detail,
            "capabilities": self.capabilities.as_dict() if self.capabilities else None,
        }


# ---------------------------------------------------------------------------
# Raw source events (Layer 1 output)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceObservation:
    """One object seen in a source, right now. Asserts existence, not identity."""

    path: str
    name: str
    source_object_id: str | None = None
    is_dir: bool = False
    size: int | None = None
    mime_type: str | None = None
    modified_at: datetime | None = None
    etag: str | None = None
    """Provider version marker: Dropbox `rev`, Graph `cTag`, WebDAV `ETag`.
    Changes when content changes. Cheap proxy for "do I need to re-hash?"."""
    content_hash: str | None = None
    """A CANONICAL, namespaced hash (see `canonical_hash`), or None.

    A connector may only fill this in if it can produce the canonical algorithm.
    Reporting a provider-native hash here is a bug the identity engine rejects
    rather than tolerates — it would fork the content-object namespace and
    silently break cross-provider reuse."""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def parent_path(self) -> str:
        idx = self.path.rstrip("/").rfind("/")
        return self.path[:idx] if idx > 0 else "/"


@dataclass(frozen=True)
class SourceDeletion:
    """An object the provider says is gone.

    Note the nullable id: Dropbox's DeletedMetadata carries a path but no id,
    so path-based resolution is a required fallback even for a tier 1 provider.
    """

    source_object_id: str | None = None
    path: str | None = None


class Enumeration(str, Enum):
    """How complete this batch's listing is — and therefore what absence means.

    This is the single most dangerous thing a connector communicates. Deriving
    deletions from absence is only sound when the listing was actually complete,
    and every scan-based sync engine that skipped this distinction has had the
    outage: Onyx #1161 deleted 976 documents when a network connection dropped,
    and FSCrawler swallows a listing failure and feeds the partial result
    straight into a deletion decision.

    Making it an explicit enum rather than a boolean is what lets a connector
    optimise (skip unchanged subtrees) without silently making deletion
    detection unsafe. ManifoldCF reached the same conclusion in 2010 with its
    MODEL_ALL / MODEL_PARTIAL connector models.
    """

    COMPLETE = "complete"
    """Everything in the source was listed. Absence proves deletion."""

    PARTIAL = "partial"
    """Only some subtrees were walked — the rest were provably unchanged, or
    unreachable. Absence proves deletion ONLY within `ChangeBatch.scopes`."""

    DELTA = "delta"
    """An incremental feed. Absence proves nothing; deletions arrive as
    explicit `SourceDeletion` entries."""


@dataclass
class ChangeBatch:
    """One unit of work from a connector."""

    observations: list[SourceObservation] = field(default_factory=list)
    deletions: list[SourceDeletion] = field(default_factory=list)
    cursor: dict[str, Any] | None = None
    """Structured continuation state, interpreted only by the connector that
    produced it. See Source.cursor for why this is not a single string."""
    enumeration: Enumeration = Enumeration.DELTA
    """What absence in this batch means. See `Enumeration`."""
    scopes: list[str] = field(default_factory=list)
    """PARTIAL only: the collections whose contents were fully listed.

    Not prefixes. Listing `/a` tells you nothing about `/a/b/` if `/a/b` was
    skipped, so coverage is tested against a document's *immediate parent*, not
    against any ancestor. Getting this wrong turns a skipped subtree into a mass
    deletion — the precise failure the enumeration model exists to prevent."""
    has_more: bool = False

    @property
    def is_full_snapshot(self) -> bool:
        return self.enumeration is Enumeration.COMPLETE

    def covers(self, path: str) -> bool:
        """Whether absence of `path` from this batch is evidence of deletion.

        True only if the document's containing collection was actually listed.
        """
        if self.enumeration is Enumeration.COMPLETE:
            return True
        if self.enumeration is Enumeration.DELTA:
            return False
        idx = path.rstrip("/").rfind("/")
        parent = path[:idx] if idx > 0 else "/"
        return any(parent.rstrip("/") == s.rstrip("/") or (parent == "/" and s.rstrip("/") == "")
                   for s in self.scopes)


# ---------------------------------------------------------------------------
# Canonical document events (identity engine output, Layer 2 input)
# ---------------------------------------------------------------------------


class EventType(str, Enum):
    CREATED = "DocumentCreated"
    RENAMED = "DocumentRenamed"
    MOVED = "DocumentMoved"
    CONTENT_CHANGED = "DocumentContentChanged"
    DELETED = "DocumentDeleted"
    RESTORED = "DocumentRestored"
    DUPLICATE_LINKED = "DocumentDuplicateLinked"
    UNCHANGED = "DocumentUnchanged"


#: Events that mean "the bytes are different now" — the only ones that should
#: ever trigger expensive reprocessing. Everything else is bookkeeping.
REPROCESSING_EVENTS = frozenset({EventType.CREATED, EventType.CONTENT_CHANGED})


@dataclass
class DocumentEvent:
    type: EventType
    document_id: str
    source_id: str
    path: str | None = None
    previous_path: str | None = None
    version_id: str | None = None
    content_hash: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        if self.previous_path and self.path:
            where = f" {self.previous_path} -> {self.path}"
        else:
            where = f" {self.path or self.previous_path or ''}"
        return f"{self.type.value}[{self.document_id[:8]}]{where}"


def addressing_key(
    capabilities: Capabilities, source_object_id: str | None, path: str | None
) -> str | None:
    """How to address one object for `get_content` / `get_metadata`.

    One rule, one place. Identity and addressing are different questions: a
    provider can hand out a durable id that it will not accept back as a
    locator (WebDAV does exactly this), so the choice is driven by a declared
    capability rather than by whichever field happens to be populated.
    """
    if capabilities.addressable_by_id and source_object_id:
        return source_object_id
    return path
