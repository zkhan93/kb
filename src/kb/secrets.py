"""A managed secret store, so a source can be configured entirely from the UI.

The existing `env:` and `file:` credential schemes are right for immutable
deployments, but neither can be *set* from a web form — you cannot write an
environment variable from a browser. This adds a third scheme that can.

Deliberate boundaries:

  * Secrets live outside the registry database. A `pg_dump`, a SQLite file
    copied to a laptop, or a backup that leaks does not leak credentials.
  * The file is written 0600 and the containing directory 0700. On a
    single-user self-hosted box the filesystem *is* the security boundary —
    the same one already protecting the database — so this is honest about
    what it does rather than pretending encryption-at-rest adds a layer when
    the key would sit on the same disk.
  * Values are write-only through the API. There is no read endpoint, and
    `describe()` exists so the UI can show *that* a credential is set without
    ever transporting it.

An encrypting store slots in behind the same protocol when a deployment
genuinely separates key from disk.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Protocol


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def put(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...
    def names(self) -> list[str]: ...


def secret_name(source_id: str, key: str) -> str:
    """Namespace a secret to its source, so deleting a source is unambiguous."""
    return f"{source_id}.{key}"


class MemorySecretStore:
    """For tests, and for deployments that want secrets to die with the process."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._values: dict[str, str] = dict(initial or {})

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def put(self, name: str, value: str) -> None:
        self._values[name] = value

    def delete(self, name: str) -> None:
        self._values.pop(name, None)

    def names(self) -> list[str]:
        return sorted(self._values)


class FileSecretStore:
    """JSON on disk, 0600, outside the registry."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def _read(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text() or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"secret store at {self.path} is not valid JSON: {exc}. Refusing to "
                "overwrite it — move it aside if you intend to start fresh."
            ) from exc
        return {k: v for k, v in data.items() if isinstance(v, str)}

    def _write(self, values: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, stat.S_IRWXU)
        # Write via a private temp file in the same directory, then replace, so
        # a crash cannot leave a truncated store and the secret is never briefly
        # world-readable.
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(values, handle, indent=2, sort_keys=True)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.path)
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)

    def get(self, name: str) -> str | None:
        return self._read().get(name)

    def put(self, name: str, value: str) -> None:
        values = self._read()
        values[name] = value
        self._write(values)

    def delete(self, name: str) -> None:
        values = self._read()
        if values.pop(name, None) is not None:
            self._write(values)

    def delete_prefix(self, prefix: str) -> int:
        """Remove every secret belonging to one source."""
        values = self._read()
        doomed = [k for k in values if k == prefix or k.startswith(prefix + ".")]
        for key in doomed:
            del values[key]
        if doomed:
            self._write(values)
        return len(doomed)

    def names(self) -> list[str]:
        return sorted(self._read())


def default_store() -> FileSecretStore:
    """Where secrets live unless a deployment says otherwise.

    `KB_SECRETS_PATH` overrides; otherwise alongside the data directory rather
    than in the repo, so it is not swept into a git commit by accident.
    """
    override = os.environ.get("KB_SECRETS_PATH")
    if override:
        return FileSecretStore(override)
    base = os.environ.get("KB_DATA_DIR") or "~/.local/share/kb"
    return FileSecretStore(Path(base).expanduser() / "secrets.json")
