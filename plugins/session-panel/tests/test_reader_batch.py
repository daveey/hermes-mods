"""Real local + replica + queue graph: pass reuse must preserve per-lineage membership."""
import collections
import contextlib
import sqlite3
import time

import pytest

from test_core_readers import api, board, kanban_db, readers_for


@pytest.fixture
def graph(api, board, monkeypatch):
    path, conn = board
    monkeypatch.setenv('HERMES_GATEWAY_NAME', 'local-test')
    from test_core_readers import seed_sessions
    seed_sessions(path.parent, {f'S{i}': None for i in range(23)})
    shared = kanban_db.create_task(conn, title='Shared local card', session_id='S0')
    second = kanban_db.create_task(conn, title='Second local card', session_id='S0')
    conn.executemany(
        "INSERT INTO kanban_notify_subs(task_id,platform,chat_id,created_at) VALUES (?,'tui',?,1)",
        [(card, f'S{i}') for card in (shared, second) for i in range(1, 23)],
    )
    reader = readers_for(api, path, monkeypatch)
    try:
        yield reader, shared, second, kanban_db
    finally:
        reader.release()


def stable(value):
    # Evidence clocks remain real in production; compare their content/identity, not sequential probe times.
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items()
                if k not in ('observed_at', 'observed_at_ms', 'age_ms', 'age_s', 'read_at', 'computed_at', 'computed_seq', 'canonical_seq')}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value


def test_batch_reuses_local_membership_without_losing_associations(graph, monkeypatch):
    reader, first, second, _ = graph
    sessions = [f'S{i}' for i in range(23)]
    capture = reader.local_task_rows
    calls = []

    def counted(conn, board, ids, statuses):
        calls.append(tuple(ids))
        return capture(conn, board, ids, statuses)

    monkeypatch.setattr(reader, 'local_task_rows', counted)
    with reader.batch(sessions):
        for session in sessions:
            rows = reader.linked([session])
            assert {row['id'] for row in rows} == {first, second}
            assert {row['via'] for row in rows} == {'created' if session == 'S0' else 'subscribed'}
    assert calls == [tuple(sessions)]


def test_transient_missing_card_is_not_memoized_for_the_pass(graph, monkeypatch):
    r, local, _, _ = graph
    original = r._card
    calls = []
    def flaky(*args):
        calls.append(1)
        return None if len(calls) == 1 else original(*args)
    monkeypatch.setattr(r, '_card', flaky)
    with r.batch(['S0', 'S1']):
        assert r.card(local, 'default') is None
        assert r.card(local, 'default') is not None
        assert r.card(local, 'default') is not None
    assert len(calls) == 2


def test_batch_card_memo_invalidates_on_file_replacement(api, board, monkeypatch, tmp_path):
    import os
    from hermes_cli.kanban_db_connect import connect
    path, c = board
    old = kanban_db.create_task(c, title='Old file', session_id='S0', initial_status='running')
    r = readers_for(api, path, monkeypatch)
    fresh = tmp_path / 'replacement.db'
    replacement = connect(fresh)
    new = kanban_db.create_task(replacement, title='New file', session_id='S0', initial_status='running')
    assert c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
    assert replacement.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
    replacement.close()
    try:
        with r.batch(['S0', 'S1']):
            assert r.card(old, 'default') is not None
            held = r.conn(path)
            os.replace(fresh, path)
            assert r.card(new, 'default') is not None
            assert r.card(old, 'default') is None
            with pytest.raises(sqlite3.ProgrammingError):
                held.execute('SELECT 1')
    finally:
        c.close(); r.release()


def test_feed_thread_closes_its_own_connections_on_stop(api, board, monkeypatch):
    import threading
    path, c = board
    r = readers_for(api, path, monkeypatch)
    f = api._load_feed().Feed(r, emit=lambda _: None)
    closed, verified = [], []
    original_release = r.release
    def release():
        handles = [entry[0] for entry in getattr(r._local, 'conns', {}).values()]
        original_release()
        for handle in handles:
            try:
                handle.execute('SELECT 1')
            except sqlite3.ProgrammingError as e:
                verified.append('closed database' in str(e))
            else:
                verified.append(False)
    monkeypatch.setattr(r, 'release', release)
    def tick():
        handle = r.conn(path)
        f.stopped.set()
        closed.append(handle)
    f.tick = tick
    th = threading.Thread(target=api._run, args=(f,))
    th.start(); th.join(5)
    assert not th.is_alive() and len(closed) == 1
    assert verified == [True], 'release closed the handle on its creator thread'
    # Verify on creator thread inside release, not by using a foreign-thread handle.
    assert getattr(r._local, 'conns', {}) == {}, 'worker connections never entered the main thread'
    c.close()
