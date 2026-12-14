"""The canonical registry schema.

The founding rule, expressed as tables:

    File Identity  ->  Content Version  ->  Content Object  ->  Derived Artifacts
    (documents)        (document_versions)  (content_objects)   (derived_artifacts)

`documents` holds durable identity. `document_locations` holds *where it has
been*, as history. `content_objects` are deduplicated bytes. `derived_artifacts`
attach to a content hash, not to a document — so a rename, a move, or the same
file appearing in a second provider costs nothing.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(tz=UTC)


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator[datetime]):
    """A timestamp that is always timezone-aware UTC in Python.

    `DateTime(timezone=True)` keeps the zone on Postgres but SQLite stores the
    wall time and hands back a *naive* value — so a fresh process comparing a
    stored time with `datetime.now(tz=UTC)` raised TypeError, and API
    timestamps went out without an offset. Values are normalised to UTC going
    in and marked UTC coming out, on every backend.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:  # noqa: ANN001
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)  # kb only ever writes UTC
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:  # noqa: ANN001
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class DocumentStatus(str, Enum):
    ACTIVE = "active"
    DELETED = "deleted"
    """Tombstoned. The row and all its intelligence are retained; only the
    source object is gone. We never DELETE FROM documents."""


class Source(Base):
    """One configured external content source."""

    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    """Opaque-to-the-platform continuation state. Persisting this correctly is
    the difference between incremental sync and a full re-crawl.

    A dict rather than a string because real providers do not have one cursor.
    Graph's delta token is *per drive*, so a SharePoint source carries
    {drive_id: deltaLink} plus a site-discovery watermark — library creation
    appears in no drive's delta at all. Dropbox needs one cursor per namespace
    once a team space is involved. Only the connector interprets this."""
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class ContentObject(Base):
    """Unique bytes, identified by hash. The unit that processing attaches to."""

    __tablename__ = "content_objects"

    content_hash: Mapped[str] = mapped_column(String(128), primary_key=True)
    size: Mapped[int | None] = mapped_column(Integer, default=None)
    mime_type: Mapped[str | None] = mapped_column(String(255), default=None)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class Document(Base):
    """Durable identity. Independent of path, name, and provider."""

    __tablename__ = "documents"

    document_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # A provenance label, deliberately NOT a foreign key: a document outlives
    # the source it came from. Purging a source removes its config and cursor
    # but tombstones — rather than deletes — its documents, so "where did that
    # lease go?" stays answerable after the source is gone. A hard FK would
    # force the history to be destroyed with the config, which is the opposite
    # of the guarantee.
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    source_object_id: Mapped[str | None] = mapped_column(String(512), default=None)
    """The provider's own stable ID, when it has one. NULL for tier 3 sources,
    where identity is resolved heuristically instead."""
    status: Mapped[str] = mapped_column(String(16), default=DocumentStatus.ACTIVE.value)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)

    locations: Mapped[list[DocumentLocation]] = relationship(
        back_populates="document", cascade="all, delete-orphan", lazy="selectin"
    )
    versions: Mapped[list[DocumentVersion]] = relationship(
        back_populates="document", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        # NULLs are distinct in both SQLite and Postgres, so tier 3 sources
        # (many NULL object ids) coexist with this constraint naturally.
        UniqueConstraint("source_id", "source_object_id", name="uq_document_source_object"),
    )

    @property
    def current_location(self) -> DocumentLocation | None:
        return next((loc for loc in self.locations if loc.is_current), None)

    @property
    def current_version(self) -> DocumentVersion | None:
        return next((v for v in self.versions if v.is_current), None)

    @property
    def path(self) -> str | None:
        loc = self.current_location
        return loc.path if loc else None


class DocumentLocation(Base):
    """Where a document has lived. Append-only history, one current row."""

    __tablename__ = "document_locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.document_id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64))
    path: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(String(512))
    parent_path: Mapped[str] = mapped_column(Text)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    valid_from: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    valid_to: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)

    document: Mapped[Document] = relationship(back_populates="locations")

    __table_args__ = (Index("ix_location_source_path", "source_id", "path"),)


