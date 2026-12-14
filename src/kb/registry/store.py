"""Data access for the canonical registry.

Deliberately thin. The interesting logic lives in the identity engine; this
module only knows how to read and write the spine.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from kb.events import Capabilities, DocumentEvent
from kb.registry.models import (
    Base,
    ContentObject,
    DerivedArtifact,
    Document,
    DocumentEventLog,
    DocumentLocation,
    DocumentStatus,
    ConnectorState,
    HashLedger,
    DocumentVersion,
    Setting,
    Source,
    SourceFolder,
)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def create_database(url: str = "sqlite:///kb.db", *, echo: bool = False) -> tuple[Engine, sessionmaker[Session]]:
    """Create the engine and schema.

    SQLite by default so the core is testable with zero infrastructure. The
    schema is written to be Postgres-compatible; production points this at
    Postgres, where pgvector and full-text search will later live alongside it.
    """
    engine = create_engine(url, echo=echo)
    if url.startswith("sqlite"):
        _tune_sqlite(engine)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _tune_sqlite(engine: Engine) -> None:
    """Make one SQLite file safe for several processes at once.

    The whole run — API, workers, scheduler — shares one file, so the queue in
    particular needs concurrent access to behave. Four pragmas, set on every
    fresh connection:

      * WAL: readers never block the single writer, and vice versa. Without it
        a worker mid-write freezes every reader, and the UI stutters on each
        job claim.
      * busy_timeout: a writer that finds the lock held *waits* up to 5s
        instead of raising "database is locked" immediately. This is what turns
        SQLite's one-writer rule from an error into a queue.
      * synchronous=NORMAL: the right durability/throughput point under WAL —
        a crash can lose the last transaction, never corrupt the file.
      * foreign_keys=ON: SQLite disables them per-connection by default.

    The ceiling this does not lift: one writer at a time, one machine. That is
    the accepted bound of the SQLite deployment; scaling workers across hosts is
    a database-URL change away, not a rewrite, because everything above speaks
    SQLAlchemy.
    """

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):  # noqa: ANN001
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


class Registry:
    """Reads and writes the canonical registry within one Session."""

    def __init__(self, session: Session) -> None:
        self.s = session

    # -- sources ----------------------------------------------------------

    def register_source(
        self,
        source_id: str,
        kind: str,
        name: str,
        capabilities: Capabilities,
        config: dict[str, Any] | None = None,
    ) -> Source:
        src = self.s.get(Source, source_id)
        if src is None:
            src = Source(id=source_id, kind=kind, name=name, config=config or {})
            self.s.add(src)
        elif config is not None:
            # Re-registering with config is an update (`kb source add` on an
            # existing id). Without config — the sync orchestrator re-asserting
            # a source it was handed — the stored config is left alone.
            src.config = config
        src.capabilities = capabilities.as_dict()
        self.s.flush()
        return src

    def get_source(self, source_id: str) -> Source | None:
        return self.s.get(Source, source_id)

    def save_cursor(self, source_id: str, cursor: dict[str, Any] | None) -> None:
        src = self.s.get(Source, source_id)
        if src is not None:
            src.cursor = cursor or {}
            src.last_synced_at = _now()

    # -- connector-owned state --------------------------------------------

    def connector_get(self, source_id: str, key: str) -> dict[str, Any] | None:
        row = self.s.get(ConnectorState, (source_id, key))
        return row.value if row is not None else None

    def connector_put(self, source_id: str, key: str, value: dict[str, Any]) -> None:
        row = self.s.get(ConnectorState, (source_id, key))
        if row is None:
            self.s.add(ConnectorState(source_id=source_id, key=key, value=value))
        else:
            row.value = value
            row.updated_at = _now()
        self.s.flush()

    def connector_delete(self, source_id: str, key: str) -> None:
        row = self.s.get(ConnectorState, (source_id, key))
        if row is not None:
            self.s.delete(row)

    # -- document lookup --------------------------------------------------

    def by_object_id(self, source_id: str, object_id: str) -> Document | None:
        return self.s.scalars(
            select(Document).where(
                Document.source_id == source_id,
                Document.source_object_id == object_id,
            )
        ).first()

    def by_current_path(self, source_id: str, path: str) -> Document | None:
        return self.s.scalars(
            select(Document)
            .join(DocumentLocation)
            .where(
                DocumentLocation.source_id == source_id,
                DocumentLocation.path == path,
                DocumentLocation.is_current.is_(True),
            )
        ).first()

    #: SQLite caps bound parameters at 999 by default; stay under it.
    LOOKUP_CHUNK = 900

    def documents_by_object_ids(
        self, source_id: str, object_ids: list[str]
    ) -> list[Document]:
        """Batch form of `by_object_id`. One query per chunk, not per document."""
        found: list[Document] = []
        for i in range(0, len(object_ids), self.LOOKUP_CHUNK):
            window = object_ids[i : i + self.LOOKUP_CHUNK]
            found.extend(
                self.s.scalars(
                    select(Document).where(
                        Document.source_id == source_id,
                        Document.source_object_id.in_(window),
                    )
                )
            )
        return found

    def documents_by_paths(
        self, source_id: str, paths: list[str]
    ) -> list[tuple[str, Document]]:
        """Batch form of `by_current_path`, returning (path, document) pairs.

        The per-document version of this query was 84% of a sync pass at 10k
        files. Resolution is a hot loop over the whole batch, so it has to be
        a bounded number of round trips rather than one per observation.
        """
        found: list[tuple[str, Document]] = []
        for i in range(0, len(paths), self.LOOKUP_CHUNK):
            window = paths[i : i + self.LOOKUP_CHUNK]
            rows = self.s.execute(
                select(DocumentLocation.path, Document)
                .join(Document, Document.document_id == DocumentLocation.document_id)
                .where(
                    DocumentLocation.source_id == source_id,
                    DocumentLocation.is_current.is_(True),
                    DocumentLocation.path.in_(window),
                )
            ).all()
            found.extend((path, doc) for path, doc in rows)
        return found

    def active_documents(self, source_id: str) -> list[Document]:
        return list(
            self.s.scalars(
                select(Document).where(
                    Document.source_id == source_id,
                    Document.status == DocumentStatus.ACTIVE.value,
                )
            )
        )

    def tombstones_with_hash(self, source_id: str, content_hash: str) -> list[Document]:
        """Deleted documents in this source whose current version has these bytes.

        Used to recognise a restore rather than inventing a new identity.
        """
        return list(
            self.s.scalars(
                select(Document)
                .join(DocumentVersion)
                .where(
                    Document.source_id == source_id,
                    Document.status == DocumentStatus.DELETED.value,
                    DocumentVersion.content_hash == content_hash,
                    DocumentVersion.is_current.is_(True),
                )
            )
        )

    def location_history(self, document_id: str) -> list[DocumentLocation]:
        return list(
            self.s.scalars(
                select(DocumentLocation)
                .where(DocumentLocation.document_id == document_id)
                .order_by(DocumentLocation.valid_from, DocumentLocation.id)
            )
        )

    def versions(self, document_id: str) -> list[DocumentVersion]:
        return list(
            self.s.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == document_id)
                .order_by(DocumentVersion.sequence)
            )
        )

    # -- mutation ---------------------------------------------------------

    def content_object_exists(self, content_hash: str) -> bool:
        return self.s.get(ContentObject, content_hash) is not None

    def ensure_content_object(
        self, content_hash: str, size: int | None, mime_type: str | None
    ) -> tuple[ContentObject, bool]:
        """Returns (object, is_new). is_new=False means these exact bytes are
        already known — so any processing done for them can be reused."""
        existing = self.s.get(ContentObject, content_hash)
        if existing is not None:
            return existing, False
        obj = ContentObject(content_hash=content_hash, size=size, mime_type=mime_type)
        self.s.add(obj)
        self.s.flush()
        return obj, True

    def create_document(self, source_id: str, source_object_id: str | None) -> Document:
        doc = Document(source_id=source_id, source_object_id=source_object_id)
        self.s.add(doc)
        self.s.flush()
        return doc

    def set_location(self, doc: Document, path: str, name: str, parent_path: str) -> DocumentLocation:
        """Close the current location row and open a new one. History is kept."""
        now = _now()
        for loc in doc.locations:
            if loc.is_current:
                loc.is_current = False
                loc.valid_to = now
        loc = DocumentLocation(
            document_id=doc.document_id,
            source_id=doc.source_id,
            path=path,
            name=name,
            parent_path=parent_path,
            is_current=True,
            valid_from=now,
        )
        self.s.add(loc)
        doc.locations.append(loc)
        self.s.flush()
        return loc

    def add_version(
        self,
        doc: Document,
        content_hash: str,
        *,
        etag: str | None = None,
        size: int | None = None,
        modified_at: datetime | None = None,
    ) -> DocumentVersion:
        seq = 1
        for v in doc.versions:
            if v.is_current:
                v.is_current = False
            seq = max(seq, v.sequence + 1)
        ver = DocumentVersion(
            document_id=doc.document_id,
            content_hash=content_hash,
            sequence=seq,
            source_etag=etag,
            size=size,
            modified_at=modified_at,
            is_current=True,
        )
        self.s.add(ver)
        doc.versions.append(ver)
        self.s.flush()
        return ver

    def touch(self, doc: Document) -> None:
        doc.last_seen_at = _now()

    def tombstone(self, doc: Document) -> None:
        """Design rule 9. Never DELETE FROM documents.

        Status flips and deleted_at is stamped. Locations, versions, and every
        derived artifact stay exactly where they are, so the system can still
        answer "where did that old lease go?".
        """
        doc.status = DocumentStatus.DELETED.value
        doc.deleted_at = _now()

    def restore(self, doc: Document) -> None:
        doc.status = DocumentStatus.ACTIVE.value
        doc.deleted_at = None
        doc.last_seen_at = _now()

    # -- folders and subtrees ---------------------------------------------
    #
    # Exists because providers report a folder rename as one entry and say
    # nothing about its descendants.

    def folder_by_object_id(self, source_id: str, object_id: str) -> SourceFolder | None:
        return self.s.scalars(
            select(SourceFolder).where(
                SourceFolder.source_id == source_id,
                SourceFolder.source_object_id == object_id,
            )
        ).first()

    def folder_by_path(self, source_id: str, path: str) -> SourceFolder | None:
        return self.s.scalars(
            select(SourceFolder).where(
                SourceFolder.source_id == source_id, SourceFolder.path == path
            )
        ).first()

    def upsert_folder(
        self, source_id: str, object_id: str | None, path: str, name: str
    ) -> SourceFolder:
        existing = (
            self.folder_by_object_id(source_id, object_id)
            if object_id
            else self.folder_by_path(source_id, path)
        )
        if existing is not None:
            existing.path = path
            existing.name = name
            self.s.flush()
            return existing
        folder = SourceFolder(
            source_id=source_id, source_object_id=object_id, path=path, name=name
        )
        self.s.add(folder)
        self.s.flush()
        return folder

    def forget_folder(self, folder: SourceFolder) -> None:
        self.s.delete(folder)

    @staticmethod
    def _prefix(path: str) -> str:
        return path.rstrip("/") + "/"

    def documents_under(self, source_id: str, folder_path: str) -> list[Document]:
        """Active documents whose current location is inside this folder."""
        prefix = self._prefix(folder_path)
        return list(
            self.s.scalars(
                select(Document)
                .join(DocumentLocation)
                .where(
                    Document.source_id == source_id,
                    Document.status == DocumentStatus.ACTIVE.value,
                    DocumentLocation.is_current.is_(True),
                    DocumentLocation.path.startswith(prefix),
                )
            )
        )

    def folders_under(self, source_id: str, folder_path: str) -> list[SourceFolder]:
        prefix = self._prefix(folder_path)
        return list(
            self.s.scalars(
                select(SourceFolder).where(
                    SourceFolder.source_id == source_id,
                    SourceFolder.path.startswith(prefix),
                )
            )
        )

    def rebase_path(self, path: str, old_prefix: str, new_prefix: str) -> str:
        tail = path[len(self._prefix(old_prefix)) :]
        return self._prefix(new_prefix) + tail

    # -- events -----------------------------------------------------------

    def log(self, event: DocumentEvent) -> DocumentEventLog:
        row = DocumentEventLog(
            document_id=event.document_id,
            source_id=event.source_id,
            event_type=event.type.value,
            path=event.path,
            previous_path=event.previous_path,
            version_id=event.version_id,
            content_hash=event.content_hash,
            detail=event.detail,
        )
        self.s.add(row)
        return row

    def events_for(self, document_id: str) -> list[DocumentEventLog]:
        return list(
            self.s.scalars(
                select(DocumentEventLog)
                .where(DocumentEventLog.document_id == document_id)
                .order_by(DocumentEventLog.id)
            )
        )

    # -- artifacts --------------------------------------------------------

    # -- the hash ledger --------------------------------------------------
    #
    # A cache of "what were the bytes at this etag", so an interrupted scan
    # does not have to download them again. See HashLedger.

    def cached_hash(self, source_id: str, address: str, etag: str | None) -> str | None:
        """The remembered hash, but only if the etag still matches."""
        if not etag:
            return None
        row = self.s.get(HashLedger, (source_id, address))
        return row.content_hash if row is not None and row.source_etag == etag else None

    def remember_hash(
        self,
        source_id: str,
        address: str,
        etag: str | None,
        content_hash: str,
        size: int | None = None,
    ) -> None:
        if not etag:
            # Nothing to validate a future lookup against, so remembering this
            # would mean trusting a hash we cannot prove is still current.
            return
        row = self.s.get(HashLedger, (source_id, address))
        if row is None:
            self.s.add(
                HashLedger(
                    source_id=source_id,
                    address=address,
                    source_etag=etag,
                    content_hash=content_hash,
                    size=size,
                )
            )
            return
        row.source_etag = etag
        row.content_hash = content_hash
        row.size = size
        row.computed_at = _now()

    def forget_hashes_outside(self, source_id: str, addresses: set[str]) -> int:
        """Drop ledger rows for files the source no longer reports.

        Only safe after a *complete* enumeration: absence from a partial listing
        means nothing. Keeps the table the size of the corpus.
        """
        rows = list(
            self.s.scalars(select(HashLedger).where(HashLedger.source_id == source_id))
        )
        doomed = [r for r in rows if r.address not in addresses]
        for row in doomed:
            self.s.delete(row)
        return len(doomed)

    def forget_all_hashes(self, source_id: str) -> int:
        rows = list(
            self.s.scalars(select(HashLedger).where(HashLedger.source_id == source_id))
        )
        for row in rows:
            self.s.delete(row)
        return len(rows)

    # -- settings ---------------------------------------------------------

    def get_setting(self, key: str) -> dict[str, Any] | None:
        row = self.s.get(Setting, key)
        return dict(row.value) if row is not None else None

    def put_setting(self, key: str, value: dict[str, Any]) -> None:
        row = self.s.get(Setting, key)
        if row is None:
            self.s.add(Setting(key=key, value=value))
        else:
            row.value = value
            row.updated_at = _now()
        self.s.flush()

    def contents_missing_artifacts(
        self, source_id: str, expected: list[tuple[str, str, str]]
    ) -> list[tuple[str, str]]:
        """Active documents whose current content lacks an expected artifact.

        The reconciliation query. Processing runs after the identity
        transaction commits, so an interruption in between leaves documents
        recorded but unprocessed. Rather than a work queue that can itself be
        lost, every pass asks what is missing — which also repairs artifacts
        lost to a bug, a manual delete, or a processor that was added later.
        """
        if not expected:
            return []

        wanted: list[tuple[str, str]] = []
        for doc in self.active_documents(source_id):
            version = doc.current_version
            if version is not None:
                wanted.append((doc.document_id, version.content_hash))
        if not wanted:
            return []

        hashes = {h for _doc, h in wanted}
        have: set[tuple[str, str, str, str]] = {
            (a.content_hash, a.processor, a.processor_version, a.config_hash)
            for a in self.s.scalars(
                select(DerivedArtifact).where(DerivedArtifact.content_hash.in_(hashes))
            )
        }
        return [
            (doc_id, content_hash)
            for doc_id, content_hash in wanted
            if any((content_hash, *key) not in have for key in expected)
        ]

    def get_artifact(
        self, content_hash: str, processor: str, processor_version: str, config_hash: str = ""
    ) -> DerivedArtifact | None:
        return self.s.scalars(
            select(DerivedArtifact).where(
                DerivedArtifact.content_hash == content_hash,
                DerivedArtifact.processor == processor,
                DerivedArtifact.processor_version == processor_version,
                DerivedArtifact.config_hash == config_hash,
            )
        ).first()

    def put_artifact(
        self,
        content_hash: str,
        artifact_type: str,
        processor: str,
        processor_version: str,
        data: dict[str, Any],
        config_hash: str = "",
    ) -> DerivedArtifact:
        art = DerivedArtifact(
            content_hash=content_hash,
            artifact_type=artifact_type,
            processor=processor,
            processor_version=processor_version,
            config_hash=config_hash,
            data=data,
        )
        self.s.add(art)
        self.s.flush()
        return art

    def artifacts_for_document(self, doc: Document) -> list[DerivedArtifact]:
        """Artifacts reachable from a document's *current* content.

        Note this is an indirection through the content hash, not a foreign key
        to the document. That is the point: the document can move or be renamed
        and this query returns the same rows.
        """
        ver = doc.current_version
        if ver is None:
            return []
        return list(
            self.s.scalars(
                select(DerivedArtifact).where(DerivedArtifact.content_hash == ver.content_hash)
            )
        )
