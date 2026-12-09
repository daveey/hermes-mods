"""CP reader semantics. Deleted SQLite cursor/connection tests are retired.

Wire detail and run translation: test_current_aurora_card_detail and
current core translators. CP pass sharing: test_cards_batch and test_pass_reads.
"""
import importlib.util
import sys
from pathlib import Path
import pytest


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    name = '_spf_api_test'
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / 'dashboard' / 'plugin_api.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod

def test_semantic_invalidations_keep_board_coordinates_and_old_refs(api):
    changes = api.BoardChanges(sources={('source.db', 'other-board'): {'t_same0001'}}, sessions={'S-new'})
    old = {'lineage': {'S-old'}, 'bundle': {
        'tasks': [{'id': 't_same0001', 'board': 'default'}], 'done': [], 'cards': {}}}
    assert not changes.affects(old), 'same task id on another board is not this input'
    old['bundle']['tasks'][0]['board'] = 'other-board'
    assert changes.affects(old), 'removed creator/subscriber still has an old scoped ref'
    old['bundle']['tasks'] = []
    old['lineage'] = {'S-new'}
    assert changes.affects(old), 'new member did not have a previous card ref'

def test_push_payload_is_json_safe_and_bounded(api):
    body = api.push_payload({'epoch': 'e', 'prev': 1, 'rev': 2, 'bundles': {'S1': {'x': float('nan'), 'title': 'NaN Infinity'}}})
    assert body['bundles']['S1'] == {'x': None, 'title': 'NaN Infinity'}, 'text is untouched'
    big = api.push_payload({'epoch': 'e', 'prev': 1, 'rev': 2, 'bundles': {'S1': {'blob': 'x' * 2000}, 'S2': {}}}, max_bytes=500)
    assert big['bundles'] == {} and big['sessions'] == ['S1', 'S2'], 'too big: names only, clients fetch them'

@pytest.fixture
def remote(api, tmp_path, monkeypatch):
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    rows = {'S1': {'id': 'S1', 'profile_name': 'default'},
            'S2': {'id': 'S2', 'profile_name': 'default', '_lineage_ids': ['S1']}}
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {s: rows[s] for s in ids if s in rows})
    return r, rows


def test_lineage_walks_cp_parent_sessions(remote):
    r, rows = remote
    rows['S3'] = {'id': 'S3', '_lineage_ids': ['S2', 'S1', 'S2']}
    assert r.lineage('S3') == ['S3', 'S2', 'S1']
    assert r.lineage('unknown') == ['unknown']


def test_absent_recent_session_refreshes_without_poisoning_freshness(remote, monkeypatch):
    from test_feed import make
    r, rows = remote
    def forbidden(*a, **kw):
        pytest.fail('a missing CP session cannot establish a request owner')
    monkeypatch.setattr(r, 'user_step_requests', forbidden)
    f, readers, pushed, clock = make()
    f.changes(['missing'])
    assert f.refresh_decisions(readers=r) == 1
    assert not f._decision_failures and 'missing' in pushed[-1]['fresh']
    b = f.bundles['missing']['bundle']
    assert b['requests'] == [] and b['outcome_json'] is None


def test_deleted_session_with_surviving_request_agrees_across_full_and_fast_reads(remote, monkeypatch):
    from test_feed import feedmod
    r, rows = remote
    ask = {'requestId': 'surviving', 'revision': 1, 'state': 'open'}
    monkeypatch.setattr(r, 'user_step_requests', lambda *a: [ask])
    monkeypatch.setattr(r, '_aurora_requests_many', lambda scopes: {s: [ask] for s in scopes})
    monkeypatch.setattr(r, 'linked', lambda ids: [])
    monkeypatch.setattr(r, 'done', lambda ids: [])
    now = [1000.0]
    pushed = []
    f = feedmod.Feed(r, emit=pushed.append, clock=lambda: now[0])
    f.changes(['S2'])
    assert f.bundles['S2']['bundle']['requests'] == [ask]
    assert r.decision_inputs('S2', ['S2'])['requests'] == [ask]
    del rows['S2']
    assert r.decision_inputs('S2', ['S2']) == {'outcome_json': None, 'requests': []}
    assert r.decision_inputs_many({'S2': ['S2']})['S2'] == r.decision_inputs('S2', ['S2'])
    # Full presentation and fast decision refresh must agree after deletion.
    assert r.panel_inputs('S2', ['S2'])['requests'] == []
    assert r.panel_inputs('S2', ['S2'])['outcome_json'] is None
    for _ in range(3):
        now[0] += 301
        f.watch(['S2'])
        f.tick()
        value = f.bundles['S2']['bundle']
        assert value['requests'] == [], 'a full sweep cannot resurrect a deleted session ask'
        assert value['model']['sections']['needs_you'] == []
        revision = f.rev
        now[0] += 1
        f.refresh_decisions()
        assert f.bundles['S2']['bundle']['requests'] == []
        assert f.rev == revision, 'the fast lane agrees without a second revision'
        assert not f._decision_failures
        assert not f.bundles['S2'].get('source_stale')


def test_unavailable_decision_sources_raise_instead_of_vouching(remote, monkeypatch):
    r, rows = remote
    def broken(*a, **kw):
        raise RuntimeError('canonical request store unreadable')
    monkeypatch.setattr(r, 'user_step_requests', broken)
    with pytest.raises(RuntimeError, match='canonical request store unreadable'):
        r.decision_inputs('S1', ['S1'])
    monkeypatch.setattr(r, '_aurora_session_rows', broken)
    with pytest.raises(RuntimeError, match='canonical request store unreadable'):
        r.decision_inputs_many({'S1': ['S1']})


def test_batched_panel_stamps_equal_per_chat_cp_stamps(remote, monkeypatch):
    r, rows = remote
    asks = {'S1': [], 'S2': [{'requestId': 'a', 'revision': 1, 'state': 'open'}]}
    monkeypatch.setattr(r, '_aurora_requests_many', lambda scopes: {s: asks.get(s, []) for s in scopes})
    ids = ['S1', 'S2', 'missing']
    single = {s: r.panel_stamp(s) for s in ids}
    assert len(single['S2'][1]) == 1 and single['missing'] == (None, (), None)
    assert r.panel_stamps(ids) == single
    assert r.panel_stamps([]) == {}
    asks['S1'] = [{'requestId': 'new', 'revision': 2, 'state': 'open'}]
    assert r.panel_stamps(ids) == {s: r.panel_stamp(s) for s in ids} != single