class DocumentVersion(Base):
    """A content state of a document. New version only when bytes change."""

    __tablename__ = "document_versions"

    version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.document_id"), index=True)
    content_hash: Mapped[str] = mapped_column(ForeignKey("content_objects.content_hash"))
    sequence: Mapped[int] = mapped_column(Integer, default=1)
    source_etag: Mapped[str | None] = mapped_column(String(512), default=None)
    size: Mapped[int | None] = mapped_column(Integer, default=None)
    modified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    document: Mapped[Document] = relationship(back_populates="versions")


class DerivedArtifact(Base):
    """Any processor output: extracted text, summary, PageIndex tree, embeddings.

    Keyed by content hash + processor identity, NOT by document. That single
    decision is what makes renames free, moves free, and cross-provider
    duplicates free.
    """

    __tablename__ = "derived_artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    content_hash: Mapped[str] = mapped_column(
        ForeignKey("content_objects.content_hash"), index=True
    )
    artifact_type: Mapped[str] = mapped_column(String(64))
    processor: Mapped[str] = mapped_column(String(128))
    processor_version: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default="completed")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    __table_args__ = (
        UniqueConstraint(
            "content_hash",
            "processor",
            "processor_version",
            "config_hash",
            name="uq_artifact_cache_key",
        ),
    )


class DocumentEventLog(Base):
    """Every canonical event, persisted. Design rule 8: everything is an event.

    Downstream systems subscribe to this rather than polling the registry.
    """

    __tablename__ = "document_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    source_id: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64))
    path: Mapped[str | None] = mapped_column(Text, default=None)
    previous_path: Mapped[str | None] = mapped_column(Text, default=None)
    version_id: Mapped[str | None] = mapped_column(String(36), default=None)
    content_hash: Mapped[str | None] = mapped_column(String(128), default=None)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class SourceFolder(Base):
    """Folder identity, tracked only so subtree operations can be resolved.

    Folders are not documents and get no intelligence. We track them for one
    reason: providers report a folder rename as a *single* entry and emit
    nothing for its descendants. Dropbox does exactly this. Without a
    folder id -> path record there is no way to learn that ten thousand
    documents just changed path, and they silently orphan.

    Deliberately not part of `documents`: a folder has no content, no version,
    and no artifacts, and conflating the two would leak into every query.
    """

    __tablename__ = "source_folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    source_object_id: Mapped[str | None] = mapped_column(String(512), default=None)
    path: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(String(512))
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    __table_args__ = (
        UniqueConstraint("source_id", "source_object_id", name="uq_folder_source_object"),
        Index("ix_folder_source_path", "source_id", "path"),
    )



class HashLedger(Base):
    """The content hash of every file a source has shown us, keyed by its etag.

    Why this exists: computing a content hash means downloading the bytes, and
    that is the expensive half of a first scan. Without somewhere durable to
    put the answer, an interrupted scan throws away every download it made —
    the identity pass is one transaction, so a scan killed at 90% commits
    nothing and starts over.

    One row per file per source, replaced when the etag changes, so the table
    stays the size of the corpus rather than growing with history. A lookup is
    only valid when the etag still matches, which is the same assumption the
    identity engine already makes when it skips re-reading a file whose
    version marker is unchanged. If a provider reports no etag we simply do
    not cache — an unverifiable hash is worse than a download.

    It is a cache, not a fact: nothing here is identity, and deleting the whole
    table costs bandwidth and nothing else.
    """

    __tablename__ = "hash_ledger"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    address: Mapped[str] = mapped_column(String(2048), primary_key=True)
    """Whatever the connector is addressed by — an object id, or a path."""
    source_etag: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(80))
    size: Mapped[int | None] = mapped_column(Integer, default=None)
    computed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class ConnectorState(Base):
    """Provider-shaped bookkeeping owned by a connector, not by the platform.

    Connectors are dumb about *identity* but must be smart about their own
    provider's quirks, and some of those quirks need durable state:

      * Dropbox tombstones carry a path and no id, so the connector needs a
        path -> (id, kind) index to say what was actually deleted.
      * Graph's delta feed strips `parentReference.path` entirely and does not
        re-emit descendants on a folder rename, so the connector must maintain
        an id -> (parent_id, name) tree just to materialise a path.

    Giving connectors their own namespaced store keeps that out of the
    canonical registry, where it would masquerade as identity.
    """

    __tablename__ = "connector_state"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class Setting(Base):
    """Operator settings, edited from kb's own UI rather than the environment.

    The environment holds only what must exist before the database can be
    opened (the database URL, the secret-key file, the admin token). Everything
    an operator tunes while kb runs — which extraction server to use, its
    options — lives here, so changing it is a form submit, not a redeploy.

    One row per settings group, keyed by a dotted name ("extraction.docling"),
    holding a JSON object. Never a secret: credentials go to the secret store
    and a setting refers to them by name.
    """

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class App(Base):
    """A consumer of kb — MedVault, the identity app — and its access token.

    Apps never hold storage credentials; they hold one of these. Only a hash of
    the token is stored, and the short prefix lets a presented token be found
    without scanning every row.
    """

    __tablename__ = "apps"

    app_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)

    grants: Mapped[list[AppGrant]] = relationship(
        back_populates="app", cascade="all, delete-orphan", lazy="selectin"
    )


