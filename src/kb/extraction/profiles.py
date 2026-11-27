"""Extraction profiles: register them, judge each document's status, run what is owed.

The rules (docs/core-design.md §4–§5.6):

  * A profile's *definition* — schema, prompt, model, inputs — is versioned by
    hash. Its *scope* is not, so moving folders never makes results stale.
  * Runs are keyed by (profile version, content hash). Every document with the
    same bytes shares one run: AI is paid once per content.
  * pending  — in scope, and no run of these bytes under any version → run it.
    stale    — only runs under older versions → don't run; wait for backfill.
    current  — a successful run under the current version.
    failed   — the current version's run failed; re-run only on backfill.
  * Apps hear about results through `result.ready` / `result.failed` in the
    change feed, once per document per run attempt — including documents whose
    bytes had already been read (a cache hit).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from kb import access
from kb.extraction.providers import PROVIDERS, ExtractionError, Provider, sniff_mime
from kb.registry.models import (
    BackfillRequest,
    Document,
    DocumentEventLog,
    DocumentLocation,
    DocumentStatus,
    ExtractionRun,
    Profile,
    ProfileVersion,
    ResultNotice,
)

RESULT_READY = "ResultReady"
RESULT_FAILED = "ResultFailed"
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
#: A run still "running" after this long is assumed to have died with its worker.
STUCK_AFTER = timedelta(minutes=30)


class ProfileError(ValueError):
    """A profile request the app must fix. The message says how."""


def _now() -> datetime:
    return datetime.now(tz=UTC)


# -- definitions ---------------------------------------------------------------


def normalise_definition(body: dict[str, Any]) -> dict[str, Any]:
    schema = body.get("schema")
    if not isinstance(schema, dict) or not schema:
        raise ProfileError("`schema` must be a JSON Schema object")
    prompt = body.get("prompt") or {}
    model = body.get("model") or {}
    provider = model.get("provider")
    if provider not in PROVIDERS:
        raise ProfileError(f"`model.provider` must be one of {', '.join(PROVIDERS)}")
    if provider == "ollama" and not model.get("name"):
        raise ProfileError("an ollama profile must name its model in `model.name`")
    return {
        "schema": schema,
        "prompt": {"system": prompt.get("system") or "", "user": prompt.get("user") or ""},
        "model": {k: model[k] for k in ("provider", "name", "effort") if model.get(k)},
        "inputs": sorted(body.get("inputs") or ["pdf", "images"]),
    }


def definition_hash(definition: dict[str, Any]) -> str:
    blob = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def normalise_scope(raw: Any, who: access.Principal) -> list[dict[str, str]]:
    """Scope entries, each inside one of the app's grants. Default: all grants."""
    if raw is None:
        return [{"source_id": g.source_id, "path_prefix": g.path_prefix} for g in who.grants]
    if not isinstance(raw, list):
        raise ProfileError("`scope` must be a list of {source_id, path_prefix}")
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("source_id"):
            raise ProfileError("each scope entry needs a source_id and a path_prefix")
        prefix = access.normalise_prefix(entry.get("path_prefix") or "/")
        if not who.can_see(entry["source_id"], prefix):
            raise ProfileError(f"{entry['source_id']}:{prefix} is outside this app's grants")
        out.append({"source_id": entry["source_id"], "path_prefix": prefix})
    return sorted(out, key=lambda e: (e["source_id"], e["path_prefix"]))


def put_profile(s: Session, who: access.Principal, name: str, body: dict[str, Any]) -> tuple[Profile, ProfileVersion, bool]:
    """Register or update. Idempotent: the same definition changes nothing."""
    if not NAME.match(name):
        raise ProfileError("profile names are lowercase letters, digits, '.', '_' or '-'")
    definition = normalise_definition(body)
    digest = definition_hash(definition)
    scope = normalise_scope(body.get("scope"), who)

    profile = s.scalar(select(Profile).where(Profile.app_id == who.app_id, Profile.name == name))
    if profile is None:
        profile = Profile(app_id=who.app_id, name=name, scope=scope)
        s.add(profile)
        s.flush()
    elif profile.scope != scope:
        profile.scope = scope
        profile.updated_at = _now()

    version = s.scalar(
        select(ProfileVersion).where(
            ProfileVersion.profile_id == profile.profile_id, ProfileVersion.definition_hash == digest
        )
    )
    changed = False
    if version is None:
        version = ProfileVersion(profile_id=profile.profile_id, definition_hash=digest, definition=definition)
        s.add(version)
        s.flush()
    if profile.current_version_id != version.version_id:
        profile.current_version_id = version.version_id
        profile.updated_at = _now()
        changed = True
    return profile, version, changed


