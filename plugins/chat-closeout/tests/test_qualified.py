"""Qualified closeout ownership; every database is a temporary SQLite fixture."""
import sqlite3
import sys
import types

import pytest
from test_closeout import plugin, core


def board(path, status="done"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE tasks (id TEXT, status TEXT, title TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('t_same', ?, 'Task')", (status,))
    return path


def test_local_board_collision_and_legacy_ambiguity(tmp_path):
    a = board(tmp_path / 'kanban.db')
    b = board(tmp_path / 'kanban' / 'boards' / 'work' / 'kanban.db', 'running')
    cards = core.read_cards([a, b], ['default/t_same', 'work/t_same', 't_same'])
    assert cards['default/t_same']['status'] == 'done'
    assert cards['work/t_same']['status'] == 'running'
    assert 't_same' not in cards  # old unqualified ledger must not pick the first match
    assert core.read_cards([a], ['t_same'])['t_same']['status'] == 'done'


def test_worker_pin_still_skips_hooks(monkeypatch):
    monkeypatch.setenv('HERMES_KANBAN_TASK', 't_fixture')
    assert not plugin._eligible('chat', 'cli')
