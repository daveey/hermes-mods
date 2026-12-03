"""Declared waiting-source inputs and incremental ``pending_closeouts`` (WAITING-INPUTS.md; design t_01a1d563 row C).

RED tests (card C): an ack landing in a transcript clears the waiting row; a batch card changing re-reconciles only
that row; unchanged inputs recompute nothing (and the host pass skips). Real core (``HERMES_CORE_SOURCE``), real
state.db (``hermes_state.SessionDB``), real ledger and board files.
"""
import json
import sqlite3
import sys

import pytest
from test_closeout import plugin, core

hermes_state = pytest.importorskip('hermes_state')


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Chats c1, c2, c3 on one local board: t_1, t_2 done (no close-out yet), t_3 running. Counts the work a pass does."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.delenv('CHAT_CLOSEOUT_OFF', raising=False)
    from persistence import SessionId
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope

    with open_persistence(profile_scope(home=tmp_path)) as store:
        for sid in ('c1', 'c2', 'c3', 'other'):
            store.sessions.create(NewSession(SessionId(sid), source='cli'))
    board = tmp_path / 'kanban.db'
    with sqlite3.connect(board) as conn:
        conn.execute('CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, block_kind TEXT, completed_at REAL)')
        conn.executemany('INSERT INTO tasks VALUES (?,?,?,?,?)', [
            ('t_1', 'one', 'done', None, 100.0), ('t_2', 'two', 'done', None, 100.0),
            ('t_3', 'three', 'running', None, None)])
    led = core.Ledger(tmp_path / 'ledger.db')
    led.write('c1', batch=['default/t_1'], open=[])
    led.write('c2', batch=['default/t_2'], open=[])
    led.write('c3', batch=['default/t_3'], open=['default/t_3'])
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(plugin, 'board_paths', lambda: [board])
    monkeypatch.setattr(plugin, 'state_dbs', lambda: [tmp_path / 'state.db'])
    monkeypatch.setattr(plugin, 'remote_cards', lambda: [])
    plugin._wi_reset()
    work = {'reconcile_done': [], 'read_cards': 0}
    real_done, real_read = core.reconcile_done, plugin.read_cards

    def reconcile_done(row, cards, proof=None):
        work['reconcile_done'].append(row['session_id'])
        return real_done(row, cards, proof)

    def read_cards(*a, **kw):
        work['read_cards'] += 1
        return real_read(*a, **kw)

    monkeypatch.setattr(core, 'reconcile_done', reconcile_done)
    monkeypatch.setattr(plugin, 'read_cards', read_cards)
    yield {'board': board, 'state': tmp_path / 'state.db', 'work': work, 'led': led}
    plugin._wi_reset()


def poll():
    """One sidebar poll past the 3 s answer cache."""
    plugin._state.pop('waiting_cache', None)
    return plugin.waiting_source()


def reset(work):
    work['reconcile_done'].clear()
    work['read_cards'] = 0


def test_interleaved_scope_memos_skip_card_reads(world, monkeypatch):
    scope = ['a']
    monkeypatch.setattr(plugin, '_waiting_scope', lambda: ('example', scope[0]))
    for name in ('a', 'b'):
        scope[0] = name
        plugin.waiting_inputs()
        assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    for name in ('a', 'b'):
        scope[0] = name
        plugin.waiting_inputs()
        assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert world['work'] == {'reconcile_done': [], 'read_cards': 0}


def test_other_scope_does_not_adopt_three_second_answer(world, monkeypatch):
    scope = ['a']
    monkeypatch.setattr(plugin, '_waiting_scope', lambda: ('example', scope[0]))
    plugin.waiting_inputs()
    assert plugin.waiting_source() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    with sqlite3.connect(world['board']) as conn:
        conn.execute("UPDATE tasks SET status = 'running' WHERE id = 't_2'")
    scope[0] = 'b'
    plugin._inputs_local.hit = None
    assert plugin.waiting_source() == {'c1': ['default/t_1']}


def test_scope_switch_discards_same_thread_inputs(world, monkeypatch):
    scope = ['a']
    monkeypatch.setattr(plugin, '_waiting_scope', lambda: ('example', scope[0]))
    plugin.waiting_inputs()
    scope[0] = 'b'
    hit = plugin._own_inputs_hit(pop=True)
    assert hit is None