def get_profile(s: Session, app_id: str, name: str) -> Profile | None:
    return s.scalar(select(Profile).where(Profile.app_id == app_id, Profile.name == name))


def current_version(s: Session, profile: Profile) -> ProfileVersion | None:
    return s.get(ProfileVersion, profile.current_version_id) if profile.current_version_id else None


# -- status ----------------------------------------------------------------------


def in_scope(profile: Profile, source_id: str, path: str | None) -> bool:
    return any(
        e["source_id"] == source_id and access.path_under(path, e["path_prefix"]) for e in profile.scope or []
    )


@dataclass
class Member:
    """A live document in a profile's scope, with what status needs."""

    document: Document
    path: str
    content_hash: str
    version_id: str


def members(s: Session, profile: Profile, path_prefix: str | None = None) -> list[Member]:
    out: list[Member] = []
    for entry in profile.scope or []:
        stmt = (
            select(Document, DocumentLocation.path)
            .join(
                DocumentLocation,
                and_(DocumentLocation.document_id == Document.document_id, DocumentLocation.is_current.is_(True)),
            )
            .where(
                Document.source_id == entry["source_id"],
                Document.status == DocumentStatus.ACTIVE.value,
                access.column_under(DocumentLocation.path, entry["path_prefix"]),
            )
        )
        if path_prefix:
            stmt = stmt.where(access.column_under(DocumentLocation.path, access.normalise_prefix(path_prefix)))
        for doc, path in s.execute(stmt):
            ver = doc.current_version
            if ver is not None:
                out.append(Member(doc, path, ver.content_hash, ver.version_id))
    # A document can sit under two overlapping scope entries; count it once.
    return list({m.document.document_id: m for m in out}.values())


def runs_by_content(s: Session, profile: Profile, hashes: set[str]) -> dict[str, list[ExtractionRun]]:
    found: dict[str, list[ExtractionRun]] = {}
    if not hashes:
        return found
    for run in s.scalars(
        select(ExtractionRun).where(
            ExtractionRun.profile_id == profile.profile_id, ExtractionRun.content_hash.in_(hashes)
        )
    ):
        found.setdefault(run.content_hash, []).append(run)
    return found


def classify(runs: list[ExtractionRun], current_version_id: str | None) -> tuple[str, ExtractionRun | None]:
    """(status, the run to show) for one content under one profile."""
    current = next((r for r in runs if r.profile_version_id == current_version_id), None)
    if current is not None:
        return {"done": "current", "failed": "failed"}.get(current.status, "pending"), current
    older = sorted((r for r in runs if r.status == "done"), key=lambda r: r.finished_at or r.started_at)
    if older:
        return "stale", older[-1]
    return "pending", None


def document_result(s: Session, profile: Profile, doc: Document) -> tuple[str, ExtractionRun | None]:
    ver = doc.current_version
    if ver is None or doc.status != DocumentStatus.ACTIVE.value:
        return "none", None
    runs = runs_by_content(s, profile, {ver.content_hash}).get(ver.content_hash, [])
    status, run = classify(runs, profile.current_version_id)
    if not in_scope(profile, doc.source_id, doc.path):
        done = sorted((r for r in runs if r.status == "done"), key=lambda r: r.finished_at or r.started_at)
        return "out_of_scope", (done[-1] if done else None)
    return status, run


def counts(s: Session, profile: Profile) -> dict[str, int]:
    tally = {"current": 0, "stale": 0, "pending": 0, "failed": 0}
    group = members(s, profile)
    runs = runs_by_content(s, profile, {m.content_hash for m in group})
    for m in group:
        status, _ = classify(runs.get(m.content_hash, []), profile.current_version_id)
        tally[status] += 1
    return tally


def request_backfill(s: Session, profile: Profile, path_prefix: str | None) -> int:
    """Queue a re-run of stale and failed documents. Returns how many qualify."""
    prefix = access.normalise_prefix(path_prefix) if path_prefix else None
    group = members(s, profile, prefix)
    runs = runs_by_content(s, profile, {m.content_hash for m in group})
    owed = {
        m.content_hash
        for m in group
        if classify(runs.get(m.content_hash, []), profile.current_version_id)[0] in ("stale", "failed")
    }
    s.add(BackfillRequest(profile_id=profile.profile_id, path_prefix=prefix))
    return sum(1 for m in group if m.content_hash in owed)


