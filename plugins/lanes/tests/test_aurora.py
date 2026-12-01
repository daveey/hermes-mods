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


@pytest.mark.parametrize('result', [{'ok': False, 'reason': 'held'}, {'ok': True, 'card': {'human_approved': True}}, {'admitted': False}, {}])
def test_admit_preserves_actual_result(aurora, result):
    api, fake = aurora
    calls = []
    state = {'human_approved': False, 'status': 'triage', 'lane': 'work'}
    fake.get_card_detail = lambda card: {'task': dict(state)}
    def action(*args, **kw):
        calls.append((args, kw))
        state.update(human_approved=True, status='ready')
        return result
    fake.perform_card_action = action
    fake.get_lanes_held = lambda lane: {'cards': []}
    response = api.admit('t_1', 'explicit user admit')
    assert response['result'] == result
    assert response['admitted'] is (result.get('ok') is True or result.get('admitted') is True)
    assert calls == [(('t_1', 'approve'), {'actor': 'user (lanes panel)', 'note': 'explicit user admit'})]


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


@pytest.mark.parametrize('task', [
    {'human_approved': True, 'status': 'ready'},
    {'human_approved': False, 'status': 'running', 'current_run_id': 'run'},
    {'human_approved': False, 'status': 'done'}, {},
])
def test_admit_refuses_broad_override(aurora, task):
    api, fake = aurora
    fake.get_card_detail = lambda card: {'task': task}
    fake.perform_card_action = lambda *a, **kw: pytest.fail('must not approve')
    assert api.admit('t_1', 'reason')['admitted'] is False


def test_admit_still_held_and_error(aurora):
    api, fake = aurora
    fake.perform_card_action = lambda *a, **kw: {'ok': True}
    assert api.admit('t_1', 'reason')['admitted'] is False
    def refused(*a, **kw):
        raise fake.AuroraKanbanError('refused')
    fake.perform_card_action = refused
    with pytest.raises(HTTPException) as exc:
        api.admit('t_1', 'reason')
    assert exc.value.status_code == 409


@pytest.mark.parametrize('lane_state', [{'paused': True}, {}, {'paused': None}])
def test_admit_no_false_absence_from_capped_held_list(aurora, lane_state):
    api, fake = aurora
    state = {'human_approved': False, 'status': 'ready', 'lane': 'work'}
    fake.get_card_detail = lambda card: {'task': dict(state)}
    fake.view['lanes']['work'] = lane_state
    fake.get_lanes_held = lambda lane: {'cards': []}  # target may be beyond 200
    def approve(*a, **kw):
        state['human_approved'] = True
        return {'ok': True}
    fake.perform_card_action = approve
    assert api.admit('t_1', 'reason')['admitted'] is False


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
