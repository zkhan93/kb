"""`.env` loading: the rules that keep it from being a surprise."""

from __future__ import annotations

import os

import pytest

from kb import env


def test_real_environment_always_wins(tmp_path, monkeypatch):
    """`KB_API_TOKEN=x kb serve` must do what it looks like it does.

    A file that overrides an explicit variable turns every deployment override
    into a silent no-op, and the failure is invisible: the process starts
    happily with the wrong token.
    """
    f = tmp_path / ".env"
    f.write_text("KB_API_TOKEN=from-file\nKB_DATABASE_URL=sqlite:///file.db\n")
    f.chmod(0o600)
    monkeypatch.setenv("KB_API_TOKEN", "from-shell")
    monkeypatch.delenv("KB_DATABASE_URL", raising=False)

    applied, warnings = env.load(f)

    assert os.environ["KB_API_TOKEN"] == "from-shell"
    assert os.environ["KB_DATABASE_URL"] == "sqlite:///file.db"
    assert applied == ["KB_DATABASE_URL"]
    assert not warnings


def test_parsing_accepts_what_people_actually_write():
    values, malformed = env.parse(
        """
        # a comment
        KB_API_TOKEN=plain

        export KB_DATA_DIR=/var/lib/kb
        KB_QUOTED="with spaces"
        KB_SINGLE='single'
        KB_EMPTY=
        KB_URL=postgresql://kb:pw@localhost:5432/kb?sslmode=require
        """
    )
    assert values == {
        "KB_API_TOKEN": "plain",
        "KB_DATA_DIR": "/var/lib/kb",
        "KB_QUOTED": "with spaces",
        "KB_SINGLE": "single",
        "KB_EMPTY": "",
        # An `=` in the value is not a delimiter, or every connection string breaks.
        "KB_URL": "postgresql://kb:pw@localhost:5432/kb?sslmode=require",
    }
    assert not malformed


def test_there_is_no_interpolation():
    """A config file that evaluates is a config file that surprises."""
    values, _ = env.parse("KB_DATA_DIR=$HOME/kb\n")
    assert values["KB_DATA_DIR"] == "$HOME/kb"


def test_a_typo_is_reported_not_swallowed(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("KB_GOOD=1\nthis is not a setting\nKB_ALSO_GOOD=2\n")
    f.chmod(0o600)
    monkeypatch.delenv("KB_GOOD", raising=False)
    monkeypatch.delenv("KB_ALSO_GOOD", raising=False)

    applied, warnings = env.load(f)

    assert sorted(applied) == ["KB_ALSO_GOOD", "KB_GOOD"]
    assert any("line(s) 2" in w for w in warnings)


def test_loose_permissions_are_flagged(tmp_path):
    """It holds credentials by design, so the secret store's standard applies."""
    f = tmp_path / ".env"
    f.write_text("KB_API_TOKEN=x\n")
    f.chmod(0o644)
    _, warnings = env.load(f)
    assert any("readable by others" in w for w in warnings)

    f.chmod(0o600)
    _, warnings = env.load(f)
    assert not warnings


def test_nothing_is_reported_by_value(tmp_path, monkeypatch):
    """The startup line names keys. A secret must not be printable by accident."""
    f = tmp_path / ".env"
    f.write_text("KB_API_TOKEN=super-secret-value\n")
    f.chmod(0o600)
    monkeypatch.delenv("KB_API_TOKEN", raising=False)

    lines = env.report(*env.load(f))

    assert lines
    assert all("super-secret-value" not in line for line in lines)
    assert any("KB_API_TOKEN" in line for line in lines)


def test_the_search_stops_at_a_project_root(tmp_path, monkeypatch):
    """Running `kb` from a subdirectory must not pick up ~/.env.

    Walking to the filesystem root would eventually find someone's home
    directory file and apply it, which is a genuinely bad surprise.
    """
    monkeypatch.delenv("KB_ENV_FILE", raising=False)
    (tmp_path / ".env").write_text("KB_OUTSIDE=1\n")
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    (project / "pyproject.toml").write_text("")

    assert env.find(project / "sub") is None

    (project / ".env").write_text("KB_INSIDE=1\n")
    assert env.find(project / "sub") == project / ".env"


def test_an_explicit_file_wins_over_the_search(tmp_path, monkeypatch):
    named = tmp_path / "deploy.env"
    named.write_text("KB_NAMED=1\n")
    monkeypatch.setenv("KB_ENV_FILE", str(named))
    assert env.find() == named

    monkeypatch.setenv("KB_ENV_FILE", str(tmp_path / "missing.env"))
    assert env.find() is None


def test_no_env_file_is_a_normal_state(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_ENV_FILE", str(tmp_path / "nope"))
    assert env.load() == ([], [])
    assert env.report([], []) == []


# -- the precedence chain, at the entrypoint ----------------------------------

def test_the_cli_database_precedence(tmp_path, monkeypatch, capsys):
    """`--db` beats the shell, which beats `.env`, which beats the default.

    Worth pinning because the failure is silent and confusing: the CLI reading
    a different database than the inspector serving in the next terminal.
    """
    from kb import cli

    f = tmp_path / ".env"
    f.write_text("KB_DATABASE_URL=sqlite:///from-file.db\n")
    f.chmod(0o600)
    monkeypatch.setenv("KB_ENV_FILE", str(f))
    monkeypatch.delenv("KB_DATABASE_URL", raising=False)

    seen: list[str] = []
    monkeypatch.setattr(cli, "cmd_ls", lambda args: seen.append(args.db) or 0)

    cli.main(["ls"])
    assert seen[-1] == "sqlite:///from-file.db"

    monkeypatch.setenv("KB_DATABASE_URL", "sqlite:///from-shell.db")
    cli.main(["ls"])
    assert seen[-1] == "sqlite:///from-shell.db"

    cli.main(["--db", "sqlite:///from-flag.db", "ls"])
    assert seen[-1] == "sqlite:///from-flag.db"
