"""The identity engine — the membrane between Layer 1 and Layer 2.

This is the piece the market skipped. It answers one question, and the whole
product rests on the answer:

    Is this event a *rename* of DOC-123, or a delete plus a new file?

It lives on the knowledgebase side of the boundary, not in the connectors,
because it needs the registry's history to decide. Connectors stay dumb and
stateless; this absorbs every provider asymmetry.

Resolution strategy by capability:

  stable_object_id = True   ->  lookup. Exact. A move is a fact, not a guess.
  stable_object_id = False  ->  heuristic. Pair vanished paths against new
                                paths by content hash within one batch.

Known and accepted limitation of the heuristic path: a file that is edited
*and* moved in the same scan window cannot be paired (neither path nor hash
matches), so it degrades to delete + create. This is precisely why tier 1
providers are preferred, and precisely why the local-folder connector exists —
so this degradation is a tested, understood behaviour rather than a surprise.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

from kb.events import (
    Capabilities,
    ChangeBatch,
    Enumeration,
    DocumentEvent,
    EventType,
    SourceDeletion,
    SourceObservation,
    is_canonical_hash,
)
from kb.registry.models import Document, DocumentStatus
from kb.registry.store import Registry

class SuspiciousDeletionError(RuntimeError):
    """A batch would delete an implausible share of the corpus, so we refused.

    Raising aborts the whole pass, which means the cursor is not advanced and
    the batch is retried. That is the correct failure mode: a transient empty
    or truncated listing must cost us a sync cycle, never the corpus.

    This is not hypothetical. Onyx #1161 records 976 documents deleted when a
    network connection dropped mid-crawl, and FSCrawler swallows a listing
    failure and feeds the partial result straight into a deletion decision.
    Every scan-based sync engine either has this guard or has had this outage.
    """


@dataclass(frozen=True)
class DeletionGuard:
    """Bounds on how much one batch may delete.

    Checked *after* move pairing, so a folder move that legitimately empties
    one subtree does not trip it — only genuine unexplained absence counts.
    """

    allow_empty_snapshot: bool = False
    """A full snapshot with zero observations is almost always a failed
    listing, not an emptied source. Requires an explicit opt-in."""
    min_corpus_for_empty_snapshot: int = 5
    """Below this, an empty snapshot is unremarkable — deleting the only file
    in a source genuinely does leave it empty."""
    max_deletion_fraction: float = 0.25
    """Refuse a batch deleting more than this share of the live corpus."""
    min_corpus_for_fraction: int = 20
    """Below this many documents the fraction is meaningless, so skip it —
    deleting 2 of 3 files in a small source is ordinary."""

    def check(
        self, deleting: int, corpus: int, *, saw_observations: bool, is_full_snapshot: bool
    ) -> None:
        if deleting == 0:
            return
        # The empty-listing check applies ONLY to full snapshots. A delta batch
        # carrying nothing but deletions is entirely normal — that is what a
        # change feed looks like when the only news is that a file is gone.
        if (
            is_full_snapshot
            and not saw_observations
            and not self.allow_empty_snapshot
            and corpus >= self.min_corpus_for_empty_snapshot
        ):
            raise SuspiciousDeletionError(
                f"refusing to delete {deleting} document(s): the source reported a "
                "full snapshot with no observations at all, which is far more "
                "likely to be a failed listing than an emptied source. Pass "
                "DeletionGuard(allow_empty_snapshot=True) if the source really is empty."
            )
        if corpus >= self.min_corpus_for_fraction:
            fraction = deleting / corpus
            if fraction > self.max_deletion_fraction:
                raise SuspiciousDeletionError(
                    f"refusing to delete {deleting} of {corpus} documents "
                    f"({fraction:.0%} of the source, limit "
                    f"{self.max_deletion_fraction:.0%}). Re-run to confirm, or raise "
                    "max_deletion_fraction if this really is a bulk deletion."
                )


Hasher = Callable[[SourceObservation], str]
"""Supplied by the sync service: fetch the object's bytes and return a hash.

