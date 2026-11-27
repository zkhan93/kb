"""Minimal CLI. Enough to drive a real source and inspect the registry."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import os

from kb import connectors, env
from kb.connectors.local_folder import LocalFolderConnector
from kb.credentials import credential_statuses, inline_secret_keys, redact
from kb.registry.models import Document, DocumentStatus, Source
from kb.registry.store import Registry, create_database
from kb.sync import SyncService

DEFAULT_DB = "sqlite:///kb.db"


def _parse_set(pairs: list[str]) -> dict[str, object]:
    """Turn --set key=value into config, coercing the obvious literals."""
    out: dict[str, object] = {}
    for raw in pairs or []:
        if "=" not in raw:
            raise SystemExit(f"--set expects key=value, got {raw!r}")
        key, _, value = raw.partition("=")
        key = key.strip()
        value = value.strip()
        if value.lower() in ("true", "false"):
            out[key] = value.lower() == "true"
        elif value.isdigit():
            out[key] = int(value)
        else:
            out[key] = value
    return out


def cmd_source_add(args) -> int:
    config = _parse_set(args.set)
    accepted = set(connectors.SCHEMA.get(args.kind, {})) | set(connectors.COMMON_SCHEMA)
    unknown = set(config) - accepted
    if unknown:
        print(f"warning: unrecognised keys for {args.kind}: {', '.join(sorted(unknown))}",
              file=sys.stderr)

    inline = inline_secret_keys(config)
    if inline:
        print(
            f"refusing to store a secret inline: {', '.join(inline)}\n"
            "Use a reference instead, so the value stays out of the database and "
            "every backup of it:\n"
            f"  export KB_SECRET=...   then   --set {inline[0]}_ref=env:KB_SECRET",
            file=sys.stderr,
        )
        return 2

    # Build the connector now: a source that cannot be constructed is a
    # configuration error, and finding out at scan time is worse.
    try:
        connector = connectors.build(args.kind, config)
    except Exception as exc:
        print(f"cannot build a {args.kind} connector: {exc}", file=sys.stderr)
        return 2

    _, sf = create_database(args.db)
    with sf() as s:
        Registry(s).register_source(
            source_id=args.source_id,
            kind=args.kind,
            name=args.name or args.source_id,
            capabilities=connector.capabilities,
            config=config,
        )
        s.commit()

    caps = connector.capabilities
    print(f"added {args.source_id} ({args.kind})")
    print(f"  identity : {'provider file ids' if caps.stable_object_id else 'content hashes'}")
    print(f"  sync     : {'delta' if caps.change_feed else 'full scan every pass'}")
    for cred in credential_statuses(config):
        mark = "ok" if cred.present else "NOT SET"
        print(f"  secret   : {cred.ref} [{mark}]")
    print(f"\nnow run:  kb scan {args.source_id}")
    return 0


def cmd_source_list(args) -> int:
    _, sf = create_database(args.db)
    with sf() as s:
        rows = s.query(Source).order_by(Source.id).all()
        if not rows:
            print("no sources configured. Add one with: kb source add <id> --kind <kind>")
            return 0
        for src in rows:
            caps = src.capabilities or {}
            synced = src.last_synced_at.strftime("%Y-%m-%d %H:%M") if src.last_synced_at else "never"
            print(f"{src.id}  [{src.kind}]  last sync {synced}")
            for cred in credential_statuses(src.config or {}):
                print(f"    {cred.ref}  {'ok' if cred.present else 'NOT SET'}")
            shown = {k: v for k, v in redact(src.config or {}).items()}
            for k, v in shown.items():
                print(f"    {k} = {v}")
    return 0


def cmd_source_remove(args) -> int:
    _, sf = create_database(args.db)
    with sf() as s:
        src = s.get(Source, args.source_id)
        if src is None:
            print(f"no source {args.source_id!r}", file=sys.stderr)
            return 1
        # Documents are deliberately left in place: they are the record of what
        # was there, and a source removed by mistake should not destroy history.
        s.delete(src)
        s.commit()
    print(f"removed source {args.source_id}. Its documents remain in the register.")
    return 0


def cmd_scan(args) -> int:
    """Run one sync pass against a configured source."""
    _, sf = create_database(args.db)
    with sf() as s:
        src = s.get(Source, args.source_id)
        if src is None:
            print(
                f"no source {args.source_id!r}. Configure it first:\n"
                f"  kb source add {args.source_id} --kind webdav --set base_url=...",
                file=sys.stderr,
            )
            return 1
        kind, config = src.kind, dict(src.config or {})

    try:
        connector = connectors.build(kind, config)
    except Exception as exc:
        print(f"cannot build the {kind} connector: {exc}", file=sys.stderr)
        return 2

    svc = SyncService(sf)
    try:
        report = svc.sync(connector, args.source_id)
    except Exception as exc:
        print(f"scan failed: {exc}", file=sys.stderr)
        return 3
    finally:
        closer = getattr(connector, "close", None)
        if callable(closer):
            closer()

    print(report)
    for ev in report.events:
        if ev.type.value != "DocumentUnchanged" or args.verbose:
            print(f"  {ev}")
    reused = sum(len(r.reused) for r in report.processed.values())
    computed = sum(len(r.computed) for r in report.processed.values())
    if computed or reused:
        print(f"  processors: {computed} ran, {reused} reused from cache")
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



def cmd_app_add(args) -> int:
    from kb import access

    try:
        grants = [access.Grant.parse(g) for g in args.grant]
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    _, sf = create_database(args.db)
    with sf() as s:
        try:
            app, token = access.issue(s, args.name, grants)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        s.commit()
        print(f"app {app.name} can read:")
        for g in sorted(app.grants, key=lambda g: (g.source_id, g.path_prefix)):
            print(f"  {g.source_id}:{g.path_prefix}")
    print("\ntoken — shown once, kb keeps only a hash:\n")
    print(f"  {token}\n")
    return 0


def cmd_app_list(args) -> int:
    from kb import access

    _, sf = create_database(args.db)
    with sf() as s:
        apps = access.list_apps(s)
        if not apps:
            print("no apps. Add one: kb app add NAME --grant SOURCE:/path")
        for app in apps:
            state = "revoked" if app.revoked_at else "active"
            grants = ", ".join(f"{g.source_id}:{g.path_prefix}" for g in app.grants)
            print(f"{app.name:24} {state:8} kbapp_{app.token_prefix}_…  {grants}")
    return 0


def cmd_app_revoke(args) -> int:
    from kb import access

    _, sf = create_database(args.db)
    with sf() as s:
        if not access.revoke(s, args.name):
            raise SystemExit(f"no active app named {args.name!r}")
        s.commit()
    print(f"revoked {args.name}; its token no longer works")
    return 0


def cmd_serve(args) -> int:
    """Run the inspector: the API, plus the built UI if there is one."""
    try:
        import uvicorn
    except ModuleNotFoundError:
        print('the inspector needs its extra: pip install -e ".[api]"', file=sys.stderr)
        return 1
    from kb.api.app import create_app
    from kb.api.web import resolve_dist
    from kb.secrets import default_store

    _, sf = create_database(args.db)
    token = os.environ.get("KB_API_TOKEN") or None
    if _refuse_open_bind(args.host):
        return 2
    if token is None:
        print("no KB_API_TOKEN set — serving unauthenticated on localhost only")
    print(f"inspector on http://{args.host}:{args.port}")
    if resolve_dist() is None:
        # Not an error: the UI is a separate application, and plenty of uses of
        # this process never want it. Say so once rather than letting / look
        # broken.
        print("no UI bundle found — / will explain how to build it (cd web && npm run build)")

    # The secret store is wired in here because the API's source-configuration
    # form needs somewhere to put a password; without it, saving a WebDAV
    # source fails with a 503 that reads like a bug.
    app = create_app(sf, token=token, secret_store=default_store())
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_demo(args) -> int:
    """Populate a database with a realistic history, for looking at.

    Exercises the semantics the inspector is meant to make visible: a rename,
    a move, an edit, a duplicate, and a tombstone — plus source records for
    providers whose connectors do not exist yet, so the configuration view has
    credentials to report on.
    """
    root = Path(args.location).resolve()
    (root / "Finance").mkdir(parents=True, exist_ok=True)
    (root / "Inbox").mkdir(parents=True, exist_ok=True)
    (root / "Legal").mkdir(parents=True, exist_ok=True)

    def write(rel: str, text: str) -> Path:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    _, sf = create_database(args.db)
    connector = LocalFolderConnector(root)
    svc = SyncService(sf)
    svc.register(connector, "local-docs", "Local documents")

    memo = "Investor update Q3\nRevenue up 18 percent against plan.\n"
    write("Finance/insurance-renewal.txt",
          "Home Insurance Renewal 2026\nRenewal deadline 2026-09-01. Annual premium 2430.\n")
    lease = write("Inbox/lease.txt", "Lease agreement 2024, twelve month term.\n")
    write("Finance/investor-update.txt", memo)
    svc.sync(connector, "local-docs")

    # rename, move, edit, duplicate, delete — one pass each so the event log
    # tells a story rather than a single burst.
    (root / "Finance/insurance-renewal.txt").rename(root / "Finance/insurance-2026.txt")
    svc.sync(connector, "local-docs")
    lease.rename(root / "Legal/lease.txt")
    svc.sync(connector, "local-docs")
    (root / "Legal/lease.txt").write_text(
        "Lease agreement 2024, twelve month term.\nAmended: extended to eighteen months.\n")
    svc.sync(connector, "local-docs")
    write("Archive/investor-update-copy.txt", memo)      # identical bytes
    svc.sync(connector, "local-docs")
    write("Inbox/scratch.txt", "temporary note\n")
    svc.sync(connector, "local-docs")
    (root / "Inbox/scratch.txt").unlink()
    svc.sync(connector, "local-docs")

    print(f"demo database ready at {args.db}")
    print(f"source tree at {root}")
    print("every document above is a real file that was really scanned")
    print("now run:  kb serve")
    return 0


def _refuse_open_bind(host: str) -> bool:
    """True (after saying why) when binding `host` would serve without a token.

    The inspector serves summaries and extracted text of the whole corpus.
    Unauthenticated on a routable interface it is an exfiltration endpoint, so
    refuse rather than warn.
    """
    if os.environ.get("KB_API_TOKEN") or host in ("127.0.0.1", "localhost"):
        return False
    print(
        f"refusing to bind {host} without KB_API_TOKEN set.\n"
        "The inspector exposes document summaries and extracted text.",
        file=sys.stderr,
    )
    return True


def cmd_up(args) -> int:
    """Run the whole system in one container: surfaces + workers + scheduler."""
    try:
        import uvicorn  # noqa: F401 — the surfaces process needs it
    except ModuleNotFoundError:
        print('kb up needs the api extra: pip install -e ".[api]"', file=sys.stderr)
        return 1
    if _refuse_open_bind(args.host):
        return 2
    from kb import supervisor
    from kb.jobs import ensure_schema

    # Create the schema once, here, so no child races another to make the file.
    engine, _ = create_database(args.db)
    ensure_schema(engine)

    # Children read the database URL from the environment; make them agree with
    # whatever `up` was told to use.
    os.environ["KB_DATABASE_URL"] = args.db
    return supervisor.run(host=args.host, port=args.port, workers=args.workers)


def cmd_jobs(args) -> int:
    """Show the background queue: what is pending, running, done, failed."""
    from kb.jobs import ensure_schema
    from kb.jobs.queue import JobQueue

    engine, sf = create_database(args.db)
    ensure_schema(engine)
    q = JobQueue(sf)
    counts = q.counts()
    if not counts:
        print("no jobs yet")
        return 0
    print("  ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    for job in q.recent(args.limit):
        when = job.updated_at.strftime("%H:%M:%S") if job.updated_at else ""
        tail = f"  {job.last_error.splitlines()[-1]}" if job.last_error else ""
        target = job.payload.get("source_id", "")
        print(f"  {when}  {job.status:8} {job.kind}({target}) x{job.attempts}{tail}")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Before anything reads os.environ — which includes every `env:` credential
    # reference a source might hold.
    for line in env.report(*env.load()):
        print(line, file=sys.stderr)

    ap = argparse.ArgumentParser(prog="kb", description="federated document intelligence")
    # KB_DATABASE_URL, and therefore .env, is the same answer here as it is for
    # the API. Without this the CLI would quietly read a different database
    # than the inspector serving in the next terminal.
    ap.add_argument("--db", default=os.environ.get("KB_DATABASE_URL") or DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)

    src = sub.add_parser("source", help="configure sources").add_subparsers(
        dest="source_cmd", required=True
    )

    p = src.add_parser("add", help="configure a source (or update it)")
    p.add_argument("source_id")
    p.add_argument("--kind", required=True, choices=connectors.kinds())
    p.add_argument("--name", default=None)
    p.add_argument(
        "--set", action="append", metavar="KEY=VALUE", default=[],
        help="config value; repeat as needed. Secrets must use a reference, "
             "e.g. --set password_ref=env:KB_NEXTCLOUD_APP_PASSWORD",
    )
    p.set_defaults(fn=cmd_source_add)

    p = src.add_parser("list", help="show configured sources")
    p.set_defaults(fn=cmd_source_list)

    p = src.add_parser("remove", help="forget a source, keeping its documents")
    p.add_argument("source_id")
    p.set_defaults(fn=cmd_source_remove)

    p = src.add_parser("keys", help="show the config keys a kind accepts")
    p.add_argument("kind", choices=connectors.kinds())
    p.set_defaults(fn=lambda a: (
        [print(f"{k:14} {v}") for k, v in connectors.SCHEMA[a.kind].items()], 0
    )[1])

    apps = sub.add_parser("app", help="apps that read from kb, and their tokens").add_subparsers(
        dest="app_cmd", required=True
    )
    p = apps.add_parser("add", help="create an app token scoped to source paths")
    p.add_argument("name")
    p.add_argument(
        "--grant", action="append", required=True, metavar="SOURCE:/path",
        help="a subtree the app may read; repeat for more",
    )
    p.set_defaults(fn=cmd_app_add)
    p = apps.add_parser("list", help="show apps and their grants")
    p.set_defaults(fn=cmd_app_list)
    p = apps.add_parser("revoke", help="invalidate an app's token")
    p.add_argument("name")
    p.set_defaults(fn=cmd_app_revoke)

    p = sub.add_parser("scan", help="run one sync pass against a configured source")
    p.add_argument("source_id")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_scan)

    p = sub.add_parser("ls", help="list documents")
    p.add_argument("-a", "--all", action="store_true", help="include tombstones")
    p.set_defaults(fn=cmd_ls)

    p = sub.add_parser("show", help="show one document in full")
    p.add_argument("document_id")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("up", help="run everything in one process group (surfaces + workers + scheduler)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--workers", type=int, default=2, help="number of file-crunching worker processes")
    p.set_defaults(fn=cmd_up)

    p = sub.add_parser("jobs", help="show the background job queue")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(fn=cmd_jobs)

    p = sub.add_parser("serve", help="run the read-only inspector")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8420)
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("demo", help="populate a database with a realistic history")
    p.add_argument("location", help="directory to create the demo tree in")
    p.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
