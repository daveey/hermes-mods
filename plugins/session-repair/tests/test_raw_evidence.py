"""Repair evidence reads must not construct the retired status producer."""
import pytest

pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures

F = fixtures()


def test_raw_chain_never_constructs_feed_or_reads_panel_inputs(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    parent = F.card(env.conn, 'Unlinked dependency', status='scheduled', session=None)
    child = F.card(env.conn, 'Linked dependent', status='todo', parents=(parent,))
    api, feed = env.scan_mod.load_panel()

    def forbidden(*args, **kwargs):
        pytest.fail('repair invoked a status producer or canonical panel input read')

    monkeypatch.setattr(feed, 'Feed', forbidden)
    monkeypatch.setattr(api.CoreReaders, 'panel_inputs', forbidden)
    src = env.sources()
    bundle = src.bundle(F.CHAT)
    assert bundle is not None, src.errors
    assert bundle['lineage'] == [F.CHAT]
    assert {row['id'] for row in bundle['tasks']} == {child}
    assert set(bundle['cards']) == {child, parent}
    assert bundle['cards'][parent]['detail']['task']['status'] == 'scheduled'
    assert 'model' not in bundle and 'computed_at' not in bundle


def test_raw_chain_read_error_remains_unknown_and_recovers(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    child = F.overdue_clock(env.conn, env.now)
    src = env.sources()
    original = src.readers.linked

    def unavailable(*args):
        raise RuntimeError('owned evidence source unavailable')

    monkeypatch.setattr(src.readers, 'linked', unavailable)
    assert src.bundle(F.CHAT) is None
    assert 'owned evidence source unavailable' in src.errors[-1]['error']
    monkeypatch.setattr(src.readers, 'linked', original)
    assert src.bundle(F.CHAT)['tasks'][0]['id'] == child


@pytest.mark.parametrize('status,depth,limit,expected', [
    ('todo', 6, 80, {'child', 'parent', 'root'}),
    ('running', 6, 80, {'child'}),
    ('done', 6, 80, {'child'}),
    ('archived', 6, 80, {'child'}),
    ('cancelled', 6, 80, {'child'}),
    ('todo', 0, 80, {'child'}),
    ('todo', 1, 80, {'child', 'parent'}),
    ('todo', 6, 1, {'child'}),
])
def test_raw_chain_preserves_bounds_and_stopping(tmp_path, monkeypatch, status, depth, limit, expected):
    from types import SimpleNamespace
    env = Env(tmp_path, monkeypatch)
    src = env.sources()
    graph = {'child': ['parent', 'missing', 'parent'], 'parent': ['root'], 'root': ['child']}
    calls = []

    def card(cid, board):
        calls.append((cid, board))
        if cid == 'missing':
            return None
        return {'board': board, 'detail': {'task': {'id': cid, 'status': status if cid == 'child' else 'todo'}}}

    readers = SimpleNamespace(lineage=lambda _: [], linked=lambda _: [{'id': 'child'}], card=card)
    bundle = src.raw_evidence.read(readers, F.CHAT, chain_refs=lambda row, detail: graph[detail['task']['id']],
                                   max_depth=depth, max_cards=limit, terminal={'done', 'archived', 'cancelled'})
    assert bundle['lineage'] == [F.CHAT]
    assert set(bundle['cards']) == expected
    assert len(calls) == len(set(calls)), 'cycles and duplicate references must not reread cards'
    assert all(board == 'default' for _, board in calls)