def run_payload(run: ExtractionRun, version: ProfileVersion | None) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "profile_version": version.definition_hash if version else None,
        "content_hash": run.content_hash,
        "status": run.status,
        "provider": run.provider,
        "model_requested": run.model_requested,
        "model_used": run.model_used,
        "trigger": run.trigger,
        "attempt": run.attempt,
        "tokens": {"in": run.tokens_in, "out": run.tokens_out},
        "error": run.error,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "output": run.output,
    }


# -- reconcile: run what is owed -------------------------------------------------

#: (document) -> (bytes, mime type from storage). Supplied by the caller, which
#: knows how to reach storage; this module never does.
ContentLoader = Callable[[Document], tuple[bytes, str | None]]


@dataclass
class ReconcileReport:
    ran: int = 0
    failed: int = 0
    reused: int = 0
    notices: int = 0
    stale: int = 0
    shared: int = 0
    errors: list[str] = field(default_factory=list)


def _notify(s: Session, profile: Profile, version: ProfileVersion, m: Member, run: ExtractionRun) -> bool:
    exists = s.scalar(
        select(ResultNotice.id).where(
            ResultNotice.document_id == m.document.document_id,
            ResultNotice.run_id == run.run_id,
            ResultNotice.attempt == run.attempt,
        )
    )
    if exists is not None:
        return False
    s.add(ResultNotice(document_id=m.document.document_id, run_id=run.run_id, attempt=run.attempt))
    s.add(
        DocumentEventLog(
            document_id=m.document.document_id,
            source_id=m.document.source_id,
            event_type=RESULT_READY if run.status == "done" else RESULT_FAILED,
            path=m.path,
            version_id=m.version_id,
            content_hash=m.content_hash,
            detail={
                "app_id": profile.app_id,
                "profile": profile.name,
                "profile_version": version.definition_hash,
                "run_id": run.run_id,
            },
        )
    )
    return True


def _claim(
    session_factory: sessionmaker[Session], profile: Profile, version: ProfileVersion, m: Member, trigger: str
) -> str | None:
    """Take the (version, content) run for this worker. None if someone else has it."""
    model = version.definition.get("model", {})
    with session_factory() as s:
        existing = s.scalar(
            select(ExtractionRun).where(
                ExtractionRun.profile_version_id == version.version_id,
                ExtractionRun.content_hash == m.content_hash,
            )
        )
        if existing is None:
            run = ExtractionRun(
                profile_id=profile.profile_id,
                profile_version_id=version.version_id,
                content_hash=m.content_hash,
                document_id=m.document.document_id,
                version_id=m.version_id,
                provider=model.get("provider", "mock"),
                model_requested=model.get("name"),
                trigger=trigger,
            )
            s.add(run)
            try:
                s.commit()
            except IntegrityError:
                return None
            return run.run_id
        # A retry: only a failed run, or one stuck since its worker died.
        cutoff = _now() - STUCK_AFTER
        claimed = s.execute(
            update(ExtractionRun)
            .where(
                ExtractionRun.run_id == existing.run_id,
                (ExtractionRun.status == "failed")
                | ((ExtractionRun.status == "running") & (ExtractionRun.started_at < cutoff)),
            )
            .values(
                status="running", attempt=ExtractionRun.attempt + 1, trigger=trigger,
                started_at=_now(), finished_at=None, error=None,
            )
        ).rowcount
        s.commit()
        return existing.run_id if claimed else None


def _donor(session_factory: sessionmaker[Session], version: ProfileVersion, content_hash: str) -> str | None:
    """A finished run of these bytes under an identical definition, in any profile.

    One profile per person (or per app) with the same schema, prompt and model
    is common; the same report in two people's folders must still cost one call.
    """
    with session_factory() as s:
        return s.scalar(
            select(ExtractionRun.run_id)
            .join(ProfileVersion, ProfileVersion.version_id == ExtractionRun.profile_version_id)
            .where(
                ProfileVersion.definition_hash == version.definition_hash,
                ProfileVersion.version_id != version.version_id,
                ExtractionRun.content_hash == content_hash,
                ExtractionRun.status == "done",
            )
            .limit(1)
        )


