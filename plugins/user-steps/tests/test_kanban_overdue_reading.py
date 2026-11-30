"""The kept per-card triage reading and the per-pass gateway name (kanban_overdue), without core.

Every session's reconcile used to re-read and re-parse each overdue-triage card's lifecycle history while
holding the board's reader lock. The reading is now kept per (board file, card). These tests pin when it may
be reused and, above all, when it must not be.
"""
import os
import shutil
import sqlite3
import types

import pytest
from test_withdrawal import ROOT, load_module

TASK = 't_card'


@pytest.fixture
def overdue():
    return load_module('overdue_reading_under_test', ROOT / 'kanban_overdue.py')


class Attention:
    """Stand-in for core's reducer: counts reads and derives the reading from the rows it can see."""

    def __init__(self, during=None):
        self.calls, self.during = 0, during

    def annotate(self, c, rows):
        self.calls += 1
        for row in rows:
            first, last, count = c.execute(
                'SELECT MIN(created_at), MAX(created_at), COUNT(*) FROM task_events WHERE task_id=?',
                (row['id'],)).fetchone()
            row['triage_entered_at'] = first
            row['retained_stop'] = 'never kept'
            if count > 1:
                row['triage_quiet_until'] = last + 86400
        if self.during:
            self.during()
        return rows


def board(path, *, cursor=True):
    c = sqlite3.connect(path, isolation_level=None)
    c.execute('CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, '
              'kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL)')
    c.execute('CREATE INDEX idx_events_task ON task_events(task_id, created_at)')
    if cursor:
        c.execute('CREATE TABLE kanban_activity_revision (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL)')
        c.execute('INSERT INTO kanban_activity_revision VALUES (1, 0)')
        c.execute('CREATE TABLE kanban_task_change (task_id TEXT PRIMARY KEY NOT NULL, rev INTEGER NOT NULL)')
        c.execute('CREATE INDEX idx_kanban_task_change_rev ON kanban_task_change(rev)')
    event(c, created_at=1000, mark=cursor)
    return c


def mark(c, task=TASK):
    """What core's activity triggers do on a content write of one of the card's rows."""
    c.execute('UPDATE kanban_activity_revision SET revision = revision + 1 WHERE id = 1')
    c.execute('INSERT INTO kanban_task_change (task_id, rev) SELECT ?, revision FROM kanban_activity_revision '
              'WHERE id = 1 ON CONFLICT(task_id) DO UPDATE SET rev = excluded.rev', (task,))


def event(c, *, task=TASK, created_at=2000, mark=True):
    c.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'decision_retained', '{}', ?)",
              (task, created_at))
    if mark:
        globals()['mark'](c, task)


def test_second_session_reuses_the_reading_without_rereading_history(overdue, tmp_path):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    first = overdue._reading(attention, c, TASK)
    again = overdue._reading(attention, c, TASK)
    assert attention.calls == 1
    assert first['triage_entered_at'] == again['triage_entered_at'] == 1000
    # Only core's two clocks are kept: nothing about a session, an owner or the card's text.
    assert set(again) == {'id', 'status', 'triage_entered_at'}
    assert all(set(kept[1]) <= set(overdue._READING_KEYS) for kept in overdue._READINGS.values())
    again['triage_entered_at'] = 5  # a caller's copy never edits the kept value
    assert overdue._reading(attention, c, TASK)['triage_entered_at'] == 1000


def test_a_new_event_is_read_at_once(overdue, tmp_path):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    overdue._reading(attention, c, TASK)
    event(c, created_at=3000)  # Keep parked, a repeated hold, a release: any event of the card
    assert overdue._reading(attention, c, TASK)['triage_quiet_until'] == 3000 + 86400
    assert attention.calls == 2


def test_an_event_rewritten_in_place_is_read_at_once(overdue, tmp_path):
    """Hub sync updates an existing event by uid: same id, same count, same clock. Core's cursor moves."""
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    overdue._reading(attention, c, TASK)
    c.execute("UPDATE task_events SET payload='{\"status\":\"ready\"}' WHERE task_id=?", (TASK,))
    mark(c)
    overdue._reading(attention, c, TASK)
    assert attention.calls == 2


def test_a_rewritten_clock_is_read_even_when_the_cursor_did_not_move(overdue, tmp_path):
    """The event sums are a second witness: a timestamp repair that core's cursor missed still invalidates."""
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    overdue._reading(attention, c, TASK)
    c.execute('UPDATE task_events SET created_at=400 WHERE task_id=?', (TASK,))
    assert overdue._reading(attention, c, TASK)['triage_entered_at'] == 400
    assert attention.calls == 2


