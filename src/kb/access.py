"""Who may read what: app tokens and their grants.

Apps never talk to storage and never hold its credentials. They hold a kb
token, and the token carries *grants* — `(source_id, path_prefix)` pairs. Every
answer kb gives an app is filtered to documents inside a grant: listings,
changes, originals, and later results and search.

Kept apart from the API so the CLI can issue tokens without the web stack, and
apart from the registry because it is policy, not persistence.
"""

from __future__ import annotations

import hashlib
import hmac
import posixpath
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, false, func, or_, select
from sqlalchemy.orm import Session

from kb.registry.models import App, AppGrant, Source

TOKEN_PREFIX = "kbapp"


def normalise_prefix(prefix: str) -> str:
    """`Medical/`, `/Medical` and `/Medical/` are one grant: `/Medical`."""
    cleaned = posixpath.normpath("/" + (prefix or "").strip().strip("/"))
    return "/" if cleaned in ("/", "//", ".") else cleaned


def path_under(path: str | None, prefix: str) -> bool:
    """Whether `path` is `prefix` or inside it. Case-sensitive, as storage is."""
    if path is None:
        return False
    if prefix == "/":
        return True
    return path == prefix or path.startswith(prefix + "/")


def column_under(column: ColumnElement, prefix: str) -> ColumnElement[bool]:
    """`path_under`, as SQL.

    Compared with `substr` rather than `LIKE`: SQLite's LIKE is
    case-insensitive, and `/medical` must not see inside `/Medical`.
    """
    if prefix == "/":
        return column.is_not(None)
    return or_(column == prefix, func.substr(column, 1, len(prefix) + 1) == prefix + "/")


@dataclass(frozen=True)
class Grant:
    source_id: str
    path_prefix: str

    @classmethod
    def parse(cls, raw: str) -> Grant:
        """`nextcloud:/Medical` → Grant("nextcloud", "/Medical")."""
        source_id, sep, prefix = raw.partition(":")
        if not source_id or not sep:
            raise ValueError(f"a grant is SOURCE:/path, got {raw!r}")
        return cls(source_id=source_id, path_prefix=normalise_prefix(prefix))


@dataclass(frozen=True)
class Principal:
    """An authenticated app and what it may see."""

    app_id: str
    name: str
    grants: tuple[Grant, ...]

    def can_see(self, source_id: str, path: str | None) -> bool:
        return any(g.source_id == source_id and path_under(path, g.path_prefix) for g in self.grants)

    def source_ids(self) -> set[str]:
        return {g.source_id for g in self.grants}

    def visible(self, source_column: ColumnElement, *path_columns: ColumnElement) -> ColumnElement[bool]:
        """SQL: the row's source and any one of its paths fall inside a grant."""
        clauses = [
            and_(source_column == g.source_id, or_(*(column_under(c, g.path_prefix) for c in path_columns)))
            for g in self.grants
        ]
        return or_(*clauses) if clauses else false()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue(session: Session, name: str, grants: list[Grant]) -> tuple[App, str]:
    """Create an app and return its token. The token is shown once, never stored."""
    if not grants:
        raise ValueError("an app needs at least one grant, or it can see nothing")
    for g in grants:
        if session.get(Source, g.source_id) is None:
            raise ValueError(f"no source {g.source_id!r}")
    if session.scalar(select(App).where(App.name == name)) is not None:
        raise ValueError(f"an app named {name!r} already exists; revoke it first")

    prefix = secrets.token_hex(4)
    token = f"{TOKEN_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}"
    app = App(name=name, token_prefix=prefix, token_hash=_hash(token))
    app.grants = [AppGrant(source_id=g.source_id, path_prefix=g.path_prefix) for g in set(grants)]
    session.add(app)
    session.flush()
    return app, token


def authenticate(session: Session, token: str) -> Principal | None:
    parts = token.split("_", 2)
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return None
    app = session.scalar(select(App).where(App.token_prefix == parts[1]))
    if app is None or app.revoked_at is not None:
        return None
    if not hmac.compare_digest(app.token_hash, _hash(token)):
        return None
    return Principal(
        app_id=app.app_id,
        name=app.name,
        grants=tuple(Grant(g.source_id, g.path_prefix) for g in app.grants),
    )


def revoke(session: Session, name: str) -> bool:
    app = session.scalar(select(App).where(App.name == name, App.revoked_at.is_(None)))
    if app is None:
        return False
    app.revoked_at = datetime.now(tz=UTC)
    # Free the name, so the app can be re-issued a token under it.
    app.name = f"{app.name}#revoked-{app.token_prefix}"
    return True


def list_apps(session: Session) -> list[App]:
    return list(session.scalars(select(App).order_by(App.created_at)))
