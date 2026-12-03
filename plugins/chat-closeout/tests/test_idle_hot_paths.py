"""Measured idle hot paths: unseen counts, shadow coverage reads, and short-lived state.db reads.

Native replay (NATIVE_REPLAY_REPORT): ``_unseen_counts -> ksa._all_counts -> _remote_links`` was 58% of the
closeout callback and ``_read_shadow`` most of ``_board_absence_veto``. Unseen counts come only from local
boards' notify subscriptions, so closeout reads exactly that. State.db observers must not be retained: a
retained plain handle pins a deleted WAL generation and makes the next SessionDB open fail.
"""
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

import pytest
from test_closeout import core, plugin

linux = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='/proc/self/fd probe')
KINDS = ('completed', 'blocked', 'gave_up', 'crashed', 'timed_out', 'status')


@pytest.fixture(autouse=True)
def fresh_caches():
    core._structural_reads.clear()
    yield
    core._structural_reads.clear()


def _trace(monkeypatch, target=core):
    from reader_probe import trace_readers
    return trace_readers(monkeypatch, target)


def _fds(path):
    real = os.path.realpath(path)
    out = []
    for name in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink(f'/proc/self/fd/{name}')
        except OSError:
            continue
        if target.split(' (deleted)')[0] in (real, real + '-wal', real + '-shm'):
            out.append(target)
    return out


# ---- state.db: last_user_at is short-lived and uncached -------------------------------------------------------
def _messages(path, wal=True):
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute('PRAGMA journal_mode=wal')
        conn.execute('CREATE TABLE messages (session_id TEXT, role TEXT, content TEXT, timestamp REAL, display_kind TEXT)')
        conn.execute("INSERT INTO messages VALUES ('chat', 'user', 'hello', 10, NULL)")
        conn.commit()


@linux
def test_last_user_at_retains_no_state_db_handle(tmp_path):
    path = tmp_path / 'state.db'
    _messages(path)
    assert core.last_user_at([path], ['chat']) == 10
    assert _fds(path) == []
    assert not any('state.db' in k for k in core._structural_reads.entries)
    pool = core.ReadPool()
    try:
        assert core.last_user_at([path], ['chat'], pool=pool) == 10
        assert _fds(path)  # the pass's own pool connection, until the pass closes it
    finally:
        pool.close()
    assert _fds(path) == []


def test_last_user_at_reads_every_call_and_sees_commits(tmp_path, monkeypatch):
    path = tmp_path / 'state.db'
    _messages(path)
    statements, _ = _trace(monkeypatch)
    for _ in range(3):
        assert core.last_user_at([path], ['chat']) == 10
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("INSERT INTO messages VALUES ('chat', 'user', 'new', 20, NULL)")
        writer.commit()
    assert core.last_user_at([path], ['chat']) == 20
    assert sum(s.startswith('SELECT content, timestamp') for s in statements) == 4


def test_last_user_at_unreadable_db_is_skipped_and_dropped_from_pool(tmp_path):
    good, bad = tmp_path / 'good.db', tmp_path / 'bad.db'
    _messages(good)
    bad.write_text('not a database')
    pool = core.ReadPool()
    try:
        assert core.last_user_at([bad, good, tmp_path / 'missing.db'], ['chat'], pool=pool) == 10
    finally:
        pool.close()