def test_waiting_partitions_are_bounded_lru_and_reset(world, monkeypatch):
    scope = ['0']
    monkeypatch.setattr(plugin, '_waiting_scope', lambda: ('example', scope[0]))
    for index in range(33):
        scope[0] = str(index)
        plugin.waiting_inputs()
        plugin.waiting_source()
    for name in ('waiting_cache', 'waiting_memo', 'waiting_rows'):
        assert len(plugin._state[name]) == 32
        assert ('example', '0') not in plugin._state[name]
    scope[0] = '1'
    plugin.waiting_inputs()
    plugin.waiting_source()
    scope[0] = '33'
    plugin.waiting_inputs()
    plugin.waiting_source()
    for name in ('waiting_cache', 'waiting_memo', 'waiting_rows'):
        assert ('example', '1') in plugin._state[name]
        assert ('example', '2') not in plugin._state[name]
    plugin._wi_reset()
    assert all(name not in plugin._state for name in ('waiting_cache', 'waiting_memo', 'waiting_rows'))


def test_inputs_are_declared_and_portable(world):
    key = plugin.waiting_inputs()
    assert plugin.waiting_inputs() == key
    json.dumps(key)  # plain JSON: another process can compare it


def test_unchanged_inputs_recompute_nothing(world):
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert sorted(world['work']['reconcile_done']) == ['c1', 'c2', 'c3']
    reset(world['work'])
    for _ in range(3):
        assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert world['work'] == {'reconcile_done': [], 'read_cards': 0}


def test_an_ack_landing_in_the_transcript_clears_the_waiting_row(world):
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    key = plugin.waiting_inputs()
    reset(world['work'])
    with sqlite3.connect(world['state']) as conn:
        for role, text, at, finish in (('user', '✔ [default] @default Kanban t_1 done — local', 101, None),
                                       ('assistant', 'Result checked.', 102, 'stop')):
            conn.execute('INSERT INTO messages (session_id, role, content, timestamp, finish_reason, active) '
                         'VALUES (?,?,?,?,?,1)', ('c1', role, text, at, finish))
    assert plugin.waiting_inputs() != key  # the lineage watermark moved
    assert poll() == {'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == ['c1']  # only the chat whose transcript moved


def test_a_batch_card_changing_re_reconciles_only_that_row(world):
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    with sqlite3.connect(world['board']) as conn:
        conn.execute("UPDATE tasks SET status = 'running', completed_at = NULL WHERE id = 't_2'")
    assert poll() == {'c1': ['default/t_1']}
    assert world['work']['reconcile_done'] == ['c2']


def test_another_chats_transcript_moving_recomputes_nothing_else(world):
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    with sqlite3.connect(world['state']) as conn:
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                     "VALUES ('c3', 'user', 'hello', 200, 1)")
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == ['c3']


def test_a_ledger_write_re_reconciles_only_that_row(world):
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    world['led'].write('c1', batch=[], open=[])
    assert poll() == {'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == []  # c1 left the pending rows; c2 and c3 unchanged


def test_a_waker_bookkeeping_write_recomputes_nothing(world):
    """The waker's claims and retries are no settlement input (``core.SETTLE_ROW_FIELDS``)."""
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    key = plugin.waiting_inputs()
    reset(world['work'])
    world['led'].write('c1', failure_since=50.0, retry_after=999.0)
    assert plugin.waiting_inputs() == key
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == []


def test_host_pass_skips_quiet_rows_and_whole_passes(world, monkeypatch):
    """A working batch is quiet: the next host pass with the same inputs does not judge it again. A card that
    settles re-judges only its own row."""
    world['led'].write('c1', batch=[], open=[])
    world['led'].write('c2', batch=[], open=[])
    woken = []
    wake = lambda sid, *a, **k: woken.append(sid) or 'busy'  # noqa: E731
    monkeypatch.setattr(plugin, '_unseen_counts', lambda: {})
    plugin.wake_tick(wake=wake, last_user=lambda _: 0)
    assert world['work']['reconcile_done'] == ['c3'] and woken == []
    assert plugin._state.get('host_memo') is not None
    reset(world['work'])
    plugin.wake_tick(wake=wake, last_user=lambda _: 0)
    assert world['work'] == {'reconcile_done': [], 'read_cards': 0}  # whole pass skipped
    with sqlite3.connect(world['board']) as conn:
        conn.execute("UPDATE tasks SET status = 'done', completed_at = 300 WHERE id = 't_3'")
    plugin.wake_tick(wake=wake, last_user=lambda _: 0)
    assert world['work']['reconcile_done'] == ['c3'] and woken == ['c3']
    assert plugin._state.get('host_memo') is None  # a row acted: no whole-pass skip next time


def test_a_chat_outside_the_ledger_does_not_move_the_key(world):
    """R11: the watermark is per waiting lineage. A write elsewhere in state.db (the global stat moves) is no input."""
    key = plugin.waiting_inputs()
    with sqlite3.connect(world['state']) as conn:
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                     "VALUES ('other', 'user', 'hello', 200, 1)")
    assert plugin.waiting_inputs() == key


