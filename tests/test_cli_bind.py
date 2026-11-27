"""Neither entrypoint serves the corpus on a routable interface without a token."""

import pytest

from kb import cli


@pytest.mark.parametrize("command", ["serve", "up"])
def test_open_bind_without_token_is_refused(command, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)  # no stray .env supplies a token
    monkeypatch.delenv("KB_API_TOKEN", raising=False)
    db = f"sqlite:///{tmp_path / 'kb.db'}"
    assert cli.main(["--db", db, command, "--host", "0.0.0.0"]) == 2
    assert "refusing to bind 0.0.0.0" in capsys.readouterr().err
