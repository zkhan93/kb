"""Storage credentials are encrypted at rest, with the key kept elsewhere."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("cryptography")

from cryptography.fernet import Fernet  # noqa: E402

from kb.secrets import ENC_PREFIX, EncryptedFileSecretStore, default_store, load_key  # noqa: E402

PASSWORD = "nextcloud-app-password-1234"


def test_values_are_not_readable_on_disk(tmp_path):
    store = EncryptedFileSecretStore(tmp_path / "secrets.json", Fernet.generate_key())
    store.put("nextcloud.password", PASSWORD)
    raw = (tmp_path / "secrets.json").read_text()
    assert PASSWORD not in raw
    assert json.loads(raw)["nextcloud.password"].startswith(ENC_PREFIX)
    assert store.get("nextcloud.password") == PASSWORD
    assert store.names() == ["nextcloud.password"]


def test_a_copied_file_is_useless_without_the_key(tmp_path):
    EncryptedFileSecretStore(tmp_path / "secrets.json", Fernet.generate_key()).put("a.password", PASSWORD)
    stranger = EncryptedFileSecretStore(tmp_path / "secrets.json", Fernet.generate_key())
    with pytest.raises(RuntimeError, match="does not decrypt"):
        stranger.get("a.password")


def test_legacy_plaintext_is_encrypted_on_open(tmp_path):
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps({"old.password": PASSWORD}))
    store = EncryptedFileSecretStore(path, Fernet.generate_key())
    assert PASSWORD not in path.read_text()
    assert store.get("old.password") == PASSWORD


def test_default_store_keeps_the_key_outside_the_data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_SECRET_KEY", raising=False)
    monkeypatch.delenv("KB_SECRETS_PATH", raising=False)
    monkeypatch.setenv("KB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KB_SECRET_KEY_FILE", str(tmp_path / "config" / "secret.key"))
    store = default_store()
    store.put("s.password", PASSWORD)
    key_file = tmp_path / "config" / "secret.key"
    assert key_file.is_file()
    assert oct(key_file.stat().st_mode & 0o777) == "0o600"
    assert PASSWORD not in (tmp_path / "data" / "secrets.json").read_text()
    assert default_store().get("s.password") == PASSWORD  # same key, reloaded


def test_a_key_beside_the_secrets_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_SECRET_KEY", raising=False)
    monkeypatch.setenv("KB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KB_SECRET_KEY_FILE", str(tmp_path / "data" / "secret.key"))
    with pytest.raises(RuntimeError, match="next to what it encrypts"):
        load_key()


def test_key_from_environment_wins(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("KB_SECRET_KEY", key)
    monkeypatch.setenv("KB_SECRET_KEY_FILE", str(tmp_path / "unused.key"))
    assert load_key() == key.encode()
    assert not (tmp_path / "unused.key").exists()
