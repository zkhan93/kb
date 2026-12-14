"""The orchestrator: connector -> identity engine -> registry -> processors.

This is the only place the three layers meet, and it stays small on purpose.

One pass has three stages, and they have deliberately different transaction
shapes, because "resumable" and "correct" pull in opposite directions:

  1. **Hashing** — the expensive stage, and the only one that moves bytes.
     Committed one file at a time, outside any long transaction, into the hash
     ledger. An interrupted scan therefore keeps every download it made.

  2. **Identity** — one transaction, all of it or none of it. Deletions are
     inferred from *absence*, so a half-applied listing would tombstone
     documents that are merely in the part we never got to. This stage must not
     be resumable; it must be atomic. Once stage 1 has run it is also cheap,
     because nothing here needs the network.

  3. **Processing** — committed per document, and reconciled rather than
     queued: every pass asks which active documents are missing an expected
     artifact and processes those. So an interruption here is repaired by the
     next pass, as is an artifact lost to a bug, a manual delete, or a
     processor added after the fact.

The net effect is that a scan killed at any point loses at most one document's
worth of work, and never has to re-download anything it already read.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy.orm import Session, sessionmaker

from kb.connectors.base import SourceConnector
from kb.events import (
    REPROCESSING_EVENTS,
    DocumentEvent,
    Enumeration,
    SourceObservation,
    addressing_key,
    canonical_hash,
)
from kb.identity import IdentityEngine
from kb.processing import ProcessingResult, ProcessingService, config_hash
from kb.registry.models import Document
from kb.registry.store import Registry


@dataclass
class SyncReport:
    source_id: str
    events: list[DocumentEvent] = field(default_factory=list)
    processed: dict[str, ProcessingResult] = field(default_factory=dict)
    cursor: dict | None = None
    hashed: int = 0
    """Files whose bytes were read and hashed in this pass."""
    hashes_reused: int = 0
    """Files whose hash came from the ledger — work a previous pass did."""
    backfilled: int = 0
    """Documents processed because an expected artifact was missing."""
    interrupted: bool = False
    """Set when the pass did not finish; whatever was committed still stands."""
    processing_failed: dict[str, str] = field(default_factory=dict)
    """document_id -> why processing failed. Nothing was cached for these, so
    the next pass retries them — an extraction server that is down for an hour
    delays text by an hour, it does not lose it."""

    @property
    def resumed(self) -> bool:
        """Whether this pass picked up work an earlier one had already done."""
        return self.hashes_reused > 0 or self.backfilled > 0

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(e.type.value for e in self.events))

    def of_type(self, *types) -> list[DocumentEvent]:
        wanted = set(types)
        return [e for e in self.events if e.type in wanted]

    def __str__(self) -> str:
        parts = ", ".join(f"{k}={v}" for k, v in sorted(self.counts.items()))
        return f"SyncReport({self.source_id}: {parts or 'no changes'})"


class SyncService:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def register(self, connector: SourceConnector, source_id: str, name: str | None = None) -> None:
        with self.session_factory() as s:
            Registry(s).register_source(
                source_id=source_id,
                kind=connector.kind,
                name=name or source_id,
                capabilities=connector.capabilities,
            )
            s.commit()

    def sync(
        self,
        connector: SourceConnector,
        source_id: str,
        *,
        process: bool = True,
    ) -> SyncReport:
        """One sync pass. Safe to call repeatedly; that is the design.

        Safe to *interrupt*, too, which is a different claim and the reason this
        method is three stages rather than one transaction. See the module
        docstring for why each stage commits the way it does.
        """
        caps = connector.capabilities

        with self.session_factory() as s:
            source = Registry(s).get_source(source_id)
            if source is None:
                raise ValueError(f"unknown source {source_id!r}; call register() first")
            cursor = source.cursor or None

        # Listing is metadata only — no bytes — so it stays outside everything.
        batch = connector.list_changes(cursor)
        report = SyncReport(source_id=source_id, cursor=batch.cursor)

        # -- stage 1: hashing, committed per file --------------------------
        known = self._hash_everything_needed(connector, source_id, caps, batch, report)

        # -- stage 2: identity, one transaction ----------------------------
        with self.session_factory() as s:
            registry = Registry(s)

            def hasher(obs: SourceObservation) -> str:
                address = addressing_key(caps, obs.source_object_id, obs.path)
                cached = known.get(address or "")
                if cached is not None:
                    return cached
                # Stage 1 decides what to hash from the listing alone, so it can
                # be wrong in one direction: an observation it skipped may still
                # turn out to need a hash. Downloading here keeps that a cost,
                # not a failure.
                digest = canonical_hash(connector.get_content(address))
                report.hashed += 1
                registry.remember_hash(source_id, address or "", obs.etag, digest, obs.size)
                known[address or ""] = digest
                return digest

            engine = IdentityEngine(registry, source_id, caps, hasher=hasher)
            report.events = engine.apply(batch)
            registry.save_cursor(source_id, batch.cursor)

            if batch.enumeration is Enumeration.COMPLETE:
                # Absence is only meaningful in a complete listing, so this is
                # the one place the ledger can be pruned.
                registry.forget_hashes_outside(
                    source_id,
                    {
                        addressing_key(caps, o.source_object_id, o.path) or ""
                        for o in batch.observations
                        if not o.is_dir
                    },
                )
            s.commit()

        # -- stage 3: processing, committed per document -------------------
        if process:
            self._process_pending(connector, source_id, caps, report)

        return report

    def _hash_everything_needed(
        self,
        connector: SourceConnector,
        source_id: str,
        caps,
        batch,
        report: SyncReport,
    ) -> dict[str, str]:
        """Compute every content hash this pass will need, durably.

        Each hash is committed on its own, so this is the stage an interruption
        is cheap in: whatever was read stays read. A provider that reports its
        own canonical hash needs none of this, and a file whose etag is
        unchanged since we last hashed it needs only a lookup.
        """
        known: dict[str, str] = {}
        for obs in batch.observations:
            # Folders have no content to hash; asking a provider for a
            # collection's bytes is a 404 at best.
            if obs.is_dir or obs.content_hash:
                continue
            address = addressing_key(caps, obs.source_object_id, obs.path)
            if address is None:
                continue

            with self.session_factory() as s:
                registry = Registry(s)
                cached = registry.cached_hash(source_id, address, obs.etag)
                if cached is not None:
                    known[address] = cached
                    report.hashes_reused += 1
                    continue

                # The download happens inside this short transaction rather
                # than a long one on purpose: one file's worth of work is the
                # most an interruption can cost.
                digest = canonical_hash(connector.get_content(address))
                registry.remember_hash(source_id, address, obs.etag, digest, obs.size)
                s.commit()

            known[address] = digest
            report.hashed += 1
        return known

    def _process_pending(
        self,
        connector: SourceConnector,
        source_id: str,
        caps,
        report: SyncReport,
    ) -> None:
        """Process what is missing, not what just happened.

        Two things drive it, and both are needed.

        *What changed in this pass* — only content changes, because renames and
        moves are bookkeeping and must never reach a processor. Usually nothing
        to compute: a duplicate's content is already processed, and reporting
        that as reused is the whole architectural claim, so these are visited
        even when every processor is a cache hit.

        *What is missing* — the repair. Driving off changes alone would leave a
        document unprocessed for ever if the pass were interrupted here, since
        the next pass sees no change. Asking which active documents lack an
        expected artifact also recovers artifacts lost to a bug, a manual
        delete, or a processor added after the fact.
        """
        with self.session_factory() as s:
            registry = Registry(s)
            service = ProcessingService(registry)
            expected = service.expected()
            changed = {
                e.document_id: e.content_hash
                for e in report.of_type(*REPROCESSING_EVENTS)
                if e.content_hash
            }
            gap = dict(registry.contents_missing_artifacts(source_id, expected))

        targets = {**gap, **changed}
        for document_id, content_hash in targets.items():
            with self.session_factory() as s:
                registry = Registry(s)
                doc = s.get(Document, document_id)
                if doc is None:
                    continue
                address = addressing_key(caps, doc.source_object_id, doc.path)
                if address is None:
                    continue
                try:
                    result = ProcessingService(registry).process(
                        content_hash,
                        load_content=_once(lambda a=address: connector.get_content(a)),
                        filename=doc.path,
                    )
                except _FetchFailed as exc:
                    # The *source* failed while being read: that interrupts the
                    # pass, exactly as before, and the next one resumes.
                    raise exc.original from None
                except Exception as exc:  # noqa: BLE001 — one document must not sink the pass
                    # A *processor* failed (e.g. the extraction server is down):
                    # nothing was cached, so the next pass retries this document.
                    s.rollback()
                    report.processing_failed[document_id] = str(exc) or type(exc).__name__
                    continue
                s.commit()

            report.processed[document_id] = result
            if document_id not in changed and result.computed:
                report.backfilled += 1


def _once(load):
    """Fetch the bytes at most once per document, however many processors ask.

    A processor that sniffs the content and then sends it to an extraction
    server would otherwise download the file twice.
    """
    box: list[bytes] = []

    def wrapper() -> bytes:
        if not box:
            try:
                box.append(load())
            except Exception as exc:  # noqa: BLE001 — re-raised unchanged by the caller
                raise _FetchFailed(exc) from exc
        return box[0]

    return wrapper


class _FetchFailed(Exception):
    """Marks a failure to read the source, as opposed to a processor failing.

    The two are handled differently: a source that cannot be read interrupts the
    pass; a processor that fails on one document is recorded and skipped.
    """

    def __init__(self, original: BaseException) -> None:
        super().__init__(str(original))
        self.original = original
