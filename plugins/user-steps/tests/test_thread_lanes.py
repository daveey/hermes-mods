"""Compatibility /steps and /session-cards use core's feed lane. Queue GET has
its own bounded snapshot bulkhead, independent of feed and shared read threads.
"""
import importlib.util
import asyncio
import threading
import time

import anyio
import httpx


def test_decision_owner_write_and_receipt_bypass_a_saturated_read_pool(setup, monkeypatch):
    api, client = setup
    monkeypatch.setattr(api, 'RETRY_INTERVAL_S', 0)
    app = client().app
    request_id = client().get('/requests', params={'session': 'session-a'}).json()['requests'][0]['requestId']
    ft = load_module('decision_lane_feed_tests', ROOT.parent / 'session-panel/tests/test_feed.py')
    r = ft.Readers()
    r.links = {}; r.finished = {}; r.cards = {}
    st = app.state.action_store
    initial = client().get('/requests/' + request_id, params={'session': 'session-a'}).json()['request']
    def canonical(session, lineage):
        return {'outcome_json': {}, 'requests': st.views(initial['owner'], include_withdrawn=True)}
    r.panel_inputs = r.decision_inputs = canonical
    f = ft.feedmod.Feed(r, clock=lambda: 1000, emit=lambda payload: None)
    f.watch(['session-a'])
    f._publish({'session-a': f.compute('session-a')})
    assert f.bundles['session-a']['bundle']['model']['header']['counts']['needs_you'] == 1
    board_clock = f.bundles['session-a']['bundle']['computed_at']

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
            # Warm startup before saturating all shared read capacity.
            assert (await c.get('/requests/' + request_id, params={'session': 'session-a'})).status_code == 200
            limiter = anyio.to_thread.current_default_thread_limiter()
            old = limiter.total_tokens
            limiter.total_tokens = 1
            entered, release = threading.Event(), threading.Event()
            def blocked_read():
                entered.set()
                assert release.wait(5)
            slow = asyncio.create_task(anyio.to_thread.run_sync(blocked_read))
            try:
                while not entered.is_set():
                    await asyncio.sleep(0)
                started = time.monotonic()
                async def decision():
                    response = await c.get('/requests/' + request_id, params={'session': 'session-a'})
                    assert response.status_code == 200
                    view = response.json()['request']
                    posted = await c.post('/requests/' + request_id + '/decisions', json={
                        'session': 'session-a', 'expectedRevision': view['revision'],
                        'choiceId': view['choices'][0]['id'], 'idempotencyKey': 'isolated-lane'})
                    assert posted.status_code == 200, posted.text
                    result = posted.json()
                    assert result['request']['resolution']['operationId'] == result['operation']['operationId']
                    receipt = await c.get('/operations/' + result['operation']['operationId'], params={'session': 'session-a'})
                    assert receipt.status_code == 200
                    # Keep the background decision sweep blocked too: interactive
                    # publication reads only this session and never waits for it.
                    with f._decision_lock:
                        refreshed = f.refresh_decision('session-a', readers=r)
                    assert refreshed['bundle']['model']['header']['counts']['needs_you'] == 0
                    assert refreshed['bundle']['computed_at'] == board_clock
                await asyncio.wait_for(decision(), timeout=0.95)
                assert time.monotonic() - started < 1
                assert not release.is_set()
            finally:
                release.set()
                await slow
                limiter.total_tokens = old
    asyncio.run(exercise())
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cold_recovery_is_single_flight_not_four_occupied_decision_slots(setup, monkeypatch):
    api, client = setup
    monkeypatch.setattr(api, 'RETRY_INTERVAL_S', 0)
    app = client().app
    st = app.state.action_store
    decisions = load_module('cold_recovery_decisions', HERE.parent / 'test_decisions.py')
    view = st.views(decisions.OWNER)[0]
    original = st.pending_owners
    def slow():
        time.sleep(1)
        return original()
    monkeypatch.setattr(st, 'pending_owners', slow)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
            responses = await asyncio.gather(
                *(c.get('/requests/missing', params={'session': 'session-a'}) for _ in range(8)),
                c.post('/requests/' + view['requestId'] + '/decisions', json={
                    'session': 'session-a', 'expectedRevision': view['revision'],
                    'choiceId': view['choices'][0]['id'], 'idempotencyKey': 'cold-recovery'}))
            assert [r.status_code for r in responses] == [404] * 8 + [200]
            assert responses[-1].json()['operation']['idempotencyKey'] == 'cold-recovery'
    asyncio.run(exercise())


