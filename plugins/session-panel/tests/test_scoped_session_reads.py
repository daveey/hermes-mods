"""Actual typed reader custody, not a stand-in Persistence implementation."""
import sqlite3
import pytest
from test_core_readers import api, seed_sessions


def test_decisions_read_membership_not_retired_or_unrequested_scalar_columns(api, tmp_path, monkeypatch):
    seed_sessions(tmp_path, {'chat': None, 'other': None})
    # Instrument the actual backend connection owner; production imports only assembly.
    from persistence.sqlite._holder import StoreHolder
    original = StoreHolder._connect_read_only
    opened, reads = [], []
    def connect(holder, timeout):
        conn = original(holder, timeout)
        opened.append(conn)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("UPDATE sessions SET title='forbidden'")
        def authorize(action, table, column, *rest):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
                if table == 'sessions' and column in ('system_prompt', 'system_prompt_hash', 'model', 'title', 'outcome_json'):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn
    monkeypatch.setattr(StoreHolder, '_connect_read_only', connect)
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    calls = []
    def asks(scopes):
        calls.append(scopes)
        assert opened
        for conn in opened:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute('SELECT 1')
        return {s: [] for s in scopes}
    monkeypatch.setattr(reader, '_aurora_requests_many', asks)
    result = reader.decision_inputs_many({'chat': ['chat'], 'deleted': ['deleted']})
    assert result == {'chat': {'outcome_json': None, 'requests': []},
                      'deleted': {'outcome_json': None, 'requests': []}}
    assert calls == [{'chat': ['chat']}]
    assert ('sessions', 'id') in reads
    assert all(column != 'outcome_json' for _, column in reads)
    reader.release()


def test_parent_cycle_is_bounded_on_real_typed_reader(api, tmp_path):
    seed_sessions(tmp_path, {'A': None, 'B': 'A'})
    # Corruption injection, not a supposedly cycle-producing normal domain write.
    with sqlite3.connect(tmp_path / 'state.db') as conn:
        conn.execute("UPDATE sessions SET parent_session_id='B' WHERE id='A'")
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    assert reader.lineage('A') == ['A', 'B']
    reader.release()
