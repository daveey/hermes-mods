"""Real producer publications survive isolated readers and cached lane metrics."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
import test_api as fixtures

api = fixtures.api


@pytest.fixture
def publication(tmp_path, monkeypatch):
    pytest.importorskip('hermes_session_state_store')
    from hermes_cli.kanban_db_connect import connect
    from hermes_cli import kanban_session_activity as ksa
    from hermes_session_state_requests import register_request_provider
    from hermes_session_state_store import SessionStateStore
    from hermes_state import SessionDB
    home = tmp_path / 'served'
    home.mkdir()
    board_home = home / 'kanban'
    board_home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(board_home))
    monkeypatch.setenv('HERMES_HUB_STATE', str(home / 'no-hub'))
    monkeypatch.setattr(ksa, '_hub_db_path', lambda: None)
    ksa._reset_cache_for_tests()
    board = connect(board_home / 'kanban.db')
    request = {'action': 'Choose route', 'why_human': 'Policy decision', 'interaction': 'approval',
               'scope': 'test', 'evidence': 'Test fixture',
               'choices': [{'label': 'Yes', 'value': 'yes'}, {'label': 'No', 'value': 'no'}]}
    board.execute('INSERT INTO tasks (id,title,status,human_request,block_kind,created_at) VALUES (?,?,?,?,?,?)',
                  ('orphan', 'Never linked', 'blocked', json.dumps(request), 'needs_input', 1))
    board.commit()
    db = SessionDB(db_path=home / 'state.db')
    dispose = register_request_provider('lanes-test', lambda context: [], inventory_reader=lambda context: [])
    store = SessionStateStore(db, home=home)
    obj = store.inventory.recompute()
    assert obj['coverage'] == 'known'
    assert not store.snapshot()['objects']
    yield home, board, store, obj
    store.stop()
    dispose()
    db.close()
    board.close()
    ksa._reset_cache_for_tests()


def test_isolated_production_reader_no_store_and_next_read_changes(publication, api, tmp_path):
    home, board, store, obj = publication
    # A separate interpreter imports the actual API, not a hand-built projection.
    # Only business metrics are cached; canonical attention must bypass that cache.
    script = tmp_path / 'read_lanes.py'
    script.write_text('''import importlib.util, json, sys
from types import SimpleNamespace
from hermes_session_state_store import current
assert current() is None
spec = importlib.util.spec_from_file_location('isolated_lanes', sys.argv[1])
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
cached = {'configured': True, 'attention': {'available': True, 'rows': [{'id': 'stale'}]}}
api._shared_views = lambda: SimpleNamespace(get_stale=lambda *a: cached)
api._observation_cursor = lambda: None
from fastapi import FastAPI
from fastapi.testclient import TestClient
app = FastAPI()
app.include_router(api.router)
with TestClient(app) as client:
    response = client.get('/v1/lanes?hours=6&window=6h&expanded=false')
    assert response.status_code == 200
    print(json.dumps(response.json()))
''')
    def read():
        done = subprocess.run([sys.executable, str(script), str(fixtures.API)],
                              env={**os.environ, 'HERMES_HOME': str(home)},
                              text=True, capture_output=True, timeout=30, check=True)
        return json.loads(done.stdout)['attention']
    before = read()
    assert before['available'] and before['inventory_rev'] == obj['rev']
    row, = before['rows']
    source, = obj['cards'].values()
    assert row['key'] == source['view']['key']
    assert row['target'] == next(a['target'] for a in source['view']['actions'] if a['kind'] == 'open_card')
    assert row['target']['board'] == 'default'
    assert row['links_coverage'] == 'unknown' and row['unlinked'] is None
    board.execute("UPDATE tasks SET status='done' WHERE id='orphan'")
    board.commit()
    after_obj = store.inventory.recompute()
    after = read()
    assert after['available'] and after['rows'] == []
    assert after['inventory_rev'] == after_obj['rev'] > before['inventory_rev']


def test_delivery_reads_again_without_lane_cache_invalidation(publication, api, monkeypatch):
    home, board, store, obj = publication
    cached = {'configured': True, 'attention': {'available': True, 'rows': [{'id': 'stale'}]}}
    monkeypatch.setattr(api, '_cached_lane_view', lambda *args: cached)
    monkeypatch.setattr(api, '_shared_views', lambda: SimpleNamespace(get_stale=lambda *args: cached))
    monkeypatch.setattr(api, '_observation_cursor', lambda: None)
    for read in (api.lane_view, api.rest_view):
        assert read(6., '6h', False)['attention']['inventory_rev'] == obj['rev']
    board.execute("UPDATE tasks SET status='done' WHERE id='orphan'")
    board.commit()
    updated = store.inventory.recompute()
    for read in (api.lane_view, api.rest_view):
        out = read(6., '6h', False)['attention']
        assert out['available'] and out['rows'] == [] and out['inventory_rev'] == updated['rev']
    assert cached['attention']['rows'] == [{'id': 'stale'}], 'never mutate the cached view'


def test_missing_database_is_unknown_and_not_created(api, tmp_path, monkeypatch):
    module = api._attention_module()
    monkeypatch.setattr(module, 'get_hermes_home', lambda: tmp_path)
    assert not module.project()['available']
    assert not (tmp_path / 'state.db').exists()
