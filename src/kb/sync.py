"""The orchestrator: connector -> identity engine -> registry -> processors.

This is the only place the three layers meet, and it stays small on purpose.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy.orm import Session, sessionmaker

from kb.connectors.base import SourceConnector
from kb.events import (
    REPROCESSING_EVENTS,
    DocumentEvent,
    SourceObservation,
    addressing_key,
)
from kb.identity import IdentityEngine
from kb.processing import ProcessingResult, ProcessingService
from kb.registry.models import Document
from kb.registry.store import Registry


@dataclass
class SyncReport:
    source_id: str
    events: list[DocumentEvent] = field(default_factory=list)
    processed: dict[str, ProcessingResult] = field(default_factory=dict)
    cursor: dict | None = None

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
        """One sync pass. Safe to call repeatedly; that is the design."""
        with self.session_factory() as s:
            registry = Registry(s)
            source = registry.get_source(source_id)
            if source is None:
                raise ValueError(f"unknown source {source_id!r}; call register() first")

            batch = connector.list_changes(source.cursor or None)

            caps = connector.capabilities

            def hasher(obs: SourceObservation) -> str:
                key = addressing_key(caps, obs.source_object_id, obs.path)
                return hashlib.sha256(connector.get_content(key)).hexdigest()

            engine = IdentityEngine(registry, source_id, caps, hasher=hasher)
            events = engine.apply(batch)
            registry.save_cursor(source_id, batch.cursor)

            report = SyncReport(source_id=source_id, events=events, cursor=batch.cursor)

            if process:
                # Only content changes trigger work. Renames and moves are
                # bookkeeping and must never reach a processor.
                service = ProcessingService(registry)
                for ev in report.of_type(*REPROCESSING_EVENTS):
                    if not ev.content_hash:
                        continue
                    doc = s.get(Document, ev.document_id)
                    if doc is None:
                        continue
                    address = addressing_key(caps, doc.source_object_id, doc.path)
                    if address is None:
                        continue
                    result = service.process(
                        ev.content_hash,
                        load_content=lambda a=address: connector.get_content(a),
                    )
                    report.processed[ev.document_id] = result

            s.commit()
            return report
