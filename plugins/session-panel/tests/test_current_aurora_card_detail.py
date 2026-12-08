"""Retain supported real-wire card detail coverage after Board retirement."""
import pytest

from test_direct_aurora_asks import fake_cp, _load, _make_reader


def test_current_aurora_card_detail_hydration_and_bounds(fake_cp, tmp_path):
    pytest.importorskip('hermes_cli.aurora_kanban_panel', reason='current-core helper contract')
    api = _load('_sp_supported_card_api', 'dashboard/plugin_api.py')
    reader = _make_reader(api, tmp_path)
    assert reader._aurora_primary() is True
    assert reader._aurora_kanban_active() is True
    assert reader.boards() == []
    fake_cp.cards['t_listed'] = {
        'card': {'id': 't_listed', 'status': 'ready', 'lane': 'example',
                 'owning_session_id': 'sess-1'},
    }
    listed = reader._session_tasks(['sess-1'], ('ready',))
    assert [(r['id'], r['status'], r['session'], r['source']) for r in listed] == [
        ('t_listed', 'ready', 'sess-1', 'aurora')]

    # Current core owns translation; exercise it without replacing its helpers.
    fake_cp.cards['t_cp_1'] = {
        'card': {'id': 't_cp_1', 'title': 'Hydrated Aurora card',
                 'lane': 'example', 'status': 'blocked', 'unacked_directive_count': 3},
        'dependencies': ['t_parent_1', 't_parent_2'],
        'runs': [{'id': 'run_1', 'status': 'completed'}],
        'comments': [{'id': 'c_1', 'body': 'note'}],
        'events': [{'id': 'ev_1', 'kind': 'blocked'}],
    }
    res = reader._card('t_cp_1', 'default')
    assert res is not None and res['board'] == 'example'
    detail = res['detail']
    assert detail['source'] == 'aurora'
    assert detail['task']['id'] == 't_cp_1'
    assert detail['task']['board'] == 'example'
    assert detail['task']['unacked_directive_count'] == 3
    assert [(r['id'], r['status'], r['task_id']) for r in detail['runs']] == [
        ('run_1', 'completed', 't_cp_1')]
    assert [(c['id'], c['body'], c['task_id']) for c in detail['comments']] == [
        ('c_1', 'note', 't_cp_1')]
    assert detail['events'] == []  # current core's slim detail contract
    assert detail['parents'] == [{'id': 't_parent_1'}, {'id': 't_parent_2'}]
    assert detail['links'] == {'parents': ['t_parent_1', 't_parent_2'], 'children': []}
    assert reader._card('t_nonexistent_404', 'default') is None

    fake_cp.cards['t_cp_chatty'] = {
        'card': {'id': 't_cp_chatty', 'title': 'Chatty card', 'lane': 'example', 'status': 'ready'},
        'runs': [], 'comments': [{'id': f'c_{i}', 'body': f'note {i}'} for i in range(50)],
        'events': [],
    }
    res = reader._card('t_cp_chatty', 'default')
    assert [c['id'] for c in res['detail']['comments']] == [f'c_{i}' for i in range(40, 50)]
    reads = [r for r in fake_cp.requests_log if r['method'] == 'GET']
    assert any(r['path'] == '/v1/cards' for r in reads)
    assert any(r['path'] == '/v1/cards/t_cp_1' for r in reads)
    assert all(r['auth'] == f'Bearer {fake_cp.token}' for r in reads)


def test_direct_card_detail_fallback_retains_its_wire_contract(fake_cp, tmp_path):
    api = _load('_sp_direct_card_api', 'dashboard/plugin_api.py')
    reader = _make_reader(api, tmp_path)
    fake_cp.cards['t_listed'] = {
        'card': {'id': 't_listed', 'status': 'ready', 'owning_session_id': 'sess-1'},
    }
    listed = reader._aurora_cp_session_tasks(['sess-1'], ('ready',))
    assert [(r['id'], r['status'], r['session_id']) for r in listed] == [
        ('t_listed', 'ready', 'sess-1')]
    assert reader._aurora_cp_session_tasks(['foreign-session'], ('ready',)) == []
    fake_cp.cards['t_direct'] = {
        'card': {'id': 't_direct', 'lane': 'example', 'status': 'blocked',
                 'dependencies': [{'id': 't_parent_1'}, 't_parent_2']},
        'runs': [{'id': 'run_1', 'status': 'completed'}],
        'comments': [{'id': f'c_{i}', 'body': 'note'} for i in range(50)],
        'events': [{'id': 'ev_1', 'kind': 'blocked'}],
    }
    detail = reader._aurora_cp_card_detail('t_direct', 'default')['detail']
    assert detail['source'] == 'aurora'
    assert detail['task']['board'] == 'example'
    assert detail['runs'] == fake_cp.cards['t_direct']['runs']
    assert detail['events'] == fake_cp.cards['t_direct']['events']
    assert detail['parents'] == [{'id': 't_parent_1'}, {'id': 't_parent_2'}]
    assert [c['id'] for c in detail['comments']] == [f'c_{i}' for i in range(40, 50)]
    assert reader._aurora_cp_card_detail('t_nonexistent_404', 'default') is None
