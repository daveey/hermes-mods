"""Real queue HTTP admission must never wait for mutable preparation."""
import asyncio
import threading
import time

import httpx
import pytest
from fastapi import FastAPI
from test_withdrawal import ROOT, OWNER, load_module


def setup(tmp_path):
    from test_kanban_mirror import fixture
    mirror, store, path, _ = fixture(tmp_path)
    api = load_module('bounded_queue_api', ROOT / 'dashboard' / 'plugin_api.py')
    api.RETRY_INTERVAL_S = 0
    router = api.create_router(ledger_dir=tmp_path / 'ledger', state_db=tmp_path / 'missing.db',
        action_store=store, owner_resolver=lambda sid: dict(OWNER, storedSessionId=sid),
        kanban_boards=[('default', path)], kanban_mirror=mirror, queue_scope_resolver=lambda: 'fixture')
    app = FastAPI()
    app.include_router(router)
    return api, router, app, mirror


def test_queue_get_does_not_wait_for_blocked_cold_refresh(tmp_path):
    api, router, app, mirror = setup(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def blocked(*args):
        calls.append(args)
        entered.set()
        assert release.wait(10)
    mirror.reconcile_queue = blocked
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                start = time.monotonic()
                response = await asyncio.wait_for(client.get('/requests?session=session-a'), 1)
                assert time.monotonic() - start < 1
                assert response.status_code == 503
                assert 'requests' not in response.json()
                assert response.headers['retry-after']
                assert await asyncio.to_thread(entered.wait, 1)
                for _ in range(6):
                    response = await asyncio.wait_for(client.get('/requests?session=session-a'), 1)
                    assert response.status_code == 503
                assert len(calls) == 1
            finally:
                release.set()
                await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_six_blocked_refresh_reads_keep_last_snapshot_and_bindings(tmp_path, monkeypatch):
    api, router, app, mirror = setup(tmp_path)
    queue = router.queue
    expected = {'requests': [{'owner': OWNER, 'requestId': 'frozen-request', 'revision': 7,
                              'choices': [{'id': 'choice-C', 'label': 'Keep'}]}]}
    def seed(session, phase):
        return {False: expected, True: expected}
    queue.prepare = seed
    entered, release = threading.Event(), threading.Event()
    calls = []
    def blocked(session, phase):
        phase('migration_chat')
        calls.append(session)
        entered.set()
        assert release.wait(10)
        return seed(session, phase)
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                first = await client.get('/requests?session=session-a')
                assert first.status_code == 200
                assert first.json() == expected
                assert await asyncio.to_thread(queue.idle, 5)
                queue.prepare = blocked
                # Six simultaneous real HTTP handlers cannot accumulate six
                # synchronous refreshes. One held owner refresh, last bytes safe.
                started = time.monotonic()
                cohort = await asyncio.gather(*(client.get('/requests?session=session-a') for _ in range(6)))
                assert time.monotonic() - started < 1
                assert entered.is_set() and calls == ['session-a']
                assert all(r.status_code == 200 and r.json() == expected for r in cohort)
                next_read = await asyncio.wait_for(client.get('/requests?session=session-a'), 1)
                assert next_read.status_code == 200 and next_read.json() == expected
                # Age is capture-start age, never renewed by a held refresher.
                module = api._load('queue_snapshot')
                monkeypatch.setattr(module, 'TTL_S', 0)
                stale = await client.get('/requests?session=session-a')
                assert stale.status_code == 503 and 'requests' not in stale.json()
                other = await client.get('/requests?session=session-b')
                assert other.status_code == 503 and 'requests' not in other.json()
            finally:
                release.set()
                assert await asyncio.to_thread(queue.idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_failed_refresh_is_not_empty_success_and_recovers(tmp_path):
    api, router, app, mirror = setup(tmp_path)
    def fail(*args):
        raise OSError('unavailable source')
    router.queue.prepare = fail
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                bad = await client.get('/requests?session=session-a')
                assert bad.status_code == 503 and bad.json()['detail']['reason'] == 'refresh_failed'
                assert 'requests' not in bad.json()
                assert await asyncio.to_thread(router.queue_idle, 5)
                router.queue.prepare = lambda *args: {False: {'requests': []}, True: {'requests': []}}
                good = await client.get('/requests?session=session-a')
                assert good.status_code == 200 and good.json() == {'requests': []}
            finally:
                assert await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_snapshot_worker_start_failure_can_be_kicked_again(tmp_path, monkeypatch):
    api, router, app, mirror = setup(tmp_path)
    scheduler = router.queue.scheduler
    real_thread = scheduler.threading.Thread
    class Refused:
        def __init__(self, *args, **kwargs):
            pass
        def start(self):
            raise RuntimeError('fixture thread start refusal')
    router.queue.prepare = lambda *args: {False: {'requests': []}, True: {'requests': []}}
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                response = await client.get('/requests?session=session-a')
                assert response.status_code == 200
                assert await asyncio.to_thread(router.queue_idle, 5)
                monkeypatch.setattr(scheduler.threading, 'Thread', Refused)
                await client.get('/requests?session=session-b')
                monkeypatch.setattr(scheduler.threading, 'Thread', real_thread)
                recovered = await client.get('/requests?session=session-b')
                assert recovered.status_code == 200
            finally:
                monkeypatch.setattr(scheduler.threading, 'Thread', real_thread)
                assert await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_scheduler_lock_never_blocks_snapshot_and_reload_shares_custody(tmp_path):
    api, router, app, mirror = setup(tmp_path)
    queue = router.queue
    queue.prepare = lambda *args: {False: {'requests': []}, True: {'requests': []}}
    locked, release = threading.Event(), threading.Event()
    def holder():
        with queue.scheduler._BACKGROUND_LOCK:
            locked.set()
            assert release.wait(10)
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            thread = None
            try:
                assert (await client.get('/requests?session=session-a')).status_code == 200
                assert await asyncio.to_thread(queue.idle, 5)
                thread = threading.Thread(target=holder)
                thread.start()
                assert await asyncio.to_thread(locked.wait, 1)
                response = await asyncio.wait_for(client.get('/requests?session=session-a'), 1)
                assert response.status_code == 200
                previous = api._load('queue_snapshot')
                current = load_module(previous.__name__, ROOT / 'queue_snapshot.py')
                replacement = current.Queue(queue.scope, queue.prepare, queue.scheduler, queue.dispatch)
                old_key, old_entry = queue.lookup('session-a')
                new_key, new_entry = replacement.lookup('session-a')
                assert old_key == new_key and old_entry is new_entry
                release.set()
                again = await client.get('/requests?session=session-a')
                assert again.status_code == 200
            finally:
                release.set()
                if thread:
                    await asyncio.to_thread(thread.join, 2)
                    assert not thread.is_alive()
                assert await asyncio.to_thread(queue.idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


@pytest.mark.parametrize('resource', ['loader', 'outbox', 'thread_start'])
def test_queue_get_never_waits_for_registration_or_startup(tmp_path, monkeypatch, resource):
    api, router, app, mirror = setup(tmp_path)
    router.queue.prepare = lambda *args: {False: {'requests': []}, True: {'requests': []}}
    held, release = threading.Event(), threading.Event()
    runtime = api._load('outbox')
    lock = api._LOAD_LOCK if resource == 'loader' else runtime._LOCK
    def holder():
        with lock:
            held.set()
            release.wait(5)
    original = threading.Thread.start
    thread = threading.Thread(target=holder) if resource != 'thread_start' else None
    if thread:
        thread.start()
        assert held.wait(1)
    else:
        def delayed_start(self):
            if self.name == 'user-steps-card-pass':
                held.set()
                release.wait(5)
            return original(self)
        monkeypatch.setattr(threading.Thread, 'start', delayed_start)
    # Watchdog permits the RED probe to exit even if it blocks the event loop.
    watchdog = threading.Timer(1.2, release.set)
    if resource == 'thread_start':
        original(watchdog)
    else:
        watchdog.start()
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                start = time.monotonic()
                response = await client.get('/requests?session=session-a')
                assert time.monotonic() - start < 1
                assert response.status_code in (200, 503)
                if response.status_code == 503:
                    assert 'requests' not in response.json()
            finally:
                release.set()
                await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    try:
        asyncio.run(scenario())
    finally:
        release.set()
        watchdog.cancel()
        if thread:
            thread.join(2)


def test_scheduler_reload_retains_two_worker_bound(tmp_path):
    from types import SimpleNamespace
    api, router, app, mirror = setup(tmp_path)
    old = router.queue.scheduler
    release = threading.Event()
    entered = [threading.Event() for _ in range(3)]
    def blocked(index):
        def run(*args):
            entered[index].set()
            assert release.wait(10)
        return run
    new = old
    try:
        for i in range(2):
            old._schedule(SimpleNamespace(_reconcile_local=blocked(i)), {'id': str(i)}, ('local',))
        assert entered[0].wait(1) and entered[1].wait(1)
        new = load_module(old.__name__, ROOT / 'kanban_mirror.py')
        new._schedule(SimpleNamespace(_reconcile_local=blocked(2)), {'id': 'new'}, ('local',))
        assert not entered[2].wait(.2)
    finally:
        release.set()
        assert old._background_idle(5) and new._background_idle(5)
        router.stop_delivery()
    assert entered[2].is_set()


@pytest.mark.parametrize('failure', [ImportError, OSError, None], ids=['missing-import', 'partial-source', 'deferred'])
def test_unavailable_remote_preserves_local_queue_without_certifying_remote(tmp_path, monkeypatch, failure):
    api, router, app, mirror = setup(tmp_path)
    original = mirror.remote.reconcile
    def missing(owner):
        if failure is not None:
            raise failure('fixture remote adapter unavailable')
        return False
    monkeypatch.setattr(mirror.remote, 'reconcile', missing)
    monkeypatch.setattr(api._load('queue_snapshot'), 'SERVICE_S', 2)  # availability test, not a latency test
    # Freshness marks are process-global per owner: a background pass a previous test left running must
    # neither pre-certify nor later re-certify this owner. Drain it, then fence its start time.
    scheduler = router.queue.scheduler
    assert scheduler._background_idle(10)
    scheduler._clear_remote_fresh(scheduler.encoded(OWNER))
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                response = await client.get('/requests?session=session-a')
                assert response.status_code == 200, response.text
                assert response.json()['requests']
                assert response.json()['availability'] == {
                    'state': 'partial', 'remote_cards': 'unavailable', 'unavailableRequestIds': []}
                assert await asyncio.to_thread(router.queue_idle, 5)
                assert not router.queue.scheduler._remote_fresh(
                    router.queue.scheduler.encoded(OWNER), 60)
                monkeypatch.setattr(mirror.remote, 'reconcile', original)
                monkeypatch.setattr(mirror.remote, 'snapshots', lambda owner: [])
                recovered = await client.get('/requests?session=session-a')
                assert recovered.status_code == 200, recovered.text
                assert recovered.json()['requests']
                assert 'availability' not in recovered.json()
            finally:
                assert await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_core_free_host_remote_reader_import_error_is_not_deferral(tmp_path):
    """No remote reader (ImportError) is the base clean no-op: the panel producer must not see a deferral."""
    from test_kanban_mirror import fixture
    mirror, store, path, _ = fixture(tmp_path)
    def no_reader(owner):
        raise ImportError('no remote reader in this core')
    mirror.remote.cards = no_reader
    assert mirror.remote.reconcile(OWNER) is not False
    mirror.reconcile_panel(OWNER)
    mirror.reconcile(OWNER, strict=True)


def test_partial_capture_names_only_bound_remote_requests(tmp_path, monkeypatch):
    import json
    from test_remote_card_courier import remote_row
    api, router, app, mirror = setup(tmp_path)
    monkeypatch.setattr(api, 'FEED_FRESH_S', 0)
    monkeypatch.setattr(api._load('queue_snapshot'), 'SERVICE_S', 2)
    mirror.remote.cards = lambda owner: []
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                local = await client.get('/requests?session=session-a')
                assert local.status_code == 200, local.text
                assert await asyncio.to_thread(router.queue_idle, 5)
                local_id = local.json()['requests'][0]['requestId']
                hr = json.loads(mirror.binding(OWNER, local_id)['snapshot'])['ask']
                mirror.remote.cards = lambda owner: [remote_row(hr)]
                full = await client.get('/requests?session=session-a')
                assert full.status_code == 200, full.text
                assert await asyncio.to_thread(router.queue_idle, 5)
                remote_ids = [r['requestId'] for r in full.json()['requests'] if r['requestId'] != local_id]
                assert len(remote_ids) == 1
                def unavailable(owner):
                    raise OSError('fixture source partial')
                mirror.remote.cards = unavailable
                partial = await client.get('/requests?session=session-a')
                assert partial.status_code == 200, partial.text
                assert partial.json()['availability']['unavailableRequestIds'] == remote_ids
                assert {r['requestId'] for r in partial.json()['requests']} == {local_id, *remote_ids}
            finally:
                assert await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_stale_dispatch_hint_cannot_replay_completed_capture(tmp_path, monkeypatch):
    api, router, app, mirror = setup(tmp_path)
    queue = router.queue
    kicks, work, captures = [], [], []
    async def dispatch(fn):
        kicks.append(fn)
    def schedule(adapter, ticket, passes, **kwargs):
        work.append(adapter._reconcile_local)
        return True
    queue.dispatch = dispatch
    monkeypatch.setattr(queue.scheduler, '_schedule', schedule)
    def prepare(*args):
        captures.append(True)
        return {False: {'requests': []}, True: {'requests': []}}
    queue.prepare = prepare
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await client.get('/requests?session=session-a')
            assert len(kicks) == 1
            kicks[0]()
            assert len(work) == 1
            work[0](None, False)
            kicks[0]()  # a dispatch saved before publication arrives late
            assert len(work) == 1
            work[0](None, False)  # a duplicated scheduler callback is inert too
            assert captures == [True]
    asyncio.run(scenario())


def test_refused_dispatch_does_not_permanently_fill_registry(tmp_path, monkeypatch):
    api, router, app, mirror = setup(tmp_path)
    module = api._load('queue_snapshot')
    monkeypatch.setattr(module, '_ENTRIES', {})
    monkeypatch.setattr(module, 'MAX_OWNERS', 2)
    async def refused(fn):
        raise RuntimeError('fixture dispatch admission refused')
    router.queue.dispatch = refused
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for session in ('one', 'two', 'three'):
                response = await client.get('/requests', params={'session': session})
                assert response.status_code == 503
                assert response.json()['detail']['reason'] != 'capacity'
                assert not any(entry['running'] for entry in module._ENTRIES.values())
    asyncio.run(scenario())


def test_unknown_session_preserves_original_404_detail(tmp_path, monkeypatch):
    from fastapi import HTTPException
    api, router, app, mirror = setup(tmp_path)
    def missing(*args):
        raise HTTPException(404, 'Unknown stored session on this profile')
    router.queue.prepare = missing
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/requests?session=unknown')
            assert response.status_code == 404
            assert 'retry-after' not in response.headers
            assert response.json() == {'detail': 'Unknown stored session on this profile'}
            assert await asyncio.to_thread(router.queue_idle, 5)
    asyncio.run(scenario())


def test_deferred_compatibility_producer_is_unavailable(tmp_path):
    api, router, app, mirror = setup(tmp_path)
    mirror.reconcile_queue = None
    mirror.reconcile = lambda *args, **kwargs: False
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                response = await client.get('/requests?session=session-a')
                assert response.status_code == 503 and 'requests' not in response.json()
            finally:
                await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())


def test_custom_resolver_without_principal_scope_never_reuses_prior_owner_bytes(tmp_path):
    import contextvars
    from test_kanban_mirror import fixture
    principal = contextvars.ContextVar('queue_test_principal', default='owner-a')
    mirror, store, path, _ = fixture(tmp_path)
    api = load_module('unscoped_principal_queue_api', ROOT / 'dashboard' / 'plugin_api.py')
    api.RETRY_INTERVAL_S = 0
    router = api.create_router(ledger_dir=tmp_path / 'ledger', state_db=tmp_path / 'missing.db',
        action_store=store, owner_resolver=lambda sid: dict(OWNER, storedSessionId=sid),
        kanban_mirror=mirror, kanban_boards=[('default', path)])
    app = FastAPI()
    app.include_router(router)
    release = threading.Event()
    def prepare(session, phase):
        if principal.get() == 'owner-b':
            assert release.wait(10)
        row = {'requests': [{'owner': principal.get()}]}
        return {False: row, True: row}
    router.queue.prepare = prepare
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            try:
                first = await client.get('/requests?session=session-a')
                assert first.status_code == 200 and first.json()['requests'][0]['owner'] == 'owner-a'
                assert await asyncio.to_thread(router.queue_idle, 5)
                token = principal.set('owner-b')
                try:
                    second = await asyncio.wait_for(client.get('/requests?session=session-a'), 1)
                    assert second.status_code == 503 and 'requests' not in second.json()
                finally:
                    principal.reset(token)
            finally:
                release.set()
                assert await asyncio.to_thread(router.queue_idle, 5)
                await asyncio.to_thread(router.stop_delivery)
    asyncio.run(scenario())
