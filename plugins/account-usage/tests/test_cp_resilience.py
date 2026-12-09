import importlib.util
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_selection(name='cp_resilience_selection'):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'selection.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeCPCursor:
    def __init__(self, rows=None, rowcount=0):
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeCPConn:
    """Minimal CPPostgresConnection stand-in that tracks begin/exec/commit."""

    def __init__(self, execute_fn, commit_fn=None):
        self._execute_fn = execute_fn
        self._commit_fn = commit_fn or (lambda: None)
        self.row_factory = None
        self.begins = 0
        self.commits = 0
        self.closed = False

    def execute(self, sql, params=()):
        if sql.strip().upper().startswith('BEGIN'):
            self.begins += 1
            return _FakeCPCursor()
        return self._execute_fn(sql, params)

    def commit(self):
        self.commits += 1
        self._commit_fn()

    def close(self):
        self.closed = True


def test_cp_init_caches_verified_path_and_skips_ddl_transactions(tmp_path):
    sel = _load_selection('cp_resilience_init')
    path = tmp_path / 'account_usage_selection.sqlite3'
    calls = []

    def make_conn(*_args, **_kwargs):
        def exec_fn(sql, params):
            calls.append(sql)
            return _FakeCPCursor([(1,)])
        return _FakeCPConn(exec_fn)

    with patch.object(sel._storage, 'open_store', side_effect=make_conn):
        sel.PendingStore(path)
        sel.PendingStore(path)
        sel.PendingStore(path)

    assert calls == ['SELECT 1 FROM selection LIMIT 1']


def test_consume_or_invalidate_empty_fast_path_opens_no_transaction(tmp_path):
    sel = _load_selection('cp_resilience_fast_path')
    path = tmp_path / 'account_usage_selection.sqlite3'
    conns = []

    def make_conn(*_args, **_kwargs):
        def exec_fn(sql, params):
            if 'SELECT 1 FROM selection LIMIT 1' in sql:
                return _FakeCPCursor([(1,)])
            return _FakeCPCursor([])
        c = _FakeCPConn(exec_fn)
        conns.append(c)
        return c

    with patch.object(sel._storage, 'open_store', side_effect=make_conn):
        store = sel.PendingStore(path)
        status, row = store.consume_or_invalidate(('default', '["r","c"]', 'anthropic'), model='claude-opus-5-5')

    assert (status, row) == ('empty', None)
    assert all(c.begins == 0 and c.commits == 0 for c in conns)


def test_consume_or_invalidate_retries_transaction_not_found_and_succeeds(tmp_path):
    sel = _load_selection('cp_resilience_tx_404')
    path = tmp_path / 'account_usage_selection.sqlite3'
    sel._ensured_cp_paths.add(str(path.resolve()))
    attempts = {'n': 0}

    def make_conn(*_args, **_kwargs):
        attempts['n'] += 1
        attempt = attempts['n']

        def exec_fn(sql, params):
            if "SELECT 1 FROM selection WHERE profile=? AND session=? AND state='pending'" in sql:
                if attempt == 1:
                    raise sqlite3.OperationalError('transaction_not_found')
                return _FakeCPCursor([(1,)])
            if sql.startswith('UPDATE selection SET state='):
                if attempt == 2:
                    raise sqlite3.OperationalError('transaction_not_found')
                return _FakeCPCursor([], rowcount=0)
            if sql.startswith('SELECT revision, model, account_id, state'):
                return _FakeCPCursor([{
                    'revision': 1, 'model': 'claude-opus-5-5',
                    'account_id': 'acct-1', 'state': 'pending',
                }])
            if sql.startswith('INSERT OR REPLACE'):
                return _FakeCPCursor([], rowcount=1)
            raise AssertionError(f'unexpected sql: {sql}')

        return _FakeCPConn(exec_fn)

    with patch.object(sel, '_TRANSIENT_RETRY_DELAYS', (0, 0, 0)), \
            patch.object(sel._storage, 'open_store', side_effect=make_conn):
        store = sel.PendingStore(path)
        status, row = store.consume_or_invalidate(('default', '["r","c"]', 'anthropic'), model='claude-opus-5-5')

    assert status == 'consumed'
    assert row['account_id'] == 'acct-1'
    assert attempts['n'] == 3


