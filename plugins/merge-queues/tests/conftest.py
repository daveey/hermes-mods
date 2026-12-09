"""Load the plugin package under a fixed name (its hyphenated directory is not importable as a package)."""
import importlib.util
import sys
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NAME = 'merge_queues_under_test'

if NAME not in sys.modules:
    spec = importlib.util.spec_from_file_location(NAME, ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = mod
    spec.loader.exec_module(mod)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Never read this machine's Hermes home or GitHub credentials."""
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('HERMES_MERGE_QUEUES_CONFIG', raising=False)
    for k in ('HERMES_MERGE_QUEUES_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN',
              'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN',
              'HERMES_MERGE_QUEUES_AURORA_HOME'):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / 'home').mkdir()


@pytest.fixture(autouse=True)
def _sqlite_test_backend(request, monkeypatch):
    """Only tests inject SQLite. Runtime contract tests exercise the real constructor."""
    if request.module.__name__.endswith(('test_runtime_store', 'test_pg_recovery')):
        return
    from merge_queues_under_test.store import Store

    class TestConnection(sqlite3.Connection):
        def __exit__(self, *args):
            # Like CPConnection, finish the transaction AND close the handle.
            # sqlite3.Connection.__exit__ alone leaves WAL checkpoint/cleanup
            # to GC, which can otherwise write old data after an Aurora switch.
            try:
                return super().__exit__(*args)
            finally:
                self.close()

    def connect(path):
        c = sqlite3.connect(str(path), timeout=10, factory=TestConnection)
        c.execute('PRAGMA journal_mode=WAL').fetchone()
        c.execute('PRAGMA busy_timeout=10000')
        return c
    def inject(cls):
        original = cls.__init__
        def init(self, *args, **kwargs):
            kwargs.setdefault('connection_factory', connect)
            original(self, *args, **kwargs)
        monkeypatch.setattr(cls, '__init__', init)
    inject(Store)
    return inject