def test_decision_lane_bounds_queue_and_keeps_cancelled_worker_capacity(setup):
    api, _ = setup
    async def exercise():
        entered = 0
        release = threading.Event()
        lock = threading.Lock()
        def hold():
            nonlocal entered
            with lock:
                entered += 1
            assert release.wait(5)
        tasks = [asyncio.create_task(api._on_decision(hold)) for _ in range(4)]
        try:
            while entered < 4:
                await asyncio.sleep(0)
            tasks[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]
            ran = []
            with pytest.raises(HTTPException) as exc:
                await api._on_decision(lambda: ran.append(True))
            assert exc.value.status_code == 503
            assert exc.value.detail == 'Decision not started: capacity busy'
            assert ran == []
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            # The shielded first worker also must finish before fixture teardown.
            gate, _ = api._DECISION_LIMITERS[asyncio.get_running_loop()]
            while gate._value != 4:
                await asyncio.sleep(0)
    asyncio.run(exercise())


@pytest.fixture
def setup(tmp_path, monkeypatch):
    api = load_module('user_steps_lanes_api', ROOT / 'dashboard' / 'plugin_api.py')
    # The first cold queue read races the default 0.15s service window on slow runners.
    monkeypatch.setattr(api._load('queue_snapshot'), 'SERVICE_S', 2)
    decisions = load_module('user_steps_lanes_decisions', HERE.parent / 'test_decisions.py')
    cards = load_module('user_steps_lanes_cards', ROOT / 'cards.py')
    s = decisions.store(tmp_path)
    s.create(decisions.OWNER, decisions.request())
    mirror = api._load('kanban_mirror').Mirror(api._load('core'), s, boards={})
    mirror.remote.cards = lambda owner: []  # healthy, empty remote membership

    def client():
        app = FastAPI()
        app.state.action_store = s
        app.include_router(api.create_router(
            ledger_dir=tmp_path / 'ledger', state_db=tmp_path / 'state.db', action_store=s,
            owner_resolver=lambda session: dict(decisions.OWNER, storedSessionId=session),
            receiver=cards.DecisionInbox(tmp_path / 'inbox.db'), session_tasks=lambda ids: [],
            kanban_mirror=mirror))
        return TestClient(app)
    return api, client


@pytest.mark.parametrize('lanes', [True, False], ids=['core-lanes', 'core-without-lanes'])
def test_the_polled_reads_run_on_the_feed_lane(setup, monkeypatch, lanes):
    api, client = setup
    seen = []

    async def fake_lane(lane, fn, *args, request=None, deadline=None, **kwargs):
        seen.append((lane, request is not None))
        return await run_in_threadpool(lambda: fn(*args, **kwargs))

    monkeypatch.setattr(api, '_run_in_lane', fake_lane if lanes else None)
    c = client()
    requests = c.get('/requests', params={'session': 'session-a'})
    assert requests.status_code == 200 and len(requests.json()['requests']) == 1
    assert c.get('/steps', params={'session': 'session-a'}).status_code == 200
    cards = c.get('/session-cards', params={'ids': 'session-a'})
    assert cards.status_code == 200 and cards.json() == {'tasks': [], 'includes': ['done', 'archived']}
    assert seen == ([('feed', True)] * 2 if lanes else [])


def test_a_busy_lane_answers_503_with_retry_after(setup, monkeypatch):
    api, client = setup

    async def busy(lane, fn, *args, **kwargs):
        raise HTTPException(503, detail={'error': 'lane_busy', 'lane': lane}, headers={'Retry-After': '2'})

    monkeypatch.setattr(api, '_run_in_lane', busy)
    out = client().get('/steps', params={'session': 'session-a'})
    assert out.status_code == 503 and out.headers['Retry-After'] == '2'


async def wait_until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


def step_ledger(api, tmp_path, monkeypatch):
    core = api._load('core')
    lg = core.Ledger(tmp_path / 'ledger', tmp_path / 'state.db')
    monkeypatch.setattr(core.Ledger, 'root', lambda self, session: 'shared-root')
    with lg.edit('shared-root') as doc:
        doc['steps'] = [
            {'id': 'step-a', 'session': 'session-other', 'text': 'not this session'},
            {'id': 'step-a', 'session': 'session-a', 'text': 'exact match', 'private': 'hidden'},
            {'id': 'step-b', 'session': 'session-a', 'text': 'not this step'},
        ]
    return core


