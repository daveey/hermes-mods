"""Real current-core absence/refusal contracts, not deleted-service emulation."""
import importlib.util
import pytest
from test_core_readers import api, board, readers_for, kanban_db
from test_model import NOW, bundle, model


def test_retired_local_producers_never_reappear_in_detail(api, board, monkeypatch):
    path, conn = board
    cid = kanban_db.create_task(conn, title='Local parked card', session_id='chat', initial_status='running')
    assert kanban_db.schedule_task(conn, cid, reason='opaque local reason')
    for name in ('kanban_actionability_sources', 'kanban_session_wait_rows', 'kanban_retain',
                 'kanban_wake_check', 'kanban_task_change'):
        assert importlib.util.find_spec('hermes_cli.' + name) is None
    reader = readers_for(api, path, monkeypatch)
    try:
        detail = reader.card(cid, 'default')['detail']
        assert detail['task']['status'] == 'scheduled'
        assert detail['task']['wake_check'] is None
        assert not detail['task'].get('wait')
        assert 'actionability' not in detail and 'retained_stop' not in detail['task']
        assert reader._detail(reader.conn(path), cid, 'default', True) is None
        assert reader.diagnostic_stale({'chat': {'bundle': {'cards': {cid: detail}}}}) == set()
    finally:
        reader.release()


def test_retired_shadow_has_no_card_authority(api, tmp_path, monkeypatch):
    shadow = tmp_path / 'kanban/sync-shadow/default.db'
    shadow.parent.mkdir(parents=True)
    shadow.write_bytes(b'retired shadow must not be opened')
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    assert not hasattr(reader, '_shadow_path')
    monkeypatch.setattr(reader, 'boards', lambda: [])
    assert reader.card('old-card', 'default') is None
    assert reader.board_paths() == reader.external_paths() == []
    assert reader.publication_paths() == set()
    assert shadow.read_bytes() == b'retired shadow must not be opened'
    reader.release()


def test_local_runtime_does_not_restore_retired_writer(api, tmp_path):
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    assert reader.runtime_inputs('chat', ['chat']) == {'outcome_json': None, 'processes': []}
    assert reader.runtime_fingerprints({'chat': ['chat']}) == {'chat': None}
    assert not list(tmp_path.iterdir())


def test_local_unverified_status_cannot_produce_an_ask_or_success():
    base = {'source': 'local-board', 'board': 'default', 'gateway': 'fixture',
            'profile': 'default', 'session': 'chat', 'title': 'Local card'}
    blocked = dict(base, id='blocked', status='blocked', block_kind='needs_input',
                   human_request={'question': 'Approve the operation?'})
    done = dict(base, id='done', status='done', completed_at=NOW)
    result = model.reduce_panel(bundle(blocked, done=[done], outcome_json=None), now=NOW)
    assert result['sections']['needs_you'] == result['sections']['done'] == []
    assert result['sections']['waiting'][0]['evidence_state'] == 'unknown'