@linux
def test_foreign_session_db_opens_after_sidecar_loss(tmp_path):
    """The reviewer's probe (rv_probe_state2): a retained observer made the next SessionDB open fail."""
    pytest.importorskip('hermes_state')
    db = tmp_path / 'state.db'
    env = {**os.environ}
    mk = f"from hermes_state import SessionDB; from pathlib import Path; s=SessionDB(db_path=Path({str(db)!r})); s.close()"
    subprocess.run([sys.executable, '-c', mk], check=True, env=env, timeout=60)
    assert core.last_user_at([db], ['s']) == 0.0
    # A stray in-process open/close drops this process's POSIX locks; a foreign last close then deletes sidecars.
    for suffix in ('-shm', ''):
        if os.path.exists(str(db) + suffix):
            os.close(os.open(str(db) + suffix, os.O_RDONLY))
    subprocess.run([sys.executable, '-c', f"import sqlite3;c=sqlite3.connect({str(db)!r});c.execute('select 1').fetchone();c.close()"],
                   check=True, timeout=60)
    r = subprocess.run([sys.executable, '-c', mk], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr[-400:]


# ---- unseen counts: local notify subscriptions only, never the whole activity projection ----------------------
def _board(path, wal=True):
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute('PRAGMA journal_mode=wal')
        conn.execute('CREATE TABLE kanban_notify_subs (task_id TEXT, platform TEXT, chat_id TEXT, last_event_id INTEGER)')
        conn.execute('CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT)')
        conn.executemany('INSERT INTO kanban_notify_subs VALUES (?, ?, ?, ?)', [
            ('t1', 'tui', 'chat', 0), ('t2', 'tui', 'chat', 5), ('t3', 'telegram', 'chat', 0),
            ('t4', 'tui', '', 0), ('t5', 'tui', 'other', 0)])
        conn.executemany('INSERT INTO task_events (id, task_id, kind) VALUES (?, ?, ?)', [
            (1, 't1', 'completed'), (2, 't2', 'blocked'), (3, 't3', 'completed'), (4, 't4', 'completed'),
            (5, 't5', 'commented')])
        conn.commit()


def test_unseen_counts_match_the_subscription_rule_and_sum_boards(tmp_path):
    a, b = tmp_path / 'a.db', tmp_path / 'b.db'
    _board(a)
    _board(b, wal=False)
    assert core.unseen_counts([a], KINDS) == {'chat': 1}
    assert core.unseen_counts([a, b], KINDS) == {'chat': 2}


def test_unseen_counts_reuse_unchanged_boards_and_see_every_commit(tmp_path, monkeypatch):
    path = tmp_path / 'kanban.db'
    _board(path)
    statements, _ = _trace(monkeypatch)
    for _ in range(8):
        assert core.unseen_counts([path], KINDS) == {'chat': 1}
    reads = lambda: sum('FROM kanban_notify_subs' in s for s in statements)
    assert reads() == 1
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("INSERT INTO task_events (id, task_id, kind) VALUES (6, 't5', 'gave_up')")
        writer.commit()
    assert core.unseen_counts([path], KINDS) == {'chat': 1, 'other': 1}
    assert reads() == 2
    result = core.unseen_counts([path], KINDS)
    result['chat'] = 99  # callers get their own dict
    assert core.unseen_counts([path], KINDS) == {'chat': 1, 'other': 1}


def test_unseen_counts_board_without_subscriptions_counts_nothing(tmp_path):
    path = tmp_path / 'kanban.db'
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('CREATE TABLE tasks (id TEXT)')
    assert core.unseen_counts([path], KINDS) == {}


def test_unseen_counts_cache_is_keyed_by_event_kinds(tmp_path):
    path = tmp_path / 'kanban.db'
    _board(path)
    assert core.unseen_counts([path], KINDS) == {'chat': 1}
    assert core.unseen_counts([path], ('commented',)) == {'other': 1}
    assert core.unseen_counts([path], KINDS) == {'chat': 1}


def test_unseen_query_schema_gaps_count_nothing_but_other_errors_raise(tmp_path):
    path = tmp_path / 'old.db'
    with closing(sqlite3.connect(path)) as conn:  # predates subscription cursors
        conn.execute('CREATE TABLE kanban_notify_subs (task_id TEXT, platform TEXT, chat_id TEXT)')
        conn.execute('CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT)')
    assert core.unseen_counts([path], KINDS) == {}

    class Locked:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, *args):
            if 'kanban_notify_subs s' in sql:
                raise sqlite3.OperationalError('database is locked')
            return self.real.execute(sql, *args)
    good = tmp_path / 'good.db'
    _board(good)
    with closing(sqlite3.connect(good)) as conn:
        with pytest.raises(sqlite3.OperationalError, match='locked'):
            core._unseen_query(Locked(conn), KINDS)


def test_unseen_counts_unreadable_board_raises_and_retries(tmp_path, monkeypatch):
    path = tmp_path / 'kanban.db'
    _board(path)
    with pytest.raises((sqlite3.Error, OSError)):
        core.unseen_counts([path, tmp_path / 'gone.db'], KINDS)
    core._structural_reads.clear()
    real = core._unseen_query
    calls = []

    def flaky(conn, kinds):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError('database is locked')
        return real(conn, kinds)
    monkeypatch.setattr(core, '_unseen_query', flaky)
    with pytest.raises(sqlite3.OperationalError):
        core.unseen_counts([path], KINDS)
    assert core.unseen_counts([path], KINDS) == {'chat': 1}  # the failure was not cached
