"""Real FastAPI cache-only contract: cold/degraded reads never wait on gather."""
import threading
import time
from types import SimpleNamespace

from test_swr_latency import _load_api
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_cache_only_cold_and_expired_reads_are_nonblocking(tmp_path, monkeypatch):
    api = _load_api('_inbox_cache_only_contract')
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_store', lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(api, '_watch', lambda: SimpleNamespace(thread=object()))
    entered, release = threading.Event(), threading.Event()

    def gather():
        entered.set()
        assert release.wait(5)
        return {'items': [{'session_id': 'cached'}], 'asks': [], 'asks_ok': True,
                'profile': 'default', 'feed': api.FEED_ID}

    monkeypatch.setattr(api, '_gather_items_payload', gather)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    try:
        start = time.monotonic()
        cold = client.get('/items?cached=1')
        assert time.monotonic() - start < 0.25
        assert cold.status_code == 200
        assert cold.json()['cache_state'] == 'warming'
        assert cold.json()['asks_ok'] is False
        assert entered.wait(1)
        key = api._items_cache_key()
        with api._ITEMS_CACHE_LOCK:
            api._ITEMS_CACHE[key] = (0, {'items': [{'session_id': 'last-good'}], 'asks': [], 'asks_ok': True})
        start = time.monotonic()
        stale = client.get('/items?cached=1').json()
        assert time.monotonic() - start < 0.25
        assert stale['items'][0]['session_id'] == 'last-good'
        assert stale['cache_state'] == 'stale'
    finally:
        release.set()
        deadline = time.monotonic() + 2
        while api._ITEMS_REFRESHING and time.monotonic() < deadline:
            time.sleep(.01)


def test_forced_refresh_burst_coalesces_to_trailing_gather(tmp_path, monkeypatch):
    """SSE-driven ?refresh=1 from N clients must not run N serialized full gathers."""
    api = _load_api('_inbox_forced_coalesce')
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_store', lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(api, '_emit', lambda payload: None)
    calls, first_in, release = [], threading.Event(), threading.Event()

    def gather(include_asks=True):
        calls.append(time.monotonic())
        n = len(calls)
        if n == 1:
            first_in.set()
            assert release.wait(5)
        return {'items': [], 'asks': [], 'asks_ok': True, 'seq': n}

    monkeypatch.setattr(api, '_gather_items_payload', gather)
    key = api._items_cache_key()
    out = []
    threads = [threading.Thread(target=lambda: out.append(_forced(api, key))) for _ in range(6)]
    threads[0].start()
    assert first_in.wait(2)
    for t in threads[1:]:
        t.start()
    time.sleep(.2)  # all five arrive while gather #1 is running
    release.set()
    for t in threads:
        t.join(5)
    assert len(out) == 6
    assert len(calls) == 2, calls  # leader + one shared trailing gather
    assert sorted(o['seq'] for o in out) == [1, 2, 2, 2, 2, 2]  # latecomers never see the pre-arrival gather
    assert _forced(api, key)['seq'] == 3  # a later solo caller still gets a fresh read


def _forced(api, key):
    return api._coalescer().forced(key, lambda: api._invalidate_items_cache(clear=False), api._refresh_items_cache)
