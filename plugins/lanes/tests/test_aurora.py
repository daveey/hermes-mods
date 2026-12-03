"""Aurora routes use a fake adapter only, never the enrolled control plane."""
import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip('fastapi')
from fastapi import HTTPException


@pytest.fixture
def aurora(monkeypatch):
    fake = ModuleType('hermes_cli.aurora_kanban')
    fake.is_enabled = lambda: True
    fake.calls = []
    fake.view = {'configured': True, 'lanes': {'work': {'share': 25, 'paused': False, 'admit_per_day': None}}}
    def view(**kw):
        fake.calls.append(kw)
        return fake.view
    fake.get_lanes_view = view
    fake.get_lanes_held = lambda lane: {'cards': [{'id': 't_1'}], 'lane': lane}
    fake.update_lane_from_plugin = lambda lane, body: fake.view
    fake.perform_card_action = lambda *a, **kw: {'ok': False, 'reason': 'held'}
    fake.get_card_detail = lambda card: {'task': {'human_approved': False, 'status': 'triage'}}
    fake.AuroraKanbanError = type('AuroraKanbanError', (Exception,), {'status_code': 409})
    path = Path(__file__).resolve().parents[1] / 'dashboard' / 'plugin_api.py'
    spec = importlib.util.spec_from_file_location('lanes_fake_aurora', path)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    parent = ModuleType('hermes_cli')
    parent.aurora_kanban = fake
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', fake)
    return api, fake


def test_routes(aurora):
    api, fake = aurora
    assert api.read(6) == fake.view
    assert api.lane_view(6, '6h', False) == fake.view
    assert api.rest_view(6, '6h', False) == fake.view
    assert api._delivery_view(6, '6h', False) == fake.view
    assert api._lane_view(6, '6h', False, variants=True) == {'collapsed': fake.view, 'expanded': fake.view}
    assert api.held('work')['lane'] == 'work'
    assert asyncio.run(api.get_steering()) == {'configured': True, 'steering': True, 'source': 'aurora'}
    assert api.start_legacy().close() is None
    assert any(call['expanded'] for call in fake.calls)


@pytest.mark.parametrize('body', [
    {'unknown': 1}, {'max_running': 1}, {'paused': 'false'},
    {'share': '25'}, {'share': -1}, {'share': 101}, {'share': 1.5}, {'share': True},
    {'admit_per_day': -1}, {'admit_per_day': '2'}, {'admit_per_day': True},
])
def test_validation_precedes_write(aurora, body):
    api, fake = aurora
    writes = []
    fake.update_lane_from_plugin = lambda *a: writes.append(a)
    with pytest.raises(HTTPException) as exc:
        api.change('work', body)
    assert exc.value.status_code == 422
    assert not writes


def test_change_readback(aurora):
    api, fake = aurora
    assert api.change('work', {'share': 25, 'paused': False, 'admit_per_day': None}) == fake.view
    with pytest.raises(HTTPException) as exc:
        api.change('work', {'share': 30})
    assert exc.value.status_code == 409


def test_change_missing_lane(aurora):
    api, fake = aurora
    with pytest.raises(HTTPException) as exc:
        api.change('missing', {'paused': True})
    assert exc.value.status_code == 409


def test_admit_fails_closed_without_atomic_api(aurora):
    api, fake = aurora
    def forbidden(*a, **kw):
        pytest.fail('unsafe CP operation or racy precheck attempted')
    fake.perform_card_action = forbidden
    fake.get_card_detail = forbidden
    fake.get_lanes_held = forbidden
    with pytest.raises(HTTPException) as exc:
        api.admit('target', 'reason')
    assert exc.value.status_code == 409
    assert exc.value.detail['admitted'] is False
    assert exc.value.detail['code'] == 'aurora_admission_unavailable'


def test_shared_bounded_poll(aurora, monkeypatch):
    api, fake = aurora
    clock = [90.]
    monkeypatch.setattr(api.time, 'monotonic', lambda: clock[0])
    first = api.change_cursor()
    for _ in range(10):
        api.lane_view(6, '6h', False)
        api.rest_view(6, '6h', False)
    assert len(fake.calls) == 1
    clock[0] += 29
    assert api.change_cursor() == first
    api.lane_view(6, '6h', False)
    assert len(fake.calls) == 1
    clock[0] += 2
    assert api.change_cursor() != first
    api.lane_view(6, '6h', False)
    assert len(fake.calls) == 2
    api.change('work', {'share': 25})
    api.lane_view(6, '6h', False)
    assert len(fake.calls) == 4