Called only when the engine has already decided, from cheap metadata, that the
content may have changed. Keeping this a callback means the expensive decision
is explicit and testable rather than buried in a data access layer.
"""


class IdentityEngine:
    def __init__(
        self,
        registry: Registry,
        source_id: str,
        capabilities: Capabilities,
        hasher: Hasher | None = None,
        deletion_guard: DeletionGuard | None = None,
    ) -> None:
        self.r = registry
        self.source_id = source_id
        self.caps = capabilities
        self.hasher = hasher
        self._by_path: dict[str, Document] = {}
        self._by_oid: dict[str, Document] = {}
        self.guard = deletion_guard or DeletionGuard()

    # -- public -----------------------------------------------------------

    def apply(self, batch: ChangeBatch) -> list[DocumentEvent]:
        """Resolve one batch of raw observations into canonical events.

        Batch-oriented rather than event-at-a-time, because move detection on
        tier 3 providers requires seeing a vanished path and a new path
        together.
        """
        events: list[DocumentEvent] = []
        files = [o for o in batch.observations if not o.is_dir]
        folders = [o for o in batch.observations if o.is_dir]

        # Phase 0 — folder identity, and the subtree moves it implies.
        # Providers report a folder rename as a single entry and emit nothing
        # for its descendants, so we expand it here or those documents orphan.
        events.extend(self._apply_folders(folders))

        # Resolution is a hot loop over every observation, so the lookups it
        # needs are batched into a bounded number of queries first. Built after
        # phase 0 so any subtree rebasing above is already reflected.
        self._index_batch(files)

        # Phase 1 — resolve what we can against existing identity.
        matched: dict[str, tuple[Document, SourceObservation]] = {}
        unresolved: list[SourceObservation] = []
        for obs in files:
            doc = self._resolve(obs)
            if doc is None:
                unresolved.append(obs)
            else:
                matched[doc.document_id] = (doc, obs)

        # Phase 2 — which known documents are no longer present?
        absent = self._absent_documents(batch, matched)

        # Phase 3 — pair vanished against new by content hash.
        #
        # Runs for EVERY provider, not just those without stable ids. Stable
        # ids are container-scoped on every provider we target — SharePoint per
        # drive, Dropbox per namespace, OpenCloud per space — so a move across
        # that boundary arrives as an unrelated delete plus create with no
        # correlation key. Hash pairing is the only thing that recovers it.
        # It also catches out-of-band moves made behind the provider's back.
        paired, absent, unresolved = self._pair_moves(absent, unresolved)
        for doc, obs in paired:
            events.extend(self._apply_location(doc, obs, forced=True))
            self.r.touch(doc)

        # Phase 4 — reconcile the documents we recognised.
        for doc, obs in matched.values():
            events.extend(self._reconcile(doc, obs))

        # Phase 5 — genuinely new (or restored) objects.
        for obs in unresolved:
            events.extend(self._create_or_restore(obs))

        # Phase 6 — everything still unaccounted for is gone. Checked here,
        # after pairing, so only genuine unexplained absence counts.
        if absent:
            self.guard.check(
                deleting=len(absent),
                corpus=len(self.r.active_documents(self.source_id)),
                saw_observations=bool(files),
                is_full_snapshot=batch.is_full_snapshot,
            )
        for doc in absent:
            events.append(self._delete(doc))

        for ev in events:
            # UNCHANGED is a fact about this sync pass, not about the document.
            # Persisting one per untouched document per pass grows the log by
            # (documents x passes) and buries the events that carry meaning.
            # It is still returned, so the report can say "nothing to do".
            if ev.type is not EventType.UNCHANGED:
                self.r.log(ev)
        return events

    # -- phase 1 ----------------------------------------------------------

    def _index_batch(self, files: list[SourceObservation]) -> None:
        """Pre-load everything phase 1 will ask for.

        Measured at 10k files: the per-observation form of these two lookups was
        84% of a whole sync pass. Batching them is worth roughly an order of
        magnitude, and it is the reason this is not a language problem.
        """
        self._by_path = {}
        self._by_oid = {}

        if self.caps.stable_object_id:
            ids = [o.source_object_id for o in files if o.source_object_id]
            if ids:
                for doc in self.r.documents_by_object_ids(self.source_id, ids):
                    if doc.source_object_id:
                        self._by_oid[doc.source_object_id] = doc

        paths = [o.path for o in files]
        if paths:
            for path, doc in self.r.documents_by_paths(self.source_id, paths):
                self._by_path[path] = doc

    def _resolve(self, obs: SourceObservation) -> Document | None:
        if self.caps.stable_object_id and obs.source_object_id:
            return self._by_oid.get(obs.source_object_id)
        return self._by_path.get(obs.path)

    # -- phase 2 ----------------------------------------------------------

    def _absent_documents(
        self, batch: ChangeBatch, matched: dict[str, tuple[Document, SourceObservation]]
    ) -> list[Document]:
        if batch.enumeration is not Enumeration.DELTA:
            # Absence is evidence of deletion, but ONLY where the batch actually
            # looked. A connector that skipped provably-unchanged subtrees
            # reports PARTIAL with the scopes it did walk; documents outside
            # those scopes are unobserved, not gone. Conflating the two is how
            # an optimisation turns into data loss.
            candidates = [
                d
                for d in self.r.active_documents(self.source_id)
                if d.document_id not in matched
            ]
            return [d for d in candidates if d.path is None or batch.covers(d.path)]

        absent: dict[str, Document] = {}
        for deletion in batch.deletions:
            for doc in self._resolve_deletion(deletion):
                if doc.status == DocumentStatus.ACTIVE.value:
                    absent[doc.document_id] = doc
        return list(absent.values())

    def _resolve_deletion(self, deletion: SourceDeletion) -> list[Document]:
        """Resolve one tombstone to the documents it actually kills.

        Tombstones are the least informative event any provider emits.
        Dropbox's DeletedMetadata carries a path but *no object id* and *no
        file-vs-folder discriminator* — so we try three readings in order:
        by id, by document path, then as a folder whose whole subtree is gone.
        """
        if deletion.source_object_id:
            doc = self.r.by_object_id(self.source_id, deletion.source_object_id)
            if doc is not None:
                return [doc]
        if not deletion.path:
            return []

        doc = self.r.by_current_path(self.source_id, deletion.path)
        if doc is not None:
            return [doc]

        folder = self.r.folder_by_path(self.source_id, deletion.path)
        if folder is None:
            return []

        # A folder tombstone means every descendant is gone, and the provider
        # will not tell us about any of them individually.
        casualties = self.r.documents_under(self.source_id, folder.path)
        for nested in self.r.folders_under(self.source_id, folder.path):
            self.r.forget_folder(nested)
        self.r.forget_folder(folder)
        return casualties

    # -- phase 3 ----------------------------------------------------------

    def _pair_moves(
        self, absent: list[Document], unresolved: list[SourceObservation]
    ) -> tuple[list[tuple[Document, SourceObservation]], list[Document], list[SourceObservation]]:
        by_hash: dict[str, list[Document]] = defaultdict(list)
        candidate_sizes: set[int] = set()
        for doc in absent:
            ver = doc.current_version
            if ver is not None:
                by_hash[ver.content_hash].append(doc)
                if ver.size is not None:
                    candidate_sizes.add(ver.size)

        paired: list[tuple[Document, SourceObservation]] = []
        still_unresolved: list[SourceObservation] = []
        claimed: set[str] = set()

        for obs in sorted(unresolved, key=lambda o: o.path):
            # Size pre-filter: no vanished document has this many bytes, so no
            # hash can match. Skips fetching and hashing every new file, which
            # on a first-sync-after-restore would mean the whole corpus.
            if (
                obs.content_hash is None
                and obs.size is not None
                and candidate_sizes
                and obs.size not in candidate_sizes
            ):
                still_unresolved.append(obs)
                continue
            h = obs.content_hash or (self.hasher(obs) if self.hasher else None)
            candidates = by_hash.get(h or "", [])
            match = next((d for d in candidates if d.document_id not in claimed), None)
            if match is None:
                still_unresolved.append(obs)
            else:
                claimed.add(match.document_id)
                paired.append((match, obs))

        remaining_absent = [d for d in absent if d.document_id not in claimed]
        return paired, remaining_absent, still_unresolved

    # -- phase 0 ----------------------------------------------------------

    def _apply_folders(self, folders: list[SourceObservation]) -> list[DocumentEvent]:
        """Track folder identity and expand any subtree move it reveals.

        Only meaningful for providers that issue stable folder ids. A scan-based
        provider re-lists every descendant at its new path anyway, so the
        heuristic pairing in phase 3 already covers it.
        """
        events: list[DocumentEvent] = []
        for obs in folders:
            if self.caps.stable_object_id and obs.source_object_id:
                known = self.r.folder_by_object_id(self.source_id, obs.source_object_id)
                if known is not None and known.path != obs.path:
                    events.extend(self._move_subtree(known.path, obs.path))
            self.r.upsert_folder(
                self.source_id, obs.source_object_id, obs.path, obs.name
            )
        return events

    def _move_subtree(self, old_path: str, new_path: str) -> list[DocumentEvent]:
        """Rebase every document and nested folder under a moved folder.

        Each descendant genuinely moved, so each gets its own MOVED event and
        its own location-history row. A folder with ten thousand documents
        under it produces ten thousand events — that is the truth, and the
        alternative is ten thousand documents pointing at paths that no longer
        exist.
        """
        events: list[DocumentEvent] = []
        for doc in self.r.documents_under(self.source_id, old_path):
            loc = doc.current_location
            if loc is None:
                continue
            previous = loc.path
            rebased = self.r.rebase_path(previous, old_path, new_path)
            idx = rebased.rfind("/")
            self.r.set_location(
                doc, rebased, rebased[idx + 1 :], rebased[:idx] if idx > 0 else "/"
            )
            self.r.touch(doc)
            events.append(
                DocumentEvent(
                    type=EventType.MOVED,
                    document_id=doc.document_id,
                    source_id=self.source_id,
                    path=rebased,
                    previous_path=previous,
                    detail={
                        "cause": "ancestor folder moved",
                        "derived_artifacts": "retained",
                        "identity": "authoritative",
                    },
                )
            )

        # Nested folder records must follow, or a later rename of a subfolder
        # resolves against a stale ancestor path.
        for nested in self.r.folders_under(self.source_id, old_path):
            nested.path = self.r.rebase_path(nested.path, old_path, new_path)

        return events

    # -- phase 4 ----------------------------------------------------------

    def _reconcile(self, doc: Document, obs: SourceObservation) -> list[DocumentEvent]:
        events: list[DocumentEvent] = []

        if doc.status == DocumentStatus.DELETED.value:
            self.r.restore(doc)
            events.append(
                DocumentEvent(
                    type=EventType.RESTORED,
                    document_id=doc.document_id,
                    source_id=self.source_id,
                    path=obs.path,
                    detail={"reason": "source object reappeared"},
                )
            )

        events.extend(self._apply_location(doc, obs))
        events.extend(self._apply_content(doc, obs))
        self.r.touch(doc)

        if not events:
            events.append(
                DocumentEvent(
                    type=EventType.UNCHANGED,
                    document_id=doc.document_id,
                    source_id=self.source_id,
                    path=obs.path,
                )
            )
        return events

    def _apply_location(
        self, doc: Document, obs: SourceObservation, *, forced: bool = False
    ) -> list[DocumentEvent]:
        """A rename or move touches locations only. No reprocessing. Ever."""
        current = doc.current_location
        if current is not None and current.path == obs.path and not forced:
            return []

        previous_path = current.path if current else None
        self.r.set_location(doc, obs.path, obs.name, obs.parent_path)

        if previous_path is None:
            return []

        renamed_only = (
            current is not None
            and current.parent_path == obs.parent_path
            and current.name != obs.name
        )
        return [
            DocumentEvent(
                type=EventType.RENAMED if renamed_only else EventType.MOVED,
                document_id=doc.document_id,
                source_id=self.source_id,
                path=obs.path,
                previous_path=previous_path,
                detail={
                    "derived_artifacts": "retained",
                    # Whether identity was looked up or guessed. ManifoldCF's
                    # lesson: never let identity be unconstrained and unrecorded.
                    "identity": "authoritative" if not forced else "inferred",
                },
            )
        ]

    def _apply_content(self, doc: Document, obs: SourceObservation) -> list[DocumentEvent]:
        """The only path that may trigger reprocessing."""
        current = doc.current_version
        if current is None:
            content_hash = self._hash_of(obs)
            self.r.ensure_content_object(content_hash, obs.size, obs.mime_type)
            ver = self.r.add_version(
                doc, content_hash, etag=obs.etag, size=obs.size, modified_at=obs.modified_at
            )
            return [
                DocumentEvent(
                    type=EventType.CONTENT_CHANGED,
                    document_id=doc.document_id,
                    source_id=self.source_id,
                    path=obs.path,
                    version_id=ver.version_id,
                    content_hash=content_hash,
                )
            ]

        # Cheap check first: an unchanged provider version marker means the
        # bytes are unchanged, so we never fetch and never re-hash.
        if obs.etag is not None and current.source_etag == obs.etag:
            return []

        content_hash = self._hash_of(obs)
        if content_hash == current.content_hash:
            # Metadata moved but bytes did not. Refresh the marker so the next
            # sync takes the cheap path again.
            current.source_etag = obs.etag
            return []

        self.r.ensure_content_object(content_hash, obs.size, obs.mime_type)
        ver = self.r.add_version(
            doc, content_hash, etag=obs.etag, size=obs.size, modified_at=obs.modified_at
        )
        return [
            DocumentEvent(
                type=EventType.CONTENT_CHANGED,
                document_id=doc.document_id,
                source_id=self.source_id,
                path=obs.path,
                version_id=ver.version_id,
                content_hash=content_hash,
                detail={"sequence": ver.sequence, "previous_hash": current.content_hash},
            )
        ]

    # -- phase 5 ----------------------------------------------------------

    def _create_or_restore(self, obs: SourceObservation) -> list[DocumentEvent]:
        content_hash = self._hash_of(obs)

        # A tombstone with these exact bytes is a restore, not a new document.
        # This is what keeps history intact across a delete/re-upload cycle.
        for tomb in self.r.tombstones_with_hash(self.source_id, content_hash):
            self.r.restore(tomb)
            if obs.source_object_id and self.caps.stable_object_id:
                tomb.source_object_id = obs.source_object_id
            events = [
                DocumentEvent(
                    type=EventType.RESTORED,
                    document_id=tomb.document_id,
                    source_id=self.source_id,
                    path=obs.path,
                    content_hash=content_hash,
                    detail={"history": "retained"},
                )
            ]
            events.extend(self._apply_location(tomb, obs, forced=True))
            return events

        _, is_new_content = self.r.ensure_content_object(content_hash, obs.size, obs.mime_type)
        doc = self.r.create_document(self.source_id, obs.source_object_id)
        self.r.set_location(doc, obs.path, obs.name, obs.parent_path)
        ver = self.r.add_version(
            doc, content_hash, etag=obs.etag, size=obs.size, modified_at=obs.modified_at
        )

        events = [
            DocumentEvent(
                type=EventType.CREATED,
                document_id=doc.document_id,
                source_id=self.source_id,
                path=obs.path,
                version_id=ver.version_id,
                content_hash=content_hash,
            )
        ]
        if not is_new_content:
            # These bytes are already known, possibly from another provider
            # entirely. Every processor output for them is immediately reusable.
            events.append(
                DocumentEvent(
                    type=EventType.DUPLICATE_LINKED,
                    document_id=doc.document_id,
                    source_id=self.source_id,
                    path=obs.path,
                    content_hash=content_hash,
                    detail={"processing": "reusable"},
                )
            )
        return events

    # -- phase 6 ----------------------------------------------------------

    def _delete(self, doc: Document) -> DocumentEvent:
        previous = doc.path
        self.r.tombstone(doc)
        return DocumentEvent(
            type=EventType.DELETED,
            document_id=doc.document_id,
            source_id=self.source_id,
            previous_path=previous,
            detail={"tombstone": True, "intelligence": "retained"},
        )

    # -- helpers ----------------------------------------------------------

    def _hash_of(self, obs: SourceObservation) -> str:
        if obs.content_hash:
            if not is_canonical_hash(obs.content_hash):
                # Refuse rather than fork the content-object namespace. A
                # provider-native hash here would mean the same bytes from two
                # sources get two content objects and two sets of artifacts,
                # which is the one failure this platform exists to prevent.
                raise ValueError(
                    f"connector reported a non-canonical content hash for "
                    f"{obs.path!r}: {obs.content_hash[:24]!r}. Identity must use a "
                    "canonical algorithm (see kb.events.canonical_hash); a "
                    "provider-native hash may inform change detection but must "
                    "never key a content object."
                )
            return obs.content_hash
        if self.hasher is None:
            raise ValueError(
                f"no content hash for {obs.path!r}: connector does not report one "
                "and no hasher was supplied to the identity engine"
            )
        return self.hasher(obs)
