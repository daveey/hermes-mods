"""Sidebar waiting pass cost: one pass reuses its reads (one state.db connection, one read-only SessionDB, one
compression-tip lookup per chat) and proves exactly what per-proof opens proved."""
import contextlib
import sqlite3
import sys
import types

import pytest
from test_closeout import plugin, core

pytest.importorskip('persistence_assembly')
from store_fixture import create_store


@pytest.fixture
def world(tmp_path, monkeypatch):
    """state.db with a compressed chat (root -> tip) whose tip answered t_acked's notice; counts every open."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    create_store(tmp_path, ('plain',), compressed=True)
    with sqlite3.connect(tmp_path / 'state.db') as conn:
        cols = {r[1] for r in conn.execute('PRAGMA table_info(messages)')}
        assert {'display_kind', 'finish_reason', 'tool_calls', 'active'} <= cols
        for sid, role, text, at, finish in (
                ('tip', 'user', '✔ [default] @default Kanban t_acked done — local', 101, None),
                ('tip', 'assistant', 'Result checked.', 102, 'stop')):
            conn.execute('INSERT INTO messages (session_id, role, content, timestamp, finish_reason, active) '
                         'VALUES (?,?,?,?,?,1)', (sid, role, text, at, finish))
    monkeypatch.setattr(plugin, 'state_dbs', lambda: [tmp_path / 'state.db'])

    assembly = pytest.importorskip('persistence_assembly')
    real_reader, real_connect = assembly.open_persistence_reader, core.ro_connect
    opens = {'sessiondb': [], 'connect': 0}

    @contextlib.contextmanager
    def tracked_reader(*args, **kwargs):
        record = types.SimpleNamespace(read_only=True, closed=False)
        opens['sessiondb'].append(record)
        try:
            with real_reader(*args, **kwargs) as store:
                yield store
        finally:
            record.closed = True

    def connect(path, *a, **kw):
        opens['connect'] += 1
        return real_connect(path, *a, **kw)

    monkeypatch.setattr(assembly, 'open_persistence_reader', tracked_reader)
    monkeypatch.setattr(core, 'ro_connect', connect)
    return opens


# (sid, tid): proofs a pass asks, with repeats, as pending_closeouts does across rows.
PROOFS = [('root', 't_acked'), ('root', 't_other'), ('plain', 't_acked'), ('root', 't_acked'),
          ('plain', 't_other'), ('root', 't_third')]


def _prove():
    return [plugin.session_proof(sid, tid, {'completed_at': 100}) for sid, tid in PROOFS]


def test_a_pass_proves_the_same_with_one_open_of_each(world):
    alone = _prove()
    assert alone == [True, False, False, True, False, False]
    assert world['connect'] == len(PROOFS) and len(world['sessiondb']) == len(PROOFS)  # one of each per proof
    world['connect'], world['sessiondb'][:] = 0, []
    with plugin._proof_pass():
        in_pass = _prove()
        with plugin._proof_pass():  # nested: the outer pass's reads
            assert plugin.session_proof('root', 't_acked', {'completed_at': 100})
    assert in_pass == alone
    assert world['connect'] == 1
    assert [(d.read_only, d.closed) for d in world['sessiondb']] == [(True, True)]
    assert plugin._pass_local.res is None


def test_the_waiting_source_runs_its_pass_inside_one_proof_pass(world, tmp_path, monkeypatch):
    led = core.Ledger(tmp_path / 'ledger.db')
    seen = []

    def pending(ledger, read, proof=None, **_incremental):
        seen.append(plugin._pass_local.res is not None)
        return {sid: [tid] for sid, tid in PROOFS if proof(sid, tid, {'completed_at': 100})}

    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(core, 'pending_closeouts', pending)
    monkeypatch.delenv('CHAT_CLOSEOUT_OFF', raising=False)
    monkeypatch.delitem(plugin._state, 'waiting_cache', raising=False)
    assert plugin.waiting_source() == {'root': ['t_acked']}
    assert seen == [True] and world['connect'] == 1 and len(world['sessiondb']) == 1
    assert world['sessiondb'][0].closed and plugin._pass_local.res is None