class AppGrant(Base):
    """One subtree of one source that an app may read. Nothing else is visible."""

    __tablename__ = "app_grants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.app_id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64))
    path_prefix: Mapped[str] = mapped_column(Text, default="/")

    app: Mapped[App] = relationship(back_populates="grants")

    __table_args__ = (UniqueConstraint("app_id", "source_id", "path_prefix", name="uq_app_grant"),)


class Profile(Base):
    """An app's extraction profile: what to pull out of which files.

    The definition (schema, prompt, model, inputs) is versioned by hash in
    `ProfileVersion`. Scope is deliberately *not* part of it: moving a folder
    in or out of scope must never make existing results stale.
    """

    __tablename__ = "profiles"

    profile_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.app_id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    scope: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    current_version_id: Mapped[str | None] = mapped_column(String(36), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    __table_args__ = (UniqueConstraint("app_id", "name", name="uq_profile_app_name"),)


class ProfileVersion(Base):
    __tablename__ = "profile_versions"

    version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    profile_id: Mapped[str] = mapped_column(ForeignKey("profiles.profile_id"), index=True)
    definition_hash: Mapped[str] = mapped_column(String(64))
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    __table_args__ = (
        UniqueConstraint("profile_id", "definition_hash", name="uq_profile_version_hash"),
    )


class ExtractionRun(Base):
    """One AI extraction of one content under one profile version.

    Keyed on content, not document: every document with these bytes shares the
    run, which is the whole cost saving. One row per (version, content); a
    retry after failure reuses the row and bumps `attempt`.
    """

    __tablename__ = "extraction_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    profile_id: Mapped[str] = mapped_column(ForeignKey("profiles.profile_id"), index=True)
    profile_version_id: Mapped[str] = mapped_column(ForeignKey("profile_versions.version_id"))
    content_hash: Mapped[str] = mapped_column(String(128), index=True)
    document_id: Mapped[str | None] = mapped_column(String(36), default=None)
    version_id: Mapped[str | None] = mapped_column(String(36), default=None)
    provider: Mapped[str] = mapped_column(String(32))
    model_requested: Mapped[str | None] = mapped_column(String(128), default=None)
    model_used: Mapped[str | None] = mapped_column(String(128), default=None)
    tokens_in: Mapped[int | None] = mapped_column(Integer, default=None)
    tokens_out: Mapped[int | None] = mapped_column(Integer, default=None)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | done | failed
    error: Mapped[str | None] = mapped_column(Text, default=None)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    trigger: Mapped[str] = mapped_column(String(16), default="new_file")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)

    __table_args__ = (
        UniqueConstraint("profile_version_id", "content_hash", name="uq_run_version_content"),
    )


class ResultNotice(Base):
    """That a document's app has been told about a run (result.ready/failed).

    Lets kb announce a cache hit — a new document whose bytes were already
    extracted — exactly once, and announce a retry's outcome again.
    """

    __tablename__ = "result_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36))
    attempt: Mapped[int] = mapped_column(Integer, default=1)

    __table_args__ = (
        UniqueConstraint("document_id", "run_id", "attempt", name="uq_notice"),
    )


class BackfillRequest(Base):
    """An app asking for stale or failed documents to be re-run."""

    __tablename__ = "backfill_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("profiles.profile_id"), index=True)
    path_prefix: Mapped[str | None] = mapped_column(Text, default=None)
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