def test_cache_singleflight_and_copies(aurora):
    from concurrent.futures import ThreadPoolExecutor
    import time
    api, fake = aurora
    original = fake.get_lanes_view
    def slow(**kw):
        time.sleep(.02)
        return original(**kw)
    fake.get_lanes_view = slow
    with ThreadPoolExecutor(max_workers=8) as pool:
        views = list(pool.map(lambda _: api.lane_view(6, '6h', False), range(8)))
    assert len(fake.calls) == 1
    views[0]['lanes'].clear()
    assert api.rest_view(6, '6h', False)['lanes']


def test_http_validation(aurora):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    api, fake = aurora
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        assert client.put('/v1/lanes/work', json={'share': 'bad'}).status_code == 422
        assert client.put('/v1/lanes/work', json={'share': 30}).status_code == 409
        assert client.put('/v1/lanes/work', json={'share': 25}).status_code == 200
        fake.perform_card_action = lambda *a, **kw: pytest.fail('unsafe broad override')
        response = client.post('/v1/held/target/admit', json={'reason': 'explicit admit'})
        assert response.status_code == 409
        assert response.json()['detail']['admitted'] is False


@pytest.mark.parametrize('body', [
    {'max_workers': -1}, {'max_workers': '4'}, {'max_workers': True}, {'max_workers': 1.5},
])
def test_max_workers_validation(aurora, body):
    api, fake = aurora
    writes = []
    fake.update_lane_from_plugin = lambda *a: writes.append(a)
    with pytest.raises(HTTPException) as exc:
        api.change('work', body)
    assert exc.value.status_code == 422
    assert not writes


def test_max_workers_set_clear_and_enrichment(aurora, monkeypatch):
    api, fake = aurora
    fake.view = {
        'configured': True,
        'source': 'aurora',
        'lanes': {
            'babybear': {
                'share': 50,
                'paused': False,
                'admit_per_day': None,
                'running': 4,
                'ready': 3,
                'held': 0,
                'strip': {'run': 4, 'cap': 16, 'cap_kind': 'fair share', 'in_share': 4, 'over': 0},
            }
        },
    }
    cp_state = {'max_concurrent_runs': 4, 'concurrency_capped': True, 'set_by': 'repo-manager:babybear'}
    cp_writes = []

    def fake_request_json(base_url, token, method, path, **kw):
        assert method == 'GET' and path == '/v1/lanes'
        return {
            'lanes': [{
                'name': 'babybear',
                'max_concurrent_runs': cp_state['max_concurrent_runs'],
                'concurrency_capped': cp_state['concurrency_capped'],
                'max_concurrent_runs_set_by': cp_state['set_by'],
                'max_concurrent_runs_reason': 'CI red',
                'max_concurrent_runs_expires_at': '2026-12-03T19:00:00+00:00',
            }]
        }

    def fake_update_lane(base_url, token, lane, body):
        cp_writes.append((lane, dict(body)))
        mw = body.get('max_workers')
        cp_state['max_concurrent_runs'] = mw
        cp_state['concurrency_capped'] = mw is not None and 4 >= mw

    fake_cp_mod = {'request_json': fake_request_json, 'update_lane': fake_update_lane}
    monkeypatch.setattr(api, '_aurora_cp_config', lambda: (fake_cp_mod, ('http://cp', 'tok')))

    view = api.lane_view(6, '6h', False)
    bb = view['lanes']['babybear']
    assert bb['limits'] == {'max_workers': 4}
    assert bb['concurrency_capped'] is True
    assert bb['strip']['cap'] == 4 and bb['strip']['cap_kind'] == 'max'
    assert any(
        h['id'] == 'lane_max_workers'
        and h['group'] == 'lane_dial'
        and 'max 4w' in h['name']
        and h['set_by'] == 'repo-manager:babybear'
        for h in bb['holds']
    )

    cleared = api.change('babybear', {'max_workers': None})
    assert cp_writes == [('babybear', {'max_workers': None})]
    assert cleared['lanes']['babybear']['limits'] == {'max_workers': None}
    assert cleared['lanes']['babybear']['concurrency_capped'] is False

    # Missing max_workers in read-back must fail closed with 409 even when clearing to None.
    monkeypatch.setattr(api, '_aurora_cp_config', lambda: (None, None))
    with pytest.raises(HTTPException) as exc:
        api.change('babybear', {'max_workers': None})
    assert exc.value.status_code == 409