def test_a_deleted_and_reinserted_event_is_read(overdue, tmp_path):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    event(c, created_at=3000)
    overdue._reading(attention, c, TASK)
    c.execute('DELETE FROM task_events WHERE created_at=3000')
    event(c, created_at=3000, mark=False)  # same count and clock sum, a new id
    overdue._reading(attention, c, TASK)
    assert attention.calls == 2


def test_a_board_without_cores_change_cursor_is_never_kept(overdue, tmp_path):
    c, attention = board(tmp_path / 'kanban.db', cursor=False), Attention()
    for _ in range(3):
        assert overdue._reading(attention, c, TASK)['triage_entered_at'] == 1000
    assert attention.calls == 3 and not overdue._READINGS


@pytest.mark.parametrize('damage', [
    'UPDATE kanban_activity_revision SET revision = revision + 1 WHERE id = 1',  # a bump no task explains
    'DELETE FROM kanban_task_change',  # the card was never marked
    'DELETE FROM kanban_activity_revision',
])
def test_a_cursor_that_cannot_vouch_is_never_kept(overdue, tmp_path, damage):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    c.execute(damage)
    for _ in range(2):
        overdue._reading(attention, c, TASK)
    assert attention.calls == 2 and not overdue._READINGS


def test_inside_a_transaction_the_kept_reading_is_neither_read_nor_written(overdue, tmp_path):
    """Release / Archive / Keep parked fences run under the board write transaction and must read core."""
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    c.execute('BEGIN IMMEDIATE')
    overdue._reading(attention, c, TASK)
    assert attention.calls == 1 and not overdue._READINGS  # not written
    c.execute('COMMIT')
    overdue._reading(attention, c, TASK)  # kept now
    c.execute('BEGIN IMMEDIATE')
    overdue._reading(attention, c, TASK)
    assert attention.calls == 3  # not read
    c.execute('COMMIT')


def test_an_uncommitted_event_never_reaches_the_kept_reading(overdue, tmp_path):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    c.execute('BEGIN IMMEDIATE')
    event(c, created_at=3000)
    assert 'triage_quiet_until' in overdue._reading(attention, c, TASK)  # the fence sees its own write
    c.execute('ROLLBACK')
    assert 'triage_quiet_until' not in overdue._reading(attention, c, TASK)
    # A rollback rewinds AUTOINCREMENT and the cursor: a different event may reuse the same id and revision.
    event(c, created_at=1000)
    c2 = sqlite3.connect(tmp_path / 'kanban.db', isolation_level=None)
    assert 'triage_quiet_until' in overdue._reading(attention, c2, TASK)


def test_a_kept_reading_expires_after_sixty_seconds(overdue, tmp_path, monkeypatch):
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    clock = [100.0]
    monkeypatch.setattr(overdue.time, 'monotonic', lambda: clock[0])
    overdue._reading(attention, c, TASK)
    clock[0] += overdue._READINGS_S - 0.5
    overdue._reading(attention, c, TASK)
    assert attention.calls == 1
    clock[0] += 1
    overdue._reading(attention, c, TASK)
    assert attention.calls == 2 and overdue._READINGS_S == 60.0
    clock[0] -= 500  # a clock that went backwards never extends a kept value
    overdue._reading(attention, c, TASK)
    assert attention.calls == 3


def test_a_card_that_moved_while_core_was_reading_is_not_kept(overdue, tmp_path):
    path = tmp_path / 'kanban.db'
    c = board(path)
    writer = sqlite3.connect(path, isolation_level=None)
    attention = Attention(during=lambda: event(writer, created_at=3000))
    stale = overdue._reading(attention, c, TASK)
    assert 'triage_quiet_until' not in stale and not overdue._READINGS
    attention.during = None
    assert 'triage_quiet_until' in overdue._reading(attention, c, TASK)


def test_the_key_is_the_board_file_not_its_path(overdue, tmp_path):
    path, other = tmp_path / 'kanban.db', tmp_path / 'other.db'
    c, attention = board(path), Attention()
    overdue._reading(attention, c, TASK)
    c.close()
    # A restored file at the same path with the same ids, counts and revision, but another history.
    shutil.copy(path, other)
    edit = sqlite3.connect(other, isolation_level=None)
    edit.execute('UPDATE task_events SET created_at=1000, payload=?', ('{"restored":true}',))
    edit.close()
    assert os.stat(other).st_ino != os.stat(path).st_ino
    os.replace(other, path)
    c = sqlite3.connect(path, isolation_level=None)
    overdue._reading(attention, c, TASK)
    assert attention.calls == 2


