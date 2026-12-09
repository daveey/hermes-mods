from plugins.runners import fleet


def test_aurora_events_do_not_require_or_open_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    from plugins.runners.pg_client import _load_helper_vars
    class Cursor:
        def fetchall(self):
            return [(10., 'fixture', 'i-fixture', 'ready', 'fixture')]
    class Connection:
        def execute(self, *args): return Cursor()
        def close(self): pass
    monkeypatch.setattr(fleet, '_scaler_pg', lambda path: Connection(), raising=False)
    import sqlite3
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: (_ for _ in ()).throw(AssertionError('SQLite opened')))
    assert fleet.worker_events(tmp_path / 'state/worker-scaler.db', 0, 20) == [dict(at=10.,worker='fixture',instance='i-fixture',kind='ready',reason='fixture')]
