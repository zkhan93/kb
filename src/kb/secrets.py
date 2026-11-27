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

`EncryptedFileSecretStore` is the default: the same file, with every value
encrypted under a key that lives somewhere else — `KB_SECRET_KEY`, or a key
file outside the data directory. Nothing in kb writes to storage, but a
Nextcloud app password cannot be made read-only, so a copied data directory or
backup must not yield one.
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


#: Marks an encrypted value, so a legacy plaintext value is recognisable and
#: can be re-encrypted rather than misread.
ENC_PREFIX = "fernet:v1:"


def _data_dir() -> Path:
    return Path(os.environ.get("KB_DATA_DIR") or "~/.local/share/kb").expanduser()


def _key_file() -> Path:
    return Path(os.environ.get("KB_SECRET_KEY_FILE") or "~/.config/kb/secret.key").expanduser()


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def load_key(*, secrets_path: Path | None = None, create: bool = True) -> bytes:
    """The encryption key, from wherever it lives — never beside the secrets.

    Order: `KB_SECRET_KEY` (a Fernet key), then the key file
    (`KB_SECRET_KEY_FILE`, default `~/.config/kb/secret.key`). With neither, a
    key file is created 0600 at the default location. A key file inside the
    data directory, or beside the secret file, is refused: a key stored with
    what it protects protects nothing.
    """
    from cryptography.fernet import Fernet

    raw = os.environ.get("KB_SECRET_KEY")
    if raw:
        return raw.strip().encode()

    path = _key_file()
    for guarded in filter(None, [_data_dir(), secrets_path.parent if secrets_path else None]):
        if _inside(path, guarded):
            raise RuntimeError(
                f"the secret key file {path} is inside {guarded}, next to what it "
                "encrypts. Put it elsewhere (KB_SECRET_KEY_FILE) or set KB_SECRET_KEY."
            )
    if path.is_file():
        return path.read_text().strip().encode()
    if not create:
        raise RuntimeError(f"no secret key: set KB_SECRET_KEY or create {path}")

    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, stat.S_IRWXU)
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as handle:
        handle.write(key.decode() + "\n")
    return key


class EncryptedFileSecretStore(FileSecretStore):
    """`FileSecretStore`, with each value encrypted (Fernet: AES-CBC + HMAC).

    Names stay readable, so the UI can say *that* a credential is set and a
    source's secrets can be removed by prefix. Values written by the older
    plaintext store are re-encrypted the first time the store opens.
    """

    def __init__(self, path: str | Path, key: bytes) -> None:
        from cryptography.fernet import Fernet

        super().__init__(path)
        self._fernet = Fernet(key)
        self._upgrade_plaintext()

    def _encrypt(self, value: str) -> str:
        return ENC_PREFIX + self._fernet.encrypt(value.encode()).decode()

    def _decrypt(self, stored: str) -> str:
        from cryptography.fernet import InvalidToken

        if not stored.startswith(ENC_PREFIX):
            return stored  # legacy plaintext; rewritten by _upgrade_plaintext
        try:
            return self._fernet.decrypt(stored[len(ENC_PREFIX):].encode()).decode()
        except InvalidToken as exc:
            raise RuntimeError(
                f"a secret in {self.path} does not decrypt with the configured key. "
                "The key changed or the file was copied from another install; "
                "re-enter the credential in the UI."
            ) from exc

    def _upgrade_plaintext(self) -> None:
        values = self._read()
        plain = {k: v for k, v in values.items() if not v.startswith(ENC_PREFIX)}
        if plain:
            values.update({k: self._encrypt(v) for k, v in plain.items()})
            self._write(values)

    def get(self, name: str) -> str | None:
        stored = self._read().get(name)
        return None if stored is None else self._decrypt(stored)

    def put(self, name: str, value: str) -> None:
        values = self._read()
        values[name] = self._encrypt(value)
        self._write(values)


def default_store() -> EncryptedFileSecretStore:
    """Where secrets live unless a deployment says otherwise.

    `KB_SECRETS_PATH` overrides; otherwise alongside the data directory rather
    than in the repo, so it is not swept into a git commit by accident. The
    key comes from `load_key`, which keeps it out of both.
    """
    override = os.environ.get("KB_SECRETS_PATH")
    path = Path(override).expanduser() if override else _data_dir() / "secrets.json"
    return EncryptedFileSecretStore(path, load_key(secrets_path=path))