def _copy(session_factory: sessionmaker[Session], run_id: str, donor_id: str) -> None:
    """Fill a claimed run from the donor's output. No model is called; tokens stay
    empty, because nothing was spent on this run."""
    with session_factory() as s:
        run, donor = s.get(ExtractionRun, run_id), s.get(ExtractionRun, donor_id)
        run.status, run.output, run.error = "done", donor.output, None
        run.provider, run.model_requested, run.model_used = donor.provider, donor.model_requested, donor.model_used
        run.tokens_in = run.tokens_out = None
        run.finished_at = _now()
        s.commit()


def _execute(
    session_factory: sessionmaker[Session],
    run_id: str,
    version: ProfileVersion,
    m: Member,
    load: ContentLoader,
    providers: dict[str, Provider],
) -> bool:
    definition = version.definition
    provider = providers.get(definition.get("model", {}).get("provider", ""))
    output = error = model_used = None
    tokens_in = tokens_out = None
    try:
        if provider is None:
            raise ExtractionError(f"no provider {definition.get('model', {}).get('provider')!r} is configured")
        data, storage_mime = load(m.document)
        result = provider.extract(data, sniff_mime(data, storage_mime), definition)
        output, model_used = result.output, result.model_used
        tokens_in, tokens_out = result.tokens_in, result.tokens_out
    except ExtractionError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 — any failure is recorded on the run, not lost
        error = f"{exc.__class__.__name__}: {exc}"
    with session_factory() as s:
        run = s.get(ExtractionRun, run_id)
        run.status = "failed" if error else "done"
        run.error, run.output, run.model_used = error, output, model_used
        run.tokens_in, run.tokens_out = tokens_in, tokens_out
        run.finished_at = _now()
        s.commit()
    return error is None


def reconcile(
    session_factory: sessionmaker[Session],
    load: ContentLoader,
    providers: dict[str, Provider],
) -> ReconcileReport:
    """One pass over every profile: run what is owed, announce what is ready."""
    report = ReconcileReport()
    with session_factory() as s:
        profiles = [p.profile_id for p in s.scalars(select(Profile))]

    for profile_id in profiles:
        with session_factory() as s:
            profile = s.get(Profile, profile_id)
            version = current_version(s, profile)
            if version is None:
                continue
            backfills = list(
                s.scalars(
                    select(BackfillRequest).where(
                        BackfillRequest.profile_id == profile_id, BackfillRequest.done_at.is_(None)
                    )
                )
            )
            group = members(s, profile)
            runs = runs_by_content(s, profile, {m.content_hash for m in group})

        def backfilled(m: Member) -> bool:
            return any(b.path_prefix is None or access.path_under(m.path, b.path_prefix) for b in backfills)

        by_content: dict[str, list[Member]] = {}
        for m in group:
            by_content.setdefault(m.content_hash, []).append(m)

        for content_hash, docs in by_content.items():
            status, _ = classify(runs.get(content_hash, []), version.version_id)
            wanted = docs[0]
            trigger = None
            if status == "pending" and not runs.get(content_hash):
                trigger = "new_file"
            elif status == "pending":
                # A run under the current version is in flight elsewhere.
                trigger = None
            elif status in ("stale", "failed") and any(backfilled(d) for d in docs):
                trigger = "backfill"
            elif status == "stale":
                report.stale += len(docs)
            if trigger:
                donor = _donor(session_factory, version, content_hash)
                run_id = _claim(session_factory, profile, version, wanted, "shared" if donor else trigger)
                if run_id is not None and donor:
                    _copy(session_factory, run_id, donor)
                    report.shared += 1
                elif run_id is not None:
                    ok = _execute(session_factory, run_id, version, wanted, load, providers)
                    report.ran += ok
                    report.failed += not ok

            # Announce the outcome to every document with these bytes.
            with session_factory() as s:
                run = s.scalar(
                    select(ExtractionRun).where(
                        ExtractionRun.profile_version_id == version.version_id,
                        ExtractionRun.content_hash == content_hash,
                        ExtractionRun.status.in_(("done", "failed")),
                    )
                )
                if run is not None:
                    profile_row = s.get(Profile, profile_id)
                    for d in docs:
                        if _notify(s, profile_row, version, d, run):
                            report.notices += 1
                            if trigger is None and run.status == "done":
                                report.reused += 1
                s.commit()

        if backfills:
            with session_factory() as s:
                for b in backfills:
                    s.get(BackfillRequest, b.id).done_at = _now()
                s.commit()
    return report