@pytest.mark.parametrize('lanes', [True, False], ids=['core-lanes', 'no-core-lanes'])
def test_passive_step_bypasses_saturated_feed_and_default_pools(setup, tmp_path, monkeypatch, lanes):
    api, client = setup
    step_ledger(api, tmp_path, monkeypatch)

    async def exercise():
        feed_runner = anyio.CapacityLimiter(1)
        async def feed(lane, fn, *args, **kwargs):
            assert lane == 'feed'
            return await anyio.to_thread.run_sync(lambda: fn(*args), limiter=feed_runner)
        monkeypatch.setattr(api, '_run_in_lane', feed if lanes else None)
        default = anyio.to_thread.current_default_thread_limiter()
        old = default.total_tokens
        default.total_tokens = 1
        release = threading.Event()
        entered = [threading.Event(), threading.Event()]
        def hold(index):
            entered[index].set()
            assert release.wait(5)
        blockers = [asyncio.create_task(anyio.to_thread.run_sync(hold, 0)),
                    asyncio.create_task(anyio.to_thread.run_sync(hold, 1, limiter=feed_runner))]
        try:
            await wait_until(lambda: all(e.is_set() for e in entered))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client().app), base_url='http://test') as c:
                response = await asyncio.wait_for(c.get('/step', params={'id': 'step-a', 's': 'session-a'}), 0.5)
                assert response.status_code == 200
                assert response.json() == {'root': 'shared-root', 'step': {
                    'id': 'step-a', 'session': 'session-a', 'text': 'exact match'}}
                assert not release.is_set()
                assert (await c.get('/step', params={'id': 'step-a'})).json() == {'root': None, 'step': None}
                assert (await c.get('/step', params={'id': 'missing', 's': 'session-a'})).json() == {
                    'root': 'shared-root', 'step': None}
        finally:
            release.set()
            await asyncio.gather(*blockers)
            default.total_tokens = old
    asyncio.run(exercise())


def test_passive_step_admission_cancellation_and_decision_isolation(setup, tmp_path, monkeypatch):
    api, client = setup
    monkeypatch.setattr(api, 'RETRY_INTERVAL_S', 0)
    core = step_ledger(api, tmp_path, monkeypatch)
    original = core.Ledger._read
    release = threading.Event()
    entered = []
    lock = threading.Lock()
    def held_read(self, root):
        with lock:
            entered.append(root)
        assert release.wait(8)
        return original(self, root)
    monkeypatch.setattr(core.Ledger, '_read', held_read)
    app = client().app
    view = app.state.action_store.views(
        load_module('step_lane_decisions', HERE.parent / 'test_decisions.py').OWNER)[0]

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
            tasks = [asyncio.create_task(c.get('/step', params={'id': 'step-a', 's': 'session-a'})) for _ in range(4)]
            try:
                await wait_until(lambda: len(entered) == 4)
                tasks[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await tasks[0]
                started = time.monotonic()
                refused = await asyncio.wait_for(c.get('/step', params={'id': 'step-a', 's': 'session-a'}), 1.5)
                assert refused.status_code == 503
                assert refused.headers['Retry-After'] == '1'
                assert refused.json()['detail'] == 'Step read not started: capacity busy'
                assert 0.6 <= time.monotonic() - started < 1.5
                assert len(entered) == 4  # cancelled running worker still owns its slot
                decision = await asyncio.wait_for(c.post('/requests/' + view['requestId'] + '/decisions', json={
                    'session': 'session-a', 'expectedRevision': view['revision'],
                    'choiceId': view['choices'][0]['id'], 'idempotencyKey': 'step-saturated'}), 0.5)
                assert decision.status_code == 200, decision.text
                assert not release.is_set()
            finally:
                release.set()
                await asyncio.gather(*tasks, return_exceptions=True)
            gate, _ = api._STEP_LIMITERS[asyncio.get_running_loop()]
            await wait_until(lambda: gate._value == 4)
            recovered = await c.get('/step', params={'id': 'step-a', 's': 'session-a'})
            assert recovered.status_code == 200 and recovered.json()['step']['text'] == 'exact match'
            assert len(entered) == 5  # the refused body never ran later
    asyncio.run(exercise())
