"""Shared test setup: a temp HERMES_HOME with one board built by core's kanban_db, and a scanner over it."""
import importlib.util
import sys
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def fixtures():
    return load('_sr_fixtures', PLUGIN / 'tests' / 'fixtures' / 'patterns.py')


def current_wire_scan(rows, details, rules, *, now, owners=('owned',)):
    """Explicit current CP fixtures; never translate legacy SQLite rows.

    Inventory and detail objects are independent so changing one crosses the
    real acquisition equality fence. The actual core authenticated client is
    exercised through the disposable GET-only server.
    """
    import copy
    from test_canonical_sources import C, wire
    scan = load('_sr_current_wire_scan', PLUGIN / 'scan.py')
    before = copy.deepcopy((rows, details))
    with wire(copy.deepcopy(rows), details=copy.deepcopy(details)) as (client, requests):
        with C.CanonicalSources(set(owners), client=client, clock=lambda: now) as source:
            result = scan.current_scan(source=source, rules=rules, now=now)
        assert all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)
    assert (rows, details) == before
    return result


class Env:
    """One test's world: board (writable, the test's own), state.db, and `scan()` with the real readers."""

    def __init__(self, tmp_path, monkeypatch, *, max_in_progress=4):
        monkeypatch.setenv('HERMES_HOME', str(tmp_path))
        monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
        monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
        monkeypatch.delenv('HERMES_KANBAN_BOARD', raising=False)
        (tmp_path / 'config.yaml').write_text(
            f'kanban:\n  max_in_progress: {max_in_progress}\n'
            f'  sync:\n    key_file: {tmp_path / "missing-gateway.key"}\n')
        from hermes_cli.kanban_db_connect import connect
        self.home = tmp_path
        self.path = tmp_path / 'kanban.db'
        self.conn = connect(self.path)
        self.state = fixtures().state_db(tmp_path / 'state.db')
        self.now = time.time()
        self.scan_mod = load('_sr_scan', PLUGIN / 'scan.py')
        # Ordinary pattern fixtures have no outcome-audit CLI or production chat runtime.
        monkeypatch.setattr(self.scan_mod.Sources, 'outcome_rows', lambda self: [])
        self.monkeypatch = monkeypatch

    def sources(self, now=None):
        api, _ = self.scan_mod.load_panel()
        readers = api.CoreReaders(state_db=self.home / 'state.db')
        self.monkeypatch.setattr(readers, 'boards', lambda: [('default', self.path)])
        return self.scan_mod.Sources(readers, now=self.now if now is None else now)

    def scan(self, now=None, rules=None):
        self.last_sources = self.sources(now)
        return self.scan_mod.scan(self.last_sources, rules=rules)

    def findings(self, rule=None, card=None, **kw):
        out = self.scan(**kw)['findings']
        return [f for f in out if (rule is None or f['id'] == rule) and (card is None or f['card'] == card)]
