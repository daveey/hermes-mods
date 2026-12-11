import importlib.util
from pathlib import Path
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "mods_db_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]


import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('_inbox_observation_bridge', HERE / 'pg_bridge.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def test_observation_is_explicit_and_does_not_enter_transactions(monkeypatch):
    calls = []
    def post(self, path, payload):
        calls.append((path, payload))
        return {'results': [{'columns': ['version'], 'rows': [[7]], 'rowcount': 1}]}
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', post)
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'namespace-a')
    assert conn.observed_version() == 7
    assert calls[0] == ('/v1/stores/pg-schema/inbox/observe', {'namespace': 'namespace-a'})
    assert not conn.in_transaction
    conn._tx_id = 'fixture'
    with pytest.raises(storage.ProgrammingError):
        conn.observed_version()
    assert len(calls) == 1


@pytest.mark.parametrize('status', [404, 401, 403, 503])
def test_observation_falls_back_only_for_old_route(monkeypatch, status):
    calls = []
    def post(self, path, payload):
        calls.append(path)
        if path.endswith('/observe'):
            error = storage.OperationalError('fixture')
            error.http_status = status
            raise error
        return {'results': [{'columns': ['version'], 'rows': [[8]], 'rowcount': 1}]}
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', post)
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'namespace-a')
    if status == 404:
        assert conn.observed_version() == 8
        assert len(calls) == 2 and calls[-1].endswith('/exec')
    else:
        with pytest.raises(storage.OperationalError):
            conn.observed_version()
        assert len(calls) == 1


@pytest.mark.parametrize('value', [True, -1, None, '7'])
def test_malformed_watermark_is_not_a_cached_success(monkeypatch, value):
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', lambda *args: {
        'results': [{'columns': ['version'], 'rows': [[value]], 'rowcount': 1}]})
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'namespace-a')
    with pytest.raises(storage.OperationalError, match='invalid Inbox'):
        conn.observed_version()


def test_background_has_no_cp_reads_and_postwrite_push_is_immediate(monkeypatch):
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location('_pg_observation_dashboard', HERE / 'dashboard/plugin_api.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    pushed = []
    monkeypatch.setattr(api, '_signature', lambda *args, **kwargs: pytest.fail('redundant watermark read'))
    watch = api._Watch(emit=pushed.append)
    watch.stream = SimpleNamespace()  # check dispatches by transport, never health
    assert watch.check(settle=True) is False
    assert pushed == []
    assert watch.check() is True
    assert pushed == [{'feed': api.FEED_ID, 'seq': 1}]
