"""Minimal CLI. Enough to drive a real source and inspect the registry."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from kb.connectors.local_folder import LocalFolderConnector
from kb.registry.models import Document, DocumentStatus
from kb.registry.store import Registry, create_database
from kb.sync import SyncService

DEFAULT_DB = "sqlite:///kb.db"


def _connector(kind: str, location: str):
    if kind == "local":
        return LocalFolderConnector(location)
    raise SystemExit(f"unknown connector kind {kind!r} (available: local)")


def cmd_sync(args) -> int:
    _, sf = create_database(args.db)
    connector = _connector(args.kind, args.location)
    svc = SyncService(sf)
    svc.register(connector, args.source_id, args.source_id)
    report = svc.sync(connector, args.source_id)
    print(report)
    for ev in report.events:
        if ev.type.value != "DocumentUnchanged" or args.verbose:
            print(f"  {ev}")
    return 0


def cmd_ls(args) -> int:
    _, sf = create_database(args.db)
    with sf() as s:
        r = Registry(s)
        docs = s.query(Document).all()
        for d in docs:
            if d.status == DocumentStatus.DELETED.value and not args.all:
                continue
            ver = d.current_version
            flag = "x" if d.status == DocumentStatus.DELETED.value else " "
            seq = ver.sequence if ver else 0
            arts = len(r.artifacts_for_document(d))
            print(f"[{flag}] {d.document_id[:8]}  v{seq}  {arts} artifacts  {d.path}")
    return 0


def cmd_show(args) -> int:
    _, sf = create_database(args.db)
    with sf() as s:
        r = Registry(s)
        doc = next(
            (d for d in s.query(Document).all() if d.document_id.startswith(args.document_id)),
            None,
        )
        if doc is None:
            print(f"no document matching {args.document_id!r}", file=sys.stderr)
            return 1
        print(f"document_id : {doc.document_id}")
        print(f"source      : {doc.source_id}  (object id: {doc.source_object_id})")
        print(f"status      : {doc.status}")
        print(f"path        : {doc.path}")
        print("\nlocation history")
        for loc in r.location_history(doc.document_id):
            mark = "*" if loc.is_current else " "
            print(f"  {mark} {loc.path}  (from {loc.valid_from:%Y-%m-%d %H:%M})")
        print("\nversions")
        for v in r.versions(doc.document_id):
            mark = "*" if v.is_current else " "
            print(f"  {mark} v{v.sequence}  {v.content_hash[:16]}  {v.size} bytes")
        print("\nderived artifacts")
        for a in r.artifacts_for_document(doc):
            print(f"    {a.artifact_type:16} {a.processor}@{a.processor_version}  {a.data}")
        print("\nevent log")
        for e in r.events_for(doc.document_id):
            print(f"    {e.occurred_at:%H:%M:%S}  {e.event_type}  {e.previous_path or ''} {e.path or ''}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kb", description="federated document intelligence")
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sync", help="run one sync pass against a source")
    p.add_argument("location", help="path (local connector)")
    p.add_argument("--kind", default="local")
    p.add_argument("--source-id", default="local")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_sync)

    p = sub.add_parser("ls", help="list documents")
    p.add_argument("-a", "--all", action="store_true", help="include tombstones")
    p.set_defaults(fn=cmd_ls)

    p = sub.add_parser("show", help="show one document in full")
    p.add_argument("document_id")
    p.set_defaults(fn=cmd_show)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
