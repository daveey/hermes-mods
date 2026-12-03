"""The sidebar's light board read and the inventory scan that skips non-candidate rows decide settlement exactly as
the full read and the full scan do."""
import sqlite3

from test_closeout import plugin, core


def _board(path, *, runs_summary=True, events=True, links=True):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, block_kind TEXT, '
                   'completed_at REAL, result TEXT, human_request TEXT)')
        db.executemany('INSERT INTO tasks VALUES (?,?,?,?,?,?,?)', [
            ('t_done', 'a', 'done', None, 10.0, 'r', None), ('t_blk', 'b', 'blocked', 'needs_input', None, None, '{}'),
            ('t_run', 'c', 'running', None, None, None, None), ('t_dup', 'd', 'done', None, 5.0, None, None)])
        if runs_summary:
            db.execute('CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, summary TEXT)')
        else:
            db.execute('CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT)')  # the full read can't run
        if events:
            db.execute('CREATE TABLE task_events (task_id TEXT, kind TEXT, created_at REAL)')
        if links:
            db.execute('CREATE TABLE task_links (parent_id TEXT, child_id TEXT)')


IDS = ['t_done', 't_blk', 't_run', 't_dup', 'default/t_done', 'ops/t_blk', 'ops/t_dup', 't_absent', 'ops/t_absent']


def _settle_view(cards):
    return {k: {f: c.get(f) for f in core.SETTLE_FIELDS} for k, c in cards.items()}


def test_light_read_matches_the_full_read_on_settlement_fields(tmp_path):
    (tmp_path / 'boards' / 'ops').mkdir(parents=True)
    default, ops = tmp_path / 'kanban.db', tmp_path / 'boards' / 'ops' / 'kanban.db'
    _board(default)
    _board(ops, events=False, links=False)
    full = core.read_cards([default, ops], IDS)
    light = core.read_cards([default, ops], IDS, light=True)
    assert set(full) == set(light) and _settle_view(full) == light
    assert 't_dup' not in full and 'ops/t_dup' in full  # a bare id on two boards is ambiguous in both reads


def test_light_read_refuses_a_board_the_full_read_cannot_query(tmp_path):
    _board(tmp_path / 'kanban.db', runs_summary=False)
    full = core.read_cards([tmp_path / 'kanban.db'], IDS)
    assert full == {} and core.read_cards([tmp_path / 'kanban.db'], IDS, light=True) == {}


import pytest


@pytest.mark.parametrize('journal', ['wal', 'delete'])
@pytest.mark.parametrize('light', [True, False])
def test_an_unchanged_board_is_not_read_again_and_any_commit_is_seen(tmp_path, monkeypatch, journal, light):
    """Reuse only while the board's files are unchanged: a same-size in-place update is a new read (WAL and
    rollback journal), and the reused answer equals a fresh one."""
    board = tmp_path / 'kanban.db'
    _board(board)
    writer = sqlite3.connect(board, isolation_level=None)
    writer.execute(f'PRAGMA journal_mode={journal}')
    from reader_probe import trace_readers
    _, opens = trace_readers(monkeypatch, core)
    first = core.read_cards([board], IDS, light=light)
    assert core.read_cards([board], IDS, light=light) == first and len(opens) == 1
    for status in ('review', 'done', 'review'):  # 'review'/'done' differ in length; 'blocked'->'running' too
        writer.execute("UPDATE tasks SET status=? WHERE id='t_run'", (status,))
        assert core.read_cards([board], IDS, light=light)['t_run']['status'] == status
    writer.execute("UPDATE tasks SET status='runnin2' WHERE id='t_run'")  # same size as 'running'... in place
    writer.execute("UPDATE tasks SET status='running' WHERE id='t_run'")
    writer.execute("UPDATE tasks SET status='runnin3' WHERE id='t_run'")
    assert core.read_cards([board], IDS, light=light)['t_run']['status'] == 'runnin3'
    core._structural_reads.clear()
    assert core.read_cards([board], IDS, light=light) == core.read_cards([board], IDS, light=light)
    assert core.read_cards([board], IDS + ['t_extra'], light=light) is not None  # another id set: its own read
    writer.close()
