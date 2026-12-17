"""REST tests: the root dashboard lists and acts on messages posted by named profiles.

Run: PYTHONPATH=<hermes-agent> uv run --python 3.11 --with pytest --with ruamel.yaml --with pyyaml \
     --with python-dotenv --with fastapi --with httpx python -m pytest -q -p no:cacheprovider plugins/inbox/tests
"""
import importlib.util
from pathlib import Path

import pytest

# Store-backed tests select core individually; latency contracts also run in public CI.

HERE = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(tmp_path, monkeypatch, no_inbox_watcher_leaks):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    spec = importlib.util.spec_from_file_location("_inbox_api_test", HERE / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    app = fastapi.FastAPI()
    app.include_router(api.router)
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from ask_fixtures import register_test_posters
    register_test_posters(tmp_path)
    yield TestClient(app), api, tmp_path
    # GET /items starts real background watchers. Join before monkeypatch restores
    # HERMES_HOME: otherwise a later CP test can capture this test's watermark query.
    for watcher in api.WATCHES.values():
        watcher.stop.set()
    for watcher in api.WATCHES.values():
        if watcher.thread is not None:
            watcher.thread.join(timeout=2)
            assert not watcher.thread.is_alive()


@pytest.mark.needs_core
def test_root_lists_profile_items_and_accepts_them_by_profile(client):
    c, api, root = client
    st = api._store()
    prof = root / "profiles" / "alpha-follow"
    prof.mkdir(parents=True)
    from ask_fixtures import ASK, register_test_posters
    register_test_posters(prof)
    a = st.Inbox.for_home(prof).post("Reply in thread?", "who asked what", "post it", key="slack:C1:1.0:x", poster="t", ask=ASK)
    b = st.Inbox().post("Root item", "b", "do", poster="t", ask=ASK)
    items = {i["session_id"]: i for i in c.get("/items").json()["items"]}
    assert items[a["session_id"]]["profile"] == "alpha-follow"
    assert items[b["session_id"]]["profile"] == "default"
    assert c.post(f"/items/{a['session_id']}/accept").status_code == 404  # wrong profile
    r = c.post(f"/items/{a['session_id']}/accept?profile=alpha-follow")
    assert r.status_code == 200 and r.json()["accept_prompt"] == "post it"
    assert a["session_id"] not in {i["session_id"] for i in c.get("/items").json()["items"]}
    assert c.post(f"/items/{b['session_id']}/archive").json() == {"ok": True}
    assert c.get("/items/x?profile=../etc").status_code == 400


@pytest.mark.needs_core
def test_rest_post_passes_prompt_label(client):
    c, api, root = client
    r = c.post("/items", json={"title": "t", "body": "b", "accept_prompt": "the whole long prompt", "poster": "t", "ask": __import__("ask_fixtures").ASK,
                               "prompt_label": "stop the idle box"})
    assert r.status_code == 200, r.text
    from hermes_state import SessionDB
    db = SessionDB(db_path=root / "state.db")
    try:
        content = db.get_messages(r.json()["session_id"])[0]["content"]
    finally:
        db.close()
    assert "**Do it:** stop the idle box" in content and "the whole long prompt" not in content


@pytest.mark.parametrize('state', ['cold', 'expired', 'dirty'])
def test_ordinary_items_bounds_slow_upstream_wait(tmp_path, monkeypatch, state):
    import threading
    import time
    from types import SimpleNamespace
    from test_swr_latency import _load_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = _load_api('_inbox_bounded_' + state)
    monkeypatch.setattr(api, '_ITEMS_SWR_ENABLED', True)
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_store', lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(api, '_watch', lambda: SimpleNamespace(thread=object()))
    monkeypatch.setattr(api, '_emit', lambda payload: None)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def gather():
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return {'items': [{'session_id': 'new'}], 'asks': [], 'asks_ok': True,
                'social_sessions': [], 'discussions': {}, 'profile': 'default', 'feed': api.FEED_ID}

    monkeypatch.setattr(api, '_gather_items_payload', gather)
    key = api._items_cache_key()
    if state != 'cold':
        api._ITEMS_CACHE[key] = (time.monotonic() - (121 if state == 'expired' else 0),
                                 {'items': [{'session_id': 'old'}], 'asks': [], 'asks_ok': True})
        api._invalidate_items_cache(clear=False, stale=True)
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    try:
        elapsed = []
        for _ in range(20):
            start = time.monotonic()
            response = c.get('/items')
            elapsed.append(time.monotonic() - start)
            assert response.status_code == 200
            data = response.json()
            assert data['items'] == ([] if state == 'cold' else [{'session_id': 'old'}])
        assert sorted(elapsed)[18] < .5, elapsed
        assert entered.wait(1)
        assert len(calls) == 1
    finally:
        release.set()
        deadline = time.monotonic() + 3
        while api._ITEMS_REFRESHING and time.monotonic() < deadline:
            time.sleep(.01)
    assert c.get('/items').json()['items'] == [{'session_id': 'new'}]


def test_items_watch_start_does_not_delay_first_response(tmp_path, monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from test_swr_latency import _load_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = _load_api('_inbox_watch_budget')
    monkeypatch.setattr(api, '_ITEMS_SWR_ENABLED', True)
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_store', lambda: SimpleNamespace(_home=lambda: tmp_path))
    entered, release, done = threading.Event(), threading.Event(), threading.Event()

    def start():
        entered.set()
        try:
            assert release.wait(3)
        finally:
            done.set()

    monkeypatch.setattr(api, '_watch', lambda: SimpleNamespace(thread=None, start=start))
    monkeypatch.setattr(api, '_gather_items_payload', lambda: {'items': [], 'asks': []})
    monkeypatch.setattr(api, '_emit', lambda payload: None)
    app = FastAPI()
    app.include_router(api.router)
    try:
        t0 = time.monotonic()
        response = TestClient(app).get('/items')
        assert response.status_code == 200
        assert time.monotonic() - t0 < .5
        assert entered.wait(1)
    finally:
        release.set()
        assert done.wait(2)


def test_items_background_generation_and_forced_freshness(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from test_swr_latency import _load_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = _load_api('_inbox_read_generation')
    monkeypatch.setattr(api, '_ITEMS_SWR_ENABLED', True)
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_store', lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(api, '_watch', lambda: SimpleNamespace(thread=object()))
    pushes = []
    monkeypatch.setattr(api, '_emit', pushes.append)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def gather(include_asks=True):
        calls.append(include_asks)
        n = len(calls)
        if n == 1:
            entered.set()
            assert release.wait(3)
        return {'items': [{'session_id': str(n)}], 'asks': [], 'asks_skipped': not include_asks}

    monkeypatch.setattr(api, '_gather_items_payload', gather)
    key = api._items_cache_key()
    first = api._schedule_items_refresh(key, prev_payload={})
    assert entered.wait(1)
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    try:
        api._invalidate_items_cache()
        assert c.get('/items').json()['items'] == [{'session_id': '2'}]
        release.set()
        first.result(2)
        assert api._ITEMS_CACHE[key][1]['items'] == [{'session_id': '2'}]
        # An explicit refresh cannot reuse either the old or new background read.
        assert c.get('/items?refresh=1').json()['items'] == [{'session_id': '3'}]
        assert c.get('/items?include_asks=0').json()['asks_skipped'] is True
        assert calls == [True, True, True, False]
        assert pushes  # initial cold result must wake a client that saw warming
    finally:
        release.set()
        first.result(2)
