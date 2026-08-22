"""The capability floor: a plain directory tree.

No stable object IDs. No change feed. No free content hash. This is the
worst-case provider, and it exists to keep the abstraction honest. If the
event schema and identity engine are correct against both this and Dropbox
(the best case), they are correct for everything in between.

Building only against a tier 1 provider silently bakes in "stable IDs always
exist", and the first SFTP source forces a refactor of the one layer you least
want to refactor.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kb.events import (
    Capabilities,
    ChangeBatch,
    CheckResult,
    Enumeration,
    SourceObservation,
    namespaced_hash,
)

_HASH_CHUNK = 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


class LocalFolderConnector:
    """Read-only scan of a directory tree.

    Object IDs are deliberately *not* provided: a filesystem inode is not a
    durable identifier across the operations we care about, and pretending
    otherwise would let tier 3 code paths go untested.
    """

    kind = "local_folder"

    def __init__(self, root: str | Path, *, ignore_hidden: bool = True) -> None:
        self.root = Path(root).resolve()
        self.ignore_hidden = ignore_hidden
        # Memo keyed by (path, size, mtime_ns). Avoids rehashing unchanged files
        # within a process. A real SFTP connector needs this persisted, since
        # there the read is a network transfer, not a page-cache hit.
        self._hash_memo: dict[tuple[str, int, int], str] = {}

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(
            stable_object_id=False,
            change_feed=False,
            hash_without_download=False,
            permissions=False,
        )

    # -- internal ---------------------------------------------------------

    def _rel(self, p: Path) -> str:
        return "/" + p.relative_to(self.root).as_posix()

    def _abs(self, rel_path: str) -> Path:
        return self.root / rel_path.lstrip("/")

    def _observe(self, p: Path) -> SourceObservation:
        st = p.stat()
        key = (str(p), st.st_size, st.st_mtime_ns)
        content_hash = self._hash_memo.get(key)
        if content_hash is None:
            content_hash = namespaced_hash(sha256_file(p))
            self._hash_memo[key] = content_hash
        return SourceObservation(
            path=self._rel(p),
            name=p.name,
            source_object_id=None,
            is_dir=False,
            size=st.st_size,
            mime_type=mimetypes.guess_type(p.name)[0],
            modified_at=datetime.fromtimestamp(st.st_mtime, tz=UTC),
            # No provider version marker exists, so synthesise one from the
            # metadata the filesystem does give us.
            etag=f"{st.st_size}-{st.st_mtime_ns}",
            content_hash=content_hash,
        )

    def _walk(self):
        for dirpath, dirnames, filenames in os.walk(self.root):
            if self.ignore_hidden:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                filenames = [f for f in filenames if not f.startswith(".")]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.is_file() and not p.is_symlink():
                    yield p

    # -- connector interface ----------------------------------------------

    def check(self) -> CheckResult:
        """Cheap: stat the root and read one level. Never walks the tree."""
        if not self.root.exists():
            return CheckResult(
                ok=False, summary=f"{self.root} does not exist",
                detail={"root": str(self.root)},
            )
        if not self.root.is_dir():
            return CheckResult(
                ok=False, summary=f"{self.root} is not a directory",
                detail={"root": str(self.root)},
            )
        if not os.access(self.root, os.R_OK | os.X_OK):
            return CheckResult(
                ok=False,
                summary=f"{self.root} is not readable by this process",
                detail={"root": str(self.root)},
            )
        try:
            top = list(os.scandir(self.root))
        except OSError as exc:
            return CheckResult(ok=False, summary=f"cannot read {self.root}: {exc}")
        files = sum(1 for e in top if e.is_file())
        dirs = sum(1 for e in top if e.is_dir())
        return CheckResult(
            ok=True,
            summary=(
                f"readable — {files} file{'' if files == 1 else 's'} and "
                f"{dirs} folder{'' if dirs == 1 else 's'} at the top level"
            ),
            detail={"root": str(self.root), "top_level_files": files, "top_level_dirs": dirs},
            capabilities=self.capabilities,
        )

    def list_changes(self, cursor: dict[str, Any] | None = None) -> ChangeBatch:
        """Full snapshot every time. There is no cheaper option here."""
        observations = [self._observe(p) for p in self._walk()]
        return ChangeBatch(
            observations=observations,
            deletions=[],
            cursor={"scanned_at": datetime.now(tz=UTC).isoformat()},
            enumeration=Enumeration.COMPLETE,
        )

    def get_object(self, object_id: str) -> SourceObservation | None:
        # For this provider the only addressable identifier is the path.
        p = self._abs(object_id)
        return self._observe(p) if p.is_file() else None

    def get_content(self, object_id: str) -> bytes:
        return self._abs(object_id).read_bytes()

    def get_metadata(self, object_id: str) -> dict[str, Any]:
        p = self._abs(object_id)
        if not p.exists():
            return {}
        st = p.stat()
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "mode": st.st_mode}

    def get_permissions(self, object_id: str) -> dict[str, Any] | None:
        return None

    def resolve_path(self, object_id: str) -> str | None:
        p = self._abs(object_id)
        return self._rel(p) if p.exists() else None
