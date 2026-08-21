from __future__ import annotations

import pytest

from kb.connectors.local_folder import LocalFolderConnector
from kb.registry.store import Registry, create_database
from kb.sync import SyncService


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    return root


@pytest.fixture
def env(tmp_path, workspace):
    """A registry plus a tier 3 connector over a real directory tree.

    Tier 3 on purpose: it exercises the heuristic identity paths, which is where
    the bugs live. If the core is correct here it is correct on Dropbox.
    """
    engine, session_factory = create_database(f"sqlite:///{tmp_path/'kb.db'}")
    connector = LocalFolderConnector(workspace)
    svc = SyncService(session_factory)
    svc.register(connector, source_id="local-test", name="Local test tree")

    class Env:
        def __init__(self):
            self.root = workspace
            self.connector = connector
            self.svc = svc
            self.session_factory = session_factory

        def sync(self, **kw):
            return self.svc.sync(self.connector, "local-test", **kw)

        def registry(self):
            return Registry(self.session_factory())

        def write(self, rel: str, content: str):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
            return p

    return Env()
