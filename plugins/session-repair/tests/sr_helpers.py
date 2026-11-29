"""Shared test setup: a temp HERMES_HOME with one board built by core's kanban_db, and a scanner over it."""
import importlib.util
import sys
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
_environments = []


def close_environments():
    while _environments:
        _environments.pop().close()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def fixtures():
    return load('_sr_fixtures', PLUGIN / 'tests' / 'fixtures' / 'patterns.py')


class Env:
    """One test's world: board (writable, the test's own), state.db, and `scan()` with the real readers."""

    def __init__(self, tmp_path, monkeypatch, *, max_in_progress=4):
        monkeypatch.setenv('HERMES_HOME', str(tmp_path))
        monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
        monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
        monkeypatch.delenv('HERMES_KANBAN_BOARD', raising=False)
        monkeypatch.setenv('HERMES_HUB_STATE', str(tmp_path / 'hub-state'))
        from hermes_cli import kanban_session_activity as activity
        monkeypatch.setattr(activity, '_hub_db_path', lambda: None)
        activity._reset_cache_for_tests()
        from hermes_cli import kanban_origin, kanban_execution_observations as execution
        monkeypatch.setattr(kanban_origin, 'gateway_names', lambda: ('repair-fixture',))
        monkeypatch.setattr(execution, 'local_scope', lambda: ('repair-fixture', 'default'))
        (tmp_path / 'config.yaml').write_text(
            f'kanban:\n  max_in_progress: {max_in_progress}\n'
            f'  sync:\n    key_file: {tmp_path / "missing-gateway.key"}\n')
        from hermes_cli.kanban_db_connect import connect
        self.home = tmp_path
        self.path = tmp_path / 'kanban.db'
        self.conn = connect(self.path)
        from hermes_state import SessionDB
        self.session_db = SessionDB(db_path=tmp_path / 'state.db')
        self.state = self.session_db._conn
        self._sources = []
        _environments.append(self)
        self.now = time.time()
        self.scan_mod = load('_sr_scan', PLUGIN / 'scan.py')
        from hermes_session_state_store import SessionStateStore
        SessionStateStore(self.session_db, home=self.home).stop()
        self.monkeypatch = monkeypatch

    def sources(self, now=None):
        api, _ = self.scan_mod.load_panel()
        readers = api.CoreReaders(state_db=self.home / 'state.db')
        self.monkeypatch.setattr(readers, 'boards', lambda: [('default', self.path)])
        return_value = self.scan_mod.Sources(readers, now=self.now if now is None else now)
        self._sources.append(return_value)
        return return_value

    def close(self):
        if getattr(self, '_closed', False):
            return
        self._closed = True
        for source in self._sources:
            source.readers.retire()
        self._sources.clear()
        self.session_db.close()
        self.conn.close()

    def publish(self, sid, *, inputs=None):
        """Real producer collect/reduce/store, synchronously, without a background worker."""
        from hermes_session_state_store import SessionStateStore
        from hermes_cli import kanban_session_activity as ksa
        from hermes_session_state_requests import register_request_provider
        dispose = register_request_provider('repair-fixture', lambda context: [])
        ksa._reset_cache_for_tests()
        store = SessionStateStore(self.session_db, home=self.home, clock=lambda: self.now,
                                 collect=inputs)
        try:
            return store.recompute(sid)
        finally:
            store.stop()
            dispose()
            ksa._reset_cache_for_tests()

    def scan(self, now=None, rules=None):
        if hasattr(self, 'before_scan'):
            self.before_scan()
        self.last_sources = self.sources(now)
        return self.scan_mod.scan(self.last_sources, rules=rules)

    def findings(self, rule=None, card=None, **kw):
        out = self.scan(**kw)['findings']
        return [f for f in out if (rule is None or f['id'] == rule) and (card is None or f['card'] == card)]
