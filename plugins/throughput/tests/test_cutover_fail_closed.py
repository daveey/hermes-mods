"""Live B5 paths cannot reopen SQLite after the Aurora cutover."""
import sqlite3

import pytest

from throughput_under_test import pg_bridge
from throughput_under_test.store import _aurora_throughput_config


@pytest.mark.parametrize('relative,feature', [
    ('cache/throughput/value.sqlite', 'HERMES_AURORA_VALUE'),
])
@pytest.mark.parametrize('enabled', ['0', 'unset'])
def test_live_auxiliary_never_selects_sqlite(tmp_path, monkeypatch, relative, feature, enabled):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in (feature, 'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES'):
        monkeypatch.delenv(key, raising=False)
    if enabled == '0':
        monkeypatch.setenv(feature, enabled)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    # Either a CP configuration or a fail-closed exception is acceptable;
    # None would tell the caller to use its legacy SQLite implementation.
    try:
        cfg = pg_bridge.config(tmp_path / relative, relative, feature)
    except RuntimeError:
        return
    assert cfg is not None


def test_live_value_cannot_open_sqlite_with_legacy_flags_disabled(tmp_path, monkeypatch):
    from throughput_under_test.value_store import ValueStore
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_VALUE', '0')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    def forbidden(*args, **kwargs):
        pytest.fail('live path reached sqlite3.connect')
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    path = tmp_path / 'cache/throughput/value.sqlite'
    with pytest.raises(RuntimeError):
        ValueStore(path)
    assert not path.exists()


def test_series_profile_namespace_when_profile_home_is_selected(tmp_path, monkeypatch):
    home = tmp_path / 'profiles' / 'example'
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    monkeypatch.delenv('HERMES_AURORA_STORE_NAMESPACE', raising=False)
    assert _aurora_throughput_config(home / 'cache/throughput/series.sqlite') == (
        'http://127.0.0.1:1', 'fixture', 'profile:example')


@pytest.mark.parametrize('enabled', ['0', 'unset'])
def test_live_series_never_selects_sqlite(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_THROUGHPUT', 'HERMES_AURORA_PRIMARY',
                'HERMES_AURORA_STORES', 'HERMES_AURORA_KANBAN', 'HERMES_AURORA_STORES_FORCE'):
        monkeypatch.delenv(key, raising=False)
    if enabled == '0':
        monkeypatch.setenv('HERMES_AURORA_THROUGHPUT', enabled)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    try:
        cfg = _aurora_throughput_config(tmp_path / 'cache/throughput/series.sqlite')
    except RuntimeError:
        return
    assert cfg is not None


def test_pg_bridge_retries_transient_begin_and_readonly_exec(monkeypatch):
    import http.client
    import io
    import json
    import urllib.error
    import urllib.request
    from throughput_under_test import pg_bridge

    monkeypatch.setattr(pg_bridge, '_TRANSIENT_RETRY_DELAYS', (0.0, 0.0, 0.0))

    class _Resp:
        def __init__(self, body):
            self._body = json.dumps(body).encode('utf-8')
        def read(self):
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    seen = []

    def fake_urlopen(req, timeout=30):
        seen.append((req.full_url, json.loads(req.data)))
        return _Resp({'results': [{'columns': [], 'rows': [], 'rowcount': 1}] * 2})

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    conn = pg_bridge.CPPostgresConnection('http://127.0.0.1:8780', 'tok', schema='throughput_value')
    with conn:
        conn.begin()
        first = conn.execute('INSERT INTO t VALUES (?)', (1,))
        conn.execute('UPDATE t SET a=?', (2,))
        assert seen == []  # nothing is sent (and no server tx exists) until the with-body exits
    assert len(seen) == 1 and seen[0][0].endswith('/pg-schema/throughput_value/exec')
    assert [st['sql'] for st in seen[0][1]['statements']] == ['INSERT INTO t VALUES (?)', 'UPDATE t SET a=?']
    assert first.rowcount == 1
    assert not any('/tx/' in u for u, _ in seen)

    # A rolled-back with-body sends nothing.
    seen.clear()
    with pytest.raises(ValueError):
        with conn:
            conn.begin()
            conn.execute('INSERT INTO t VALUES (?)', (3,))
            raise ValueError('boom')
    assert seen == []

    # The buffered batch is never replayed on a disconnect.
    calls = []

    def fail_once(req, timeout=30):
        calls.append(req.full_url)
        raise http.client.RemoteDisconnected('mid-batch disconnect')

    monkeypatch.setattr(urllib.request, 'urlopen', fail_once)
    with pytest.raises(RuntimeError):
        with conn:
            conn.begin()
            conn.execute('INSERT INTO t VALUES (?)', (4,))
    assert len(calls) == 1

    # Single-shot read-only exec DOES retry on transient 502/RemoteDisconnected.
    ro_outcomes = [
        http.client.RemoteDisconnected('CP restarting'),
        _Resp({'results': [{'columns': ['ok'], 'rows': [[1]], 'rowcount': 1}]}),
    ]
    ro_calls = []

    def fake_ro(req, timeout=30):
        ro_calls.append(req.full_url)
        nxt = ro_outcomes.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(urllib.request, 'urlopen', fake_ro)
    ro_conn = pg_bridge.CPPostgresConnection('http://127.0.0.1:8780', 'tok', schema='throughput_value', read_only=True)
    row = ro_conn.execute('SELECT 1').fetchone()
    assert row[0] == 1
    assert len(ro_calls) == 2