def test_two_boards_with_the_same_card_id_do_not_share_a_reading(overdue, tmp_path):
    a, b, attention = board(tmp_path / 'a.db'), board(tmp_path / 'b.db'), Attention()
    b.execute('UPDATE task_events SET created_at=1000')
    b.execute('UPDATE task_events SET created_at=7 WHERE id=1')
    assert overdue._reading(attention, a, TASK)['triage_entered_at'] == 1000
    assert overdue._reading(attention, b, TASK)['triage_entered_at'] == 7
    assert overdue._reading(attention, a, TASK)['triage_entered_at'] == 1000
    assert attention.calls == 2


def test_the_kept_readings_are_bounded(overdue, tmp_path, monkeypatch):
    monkeypatch.setattr(overdue, '_READINGS_MAX', 3)
    c, attention = board(tmp_path / 'kanban.db'), Attention()
    for n in range(6):
        event(c, task=f't_{n}', created_at=10 + n)
        overdue._reading(attention, c, f't_{n}')
    assert [key[2] for key in overdue._READINGS] == ['t_3', 't_4', 't_5']


def test_a_failing_board_read_is_raised_not_swallowed(overdue):
    """The kept reader drops a connection on sqlite3.Error; hiding one would keep a broken connection."""
    c = sqlite3.connect(':memory:')
    c.close()
    with pytest.raises(sqlite3.Error):
        overdue._reading(Attention(), c, TASK)


def test_an_in_memory_board_is_never_kept(overdue):
    c = sqlite3.connect(':memory:', isolation_level=None)
    c.execute('CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, '
              'created_at INTEGER)')
    c.execute('CREATE TABLE kanban_activity_revision (id INTEGER PRIMARY KEY, revision INTEGER)')
    c.execute('CREATE TABLE kanban_task_change (task_id TEXT PRIMARY KEY, rev INTEGER)')
    event(c, created_at=1000)
    attention = Attention()
    overdue._reading(attention, c, TASK)
    overdue._reading(attention, c, TASK)
    assert attention.calls == 2 and not overdue._READINGS


class Conn:
    def __init__(self, in_transaction=False):
        self.in_transaction = in_transaction


def mirror_with(names):
    calls = []

    def gateway():
        calls.append(1)
        value = names[min(len(calls), len(names)) - 1]
        if isinstance(value, Exception):
            raise value
        return value
    return types.SimpleNamespace(remote=types.SimpleNamespace(gateway=gateway)), calls


def test_one_pass_resolves_the_gateway_name_once(overdue, monkeypatch):
    clock = [50.0]
    monkeypatch.setattr(overdue.time, 'monotonic', lambda: clock[0])
    mirror, calls = mirror_with(['hub-a', 'hub-b'])
    assert [overdue._pass_gateway(mirror, Conn()) for _ in range(7)] == ['hub-a'] * 7
    assert len(calls) == 1
    clock[0] += overdue._GATEWAY_S + 0.1  # the next pass resolves it again: never a Mirror-lifetime value
    assert overdue._pass_gateway(mirror, Conn()) == 'hub-b' and len(calls) == 2
    other, other_calls = mirror_with(['hub-c'])
    assert overdue._pass_gateway(other, Conn()) == 'hub-c' and len(other_calls) == 1  # per Mirror


def test_a_delivery_fence_always_resolves_the_gateway_afresh(overdue):
    mirror, calls = mirror_with(['hub-a', 'hub-b', 'hub-c'])
    assert overdue._pass_gateway(mirror, Conn()) == 'hub-a'
    assert overdue._pass_gateway(mirror, Conn(in_transaction=True)) == 'hub-b'
    assert overdue._pass_gateway(mirror, Conn()) == 'hub-a'  # and the fence's answer was not kept
    assert len(calls) == 2


@pytest.mark.parametrize('bad', ['', None, 7, ['hub-a']])
def test_an_invalid_gateway_name_is_never_kept(overdue, bad):
    mirror, calls = mirror_with([bad, 'hub-a'])
    assert overdue._pass_gateway(mirror, Conn()) == bad
    assert overdue._pass_gateway(mirror, Conn()) == 'hub-a' and len(calls) == 2


def test_a_failed_gateway_lookup_is_never_kept(overdue):
    mirror, calls = mirror_with([OSError('Local courier identity unavailable'), 'hub-a'])
    with pytest.raises(OSError):
        overdue._pass_gateway(mirror, Conn())
    assert overdue._pass_gateway(mirror, Conn()) == 'hub-a' and len(calls) == 2


def test_a_replaced_gateway_resolver_is_still_the_one_asked(overdue, monkeypatch):
    monkeypatch.setattr(overdue, '_gateway', lambda mirror: 'test-gateway')
    mirror, calls = mirror_with(['hub-a'])
    assert overdue._pass_gateway(mirror, Conn()) == 'test-gateway' and not calls
