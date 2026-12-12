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