def test_commit_retries_transaction_not_found_but_not_ambiguous_disconnect(tmp_path):
    sel = _load_selection('cp_resilience_commit')
    path = tmp_path / 'account_usage_selection.sqlite3'
    sel._ensured_cp_paths.add(str(path.resolve()))

    # Case 1: transaction_not_found on commit -> safe to retry
    attempts = {'n': 0}

    def make_conn_tx_lost(*_args, **_kwargs):
        attempts['n'] += 1
        attempt = attempts['n']

        def exec_fn(sql, params):
            if sql.startswith('SELECT revision, model'):
                return _FakeCPCursor([{
                    'revision': 1, 'model': 'claude-opus-5-5',
                    'account_id': 'acct-1', 'state': 'pending',
                }])
            return _FakeCPCursor([], rowcount=1)

        def commit_fn():
            if attempt == 1:
                raise sqlite3.OperationalError('transaction_not_found')

        return _FakeCPConn(exec_fn, commit_fn=commit_fn)

    with patch.object(sel, '_TRANSIENT_RETRY_DELAYS', (0, 0)), \
            patch.object(sel._storage, 'open_store', side_effect=make_conn_tx_lost):
        row = sel.PendingStore(path).consume(('default', '["r","c"]', 'anthropic'), model='claude-opus-5-5')
    assert row['account_id'] == 'acct-1'
    assert attempts['n'] == 2

    # Case 2: ambiguous connection reset on commit -> must NOT replay one-shot write
    ambiguous_attempts = {'n': 0}

    def make_conn_ambiguous(*_args, **_kwargs):
        ambiguous_attempts['n'] += 1

        def exec_fn(sql, params):
            if sql.startswith('SELECT revision, model'):
                return _FakeCPCursor([{
                    'revision': 1, 'model': 'claude-opus-5-5',
                    'account_id': 'acct-1', 'state': 'pending',
                }])
            return _FakeCPCursor([], rowcount=1)

        def commit_fn():
            raise sqlite3.OperationalError('Remote end closed connection without response')

        return _FakeCPConn(exec_fn, commit_fn=commit_fn)

    with patch.object(sel, '_TRANSIENT_RETRY_DELAYS', (0, 0)), \
            patch.object(sel._storage, 'open_store', side_effect=make_conn_ambiguous):
        with pytest.raises(sqlite3.OperationalError, match='Remote end closed'):
            sel.PendingStore(path).consume(('default', '["r","c"]', 'anthropic'), model='claude-opus-5-5')
    assert ambiguous_attempts['n'] == 1


def test_permanent_cp_errors_fail_fast_without_retry(tmp_path):
    sel = _load_selection('cp_resilience_permanent')
    path = tmp_path / 'account_usage_selection.sqlite3'
    sel._ensured_cp_paths.add(str(path.resolve()))
    attempts = {'n': 0}

    def make_conn(*_args, **_kwargs):
        attempts['n'] += 1
        raise sqlite3.OperationalError('Aurora primary selected but CP token is missing')

    with patch.object(sel, '_TRANSIENT_RETRY_DELAYS', (0, 0, 0)), \
            patch.object(sel._storage, 'open_store', side_effect=make_conn):
        with pytest.raises(sqlite3.OperationalError, match='CP token is missing'):
            sel.PendingStore(path).has_pending('default')
    assert attempts['n'] == 1


def test_consume_or_invalidate_invalidates_mismatched_route_atomically(tmp_path, monkeypatch, cp_store):
    sel = _load_selection('cp_resilience_invalidate')
    cp = cp_store
    monkeypatch.setattr(sel._storage, 'open_store', cp.open_store)
    store = sel.PendingStore(tmp_path / 'account_usage_selection.sqlite3')
    key = ('default', '["r","c"]', 'anthropic')
    store.replace(key, expected_revision=0, model='old-model', account_id='acct-1')
    status, row = store.consume_or_invalidate(key, model='new-model')
    assert (status, row) == ('invalidated', None)
    assert store.read(key)['state'] == 'rejected'
    assert store.read(key)['revision'] == 2


def test_continuation_chains_retries_transient_cp_blip(tmp_path, monkeypatch):
    from types import ModuleType
    sel = _load_selection('cp_resilience_chains')
    calls = {'n': 0}

    def fake_get_session(sid, profile_name=None):
        calls['n'] += 1
        if calls['n'] == 1:
            raise ConnectionResetError('Connection reset by peer')
        return {'id': sid, 'parent_session_id': None, 'model_config': {}}

    fake_cp = ModuleType('hermes_cli.aurora_sessions')
    fake_cp.is_aurora_primary_enabled = Mock(return_value=True)
    fake_cp.profile_name_for_state_path = Mock(return_value='default')
    fake_cp.get_session = Mock(side_effect=fake_get_session)
    fake_cp.list_child_sessions = Mock(return_value=[])

    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', fake_cp)
    try:
        import hermes_cli
        monkeypatch.setattr(hermes_cli, 'aurora_sessions', fake_cp, raising=False)
    except ImportError:
        fake_pkg = ModuleType('hermes_cli')
        fake_pkg.aurora_sessions = fake_cp
        monkeypatch.setitem(sys.modules, 'hermes_cli', fake_pkg)

    with patch.object(sel, '_TRANSIENT_RETRY_DELAYS', (0, 0)):
        assert sel._continuation_chains(tmp_path, ['sess-1']) == {'sess-1': ['sess-1']}
    assert calls['n'] == 2