# ---- review t_01a1d6d33d3cb0d4: inputs settlement reads that the keys must also cover ---------------------------
def _notice(state, sid, ts):
    with sqlite3.connect(state) as conn:
        for role, text, at, finish in (('user', '✔ [default] @default Kanban t_1 done — local', ts, None),
                                       ('assistant', 'Result checked.', ts + 1, 'stop')):
            conn.execute('INSERT INTO messages (session_id, role, content, timestamp, finish_reason, active) '
                         'VALUES (?,?,?,?,?,1)', (sid, role, text, at, finish))


def test_a_timestamp_repair_that_proves_an_ack_clears_the_waiting_row(world):
    """No trigger covers ``messages.timestamp``: the watermark carries the active rows' timestamp sum, as core
    ``transcript_key`` does, so a repair that moves the notice past ``completed_at`` re-proves the chat."""
    _notice(world['state'], 'c1', 50)  # before completed_at=100: no proof yet
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    key = plugin.waiting_inputs()
    reset(world['work'])
    with sqlite3.connect(world['state']) as conn:
        conn.execute("UPDATE messages SET timestamp = timestamp + 100 WHERE session_id = 'c1'")
    assert plugin.waiting_inputs() != key
    assert poll() == {'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == ['c1']


def test_an_active_flip_below_the_max_moves_the_key(world):
    _notice(world['state'], 'c1', 50)
    with sqlite3.connect(world['state']) as conn:
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                     "VALUES ('c1', 'user', 'later', 60, 1)")
    key = plugin.waiting_inputs()
    with sqlite3.connect(world['state']) as conn:
        first = conn.execute("SELECT MIN(id) FROM messages WHERE session_id = 'c1'").fetchone()[0]
        conn.execute('UPDATE messages SET active = 0 WHERE id = ?', (first,))
    assert plugin.waiting_inputs() != key


def test_a_state_db_that_cannot_vouch_for_rewrites_gives_no_key(world):
    """Without core's transcript-revision triggers an in-place rewrite moves nothing: no key (no adoption, no
    per-row reuse), like ``transcript_key`` returning None."""
    with sqlite3.connect(world['state']) as conn:
        conn.execute('DROP TRIGGER messages_transcript_revision_update')
    with pytest.raises(Exception):
        plugin.waiting_inputs()
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert sorted(world['work']['reconcile_done']) == ['c1', 'c2', 'c3']  # a full pass every time


def test_a_floor_rollover_re_reconciles_every_row(world, monkeypatch):
    """The 10-minute floor reaches the per-row answers, not only the whole-pass memo."""
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    reset(world['work'])
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert world['work']['reconcile_done'] == []
    monkeypatch.setattr(plugin.wi, 'FLOOR_S', 1e-9)  # every call a new floor bucket
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    assert sorted(world['work']['reconcile_done']) == ['c1', 'c2', 'c3']


def test_a_fresh_fingerprint_is_never_answered_from_the_older_cache(world):
    """Core takes a fingerprint, then runs the source on the same thread: inputs that moved since the 3 s answer
    cache was filled are answered now, not under the newer key with the older answer."""
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    _notice(world['state'], 'c1', 101)
    plugin.waiting_inputs()
    assert plugin.waiting_source() == {'c2': ['default/t_2']}  # no waiting_cache pop: within the 3 s window


def test_another_threads_inputs_are_not_reused(world):
    import threading
    assert poll() == {'c1': ['default/t_1'], 'c2': ['default/t_2']}
    t = threading.Thread(target=plugin.waiting_inputs)
    t.start()
    t.join()
    _notice(world['state'], 'c1', 101)
    assert poll() == {'c2': ['default/t_2']}  # not the other thread's (older) reads
