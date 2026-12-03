"""Steady-interval reuse (IDLE-READS.md "Unchanged ticks"): a pass's union card read and the remote gate's
validation are reused across passes only while their content keys are unchanged; time-judged coverage and clock
verdicts are evaluated on every pass; failed reads are never kept.

Native replay V3: two ``read_cards`` per 30 s tick (wake + watchdog) and three gate validations (wake, owner wake,
watchdog) were most of the remaining closeout CPU for unchanged boards and an unchanged hub replica."""
import inspect
import json
import sqlite3

import pytest
from test_closeout import core, plugin
from test_light_read import _board

REM = 'owner/work/build/t_rem'
GONE = 'owner/work/build/t_gone'
IDS = ['default/t_done', 'default/t_run', 'default/t_blk', REM, GONE]


@pytest.fixture
def reuse(tmp_path, monkeypatch):
    core._structural_reads.clear()
    getattr(plugin, '_read_memo', {}).clear()
    board = tmp_path / 'kanban.db'
    _board(board)
    monkeypatch.setattr(plugin, 'board_paths', lambda: [board])
    reads = []
    real = core.read_cards

    def counted(*args, **kwargs):
        reads.append(1)
        return real(*args, **kwargs)
    monkeypatch.setattr(core, 'read_cards', counted)
    world = {'board': board, 'reads': reads, 'tmp': tmp_path}
    yield world
    getattr(plugin, '_read_memo', {}).clear()
    core._structural_reads.clear()


def _view(cards):
    return json.dumps([dict(cards), sorted(cards.uncertain), sorted(cards.absence_veto),
                       getattr(cards, 'readable', True)], sort_keys=True, default=str)


def _read(world, light=False, reuse=True):
    return plugin.read_cards(IDS, light=light, reuse=reuse)


def _reference(world, light=False):
    """What a read with no reuse returns now (its own core read is not counted)."""
    n = len(world['reads'])
    out = _read(world, light, reuse=False)
    del world['reads'][n:]
    return _view(out)


@pytest.mark.parametrize('light', [False, True])
def test_unchanged_union_is_read_once_over_k_passes(reuse, light):
    results = []
    for i in range(6):
        results.append(_read(reuse, light))
        assert _view(results[-1]) == _reference(reuse, light)
    assert len(reuse['reads']) == 1
    assert results[0]['default/t_done']['status'] == 'done' and REM in results[0].uncertain
    # Fresh dictionaries on every pass: a caller's mutation never leaks into a later pass.
    assert results[1]['default/t_done'] is not results[2]['default/t_done']
    results[1]['default/t_done']['status'] = 'mutated'
    assert _read(reuse, light)['default/t_done']['status'] == 'done'


@pytest.mark.parametrize('light', [False, True])
def test_board_commit_is_seen_next_pass(reuse, light):
    _read(reuse, light)
    _read(reuse, light)
    with sqlite3.connect(reuse['board']) as db:
        db.execute("UPDATE tasks SET status='done', completed_at=20 WHERE id='t_run'")
    cards = _read(reuse, light)
    assert cards['default/t_run']['status'] == 'done'
    assert _view(cards) == _reference(reuse, light)
    assert len(reuse['reads']) == 2


def test_failed_board_read_is_retried_next_pass(reuse, monkeypatch):
    real = core._board_rows
    fails = [1]

    def flaky(path, left, light):
        if fails:
            fails.pop()
            return [], sqlite3.OperationalError('database is locked')
        return real(path, left, light)
    monkeypatch.setattr(core, '_board_rows', flaky)
    broken = _read(reuse)
    assert 'default/t_done' not in broken and 'default/t_done' in broken.uncertain
    cards = _read(reuse)
    assert cards['default/t_done']['status'] == 'done'
    assert len(reuse['reads']) == 2  # nothing was kept from the failed read
    _read(reuse)
    assert len(reuse['reads']) == 2


def test_unobservable_board_takes_no_shortcut(reuse, monkeypatch):
    monkeypatch.setattr(core, 'revision_token', lambda *a, **k: None)
    for _ in range(3):
        _read(reuse)
    assert len(reuse['reads']) == 3


def test_pass_readers_share_one_read_until_a_commit(reuse, monkeypatch):
    """The steady interval: wake and watchdog each build a pass reader every tick."""
    led = core.Ledger(reuse['tmp'] / 'ledger.db')
    led.write('chat', batch=IDS, open=[])
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    views = {_view(plugin._pass_reader()(IDS)) for _ in range(8)}
    assert len(views) == 1 and len(reuse['reads']) == 1
    with sqlite3.connect(reuse['board']) as db:
        db.execute("UPDATE tasks SET status='blocked' WHERE id='t_run'")
    assert plugin._pass_reader()(IDS)['default/t_run']['status'] == 'blocked'
    assert len(reuse['reads']) == 2
    # A pass whose ledger holds other ids is a different read (never another pass's subset).
    led.write('chat', batch=IDS[:2], open=[])
    assert set(plugin._pass_reader()(IDS[:2])) == {'default/t_done', 'default/t_run'}
    assert len(reuse['reads']) == 3


# ---- the remote gate's input-key shortcut (real fork core projection) ------------------------------------------
