"""SWR latency and generation-guard regression tests for plugins/inbox/dashboard/plugin_api.py."""
from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

HERE = Path(__file__).resolve().parents[1]
API = HERE / "dashboard" / "plugin_api.py"


def _load_api(name: str):
    spec = importlib.util.spec_from_file_location(name, API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_items_swr_latency_and_generation_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    api = _load_api("_inbox_items_swr_guard")
    monkeypatch.setattr(api, "_ITEMS_SWR_ENABLED", True)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    monkeypatch.setattr(api, "_store", lambda: SimpleNamespace(_home=lambda: tmp_path))
    # Prevent background file watcher thread from starting during unit test
    fake_watcher = SimpleNamespace(thread=object(), start=lambda: None, check=lambda: False)
    monkeypatch.setattr(api, "_watch", lambda: fake_watcher)
    # The SWR push is not under test here. The real emit imports core's tui_gateway while the
    # refresh still holds its _ITEMS_REFRESHING slot; on a full core that import can outlast the
    # waits below, so step 4's stale read would never schedule its gated refresh.
    monkeypatch.setattr(api, "_emit", lambda payload: None)

    calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    def _slow_gather():
        nonlocal calls
        calls += 1
        n = calls
        time.sleep(0.35)
        if gate_call_n and n == gate_call_n[0]:
            bg_entered.set()
            assert bg_release.wait(timeout=5.0)
        return {
            "items": [{"session_id": f"s-{n}"}],
            "asks": [],
            "asks_ok": True,
            "social_sessions": [],
            "discussions": {},
            "profile": "default",
            "feed": api.FEED_ID,
            "seq": n,
        }

    monkeypatch.setattr(api, "_gather_items_payload", _slow_gather)

    app = fastapi.FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    # 1. Explicit canonical read populates cache (ordinary cold reads are bounded).
    r1 = client.get("/items?refresh=1")
    assert r1.status_code == 200
    assert r1.json()["seq"] == 1
    assert calls == 1

    # 2. Warm hit returns in < 100 ms without calling fetcher
    t0 = time.monotonic()
    r2 = client.get("/items")
    elapsed_warm = time.monotonic() - t0
    assert r2.status_code == 200
    assert r2.json()["seq"] == 1
    assert elapsed_warm < 0.100, f"warm hit took {elapsed_warm:.3f}s"
    assert calls == 1

    # 3. Stale hit returns in < 100 ms and triggers background refresh
    key = api._items_cache_key()
    with api._ITEMS_CACHE_LOCK:
        ts, payload = api._ITEMS_CACHE[key]
        api._ITEMS_CACHE[key] = (ts - (api._ITEMS_TTL_S + 2.0), payload)

    t0 = time.monotonic()
    r3 = client.get("/items")
    elapsed_stale = time.monotonic() - t0
    assert r3.status_code == 200
    assert r3.json()["seq"] == 1
    assert elapsed_stale < 0.100, f"stale hit took {elapsed_stale:.3f}s"

    # Wait for background refresh to complete and update cached value
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._ITEMS_CACHE_LOCK:
            if key not in api._ITEMS_REFRESHING and api._ITEMS_CACHE.get(key, (0, {}))[1].get("seq") == 2:
                break
        time.sleep(0.01)
    assert client.get("/items").json()["seq"] == 2

    # 4. Generation guard: invalidation during in-flight background refresh prevents stale overwrite
    gate_call_n.append(3)
    with api._ITEMS_CACHE_LOCK:
        ts, payload = api._ITEMS_CACHE[key]
        api._ITEMS_CACHE[key] = (ts - (api._ITEMS_TTL_S + 2.0), payload)

    assert client.get("/items").json()["seq"] == 2
    assert bg_entered.wait(timeout=3.0)

    # Mutation/invalidation happens while call #3 is in flight
    api._invalidate_items_cache()
    bg_release.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._ITEMS_CACHE_LOCK:
            if key not in api._ITEMS_REFRESHING:
                break
        time.sleep(0.01)

    # Stale call #3 must NOT have overwritten the invalidated cache
    with api._ITEMS_CACHE_LOCK:
        assert key not in api._ITEMS_CACHE

    # 5. Bounded cache eviction
    with api._ITEMS_CACHE_LOCK:
        for i in range(api._ITEMS_CACHE_MAX + 10):
            api._ITEMS_CACHE[(f"/home/{i}", "default")] = (float(i), {"seq": i})
        api._cache_support().evict_oldest(api._ITEMS_CACHE, api._ITEMS_CACHE_MAX)
        assert len(api._ITEMS_CACHE) == api._ITEMS_CACHE_MAX
    api._invalidate_items_cache()


def test_vetting_summary_swr_latency_and_generation_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    api = _load_api("_inbox_vetting_swr_guard")
    monkeypatch.setattr(api, "_inbox", lambda profile=None: SimpleNamespace(home=tmp_path))

    async def _noop_changed():
        pass

    monkeypatch.setattr(api, "_changed", _noop_changed)

    calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    class _SlowClient:
        def _request(self, method: str, path: str, *, query=None, body=None):
            nonlocal calls
            if method == "POST":
                return {"ok": True, "run_id": "run-1", "verdict": "agree"}
            calls += 1
            n = calls
            time.sleep(0.35)
            if gate_call_n and n == gate_call_n[0]:
                bg_entered.set()
                assert bg_release.wait(timeout=5.0)
            return {"range": (query or {}).get("range", "6h"), "seq": n}

    fake_aa = SimpleNamespace(
        AuroraAsksError=RuntimeError,
        is_configured=lambda home=None: True,
        default_client=lambda home=None: _SlowClient(),
    )
    monkeypatch.setattr(api, "_aurora_asks", lambda: fake_aa)

    app = fastapi.FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    # 1. Cold miss
    r1 = client.get("/vetting/summary?range=6h")
    assert r1.status_code == 200
    assert r1.json()["seq"] == 1

    # 2. Warm hit < 100 ms
    t0 = time.monotonic()
    r2 = client.get("/vetting/summary?range=6h")
    elapsed_warm = time.monotonic() - t0
    assert r2.status_code == 200
    assert r2.json()["seq"] == 1
    assert elapsed_warm < 0.100, f"warm hit took {elapsed_warm:.3f}s"
    assert calls == 1

    # 3. Stale hit < 100 ms + background refresh updates value
    key = (str(tmp_path.resolve()), "6h")
    with api._VETTING_SUMMARY_CACHE_LOCK:
        ts, payload = api._VETTING_SUMMARY_CACHE[key]
        api._VETTING_SUMMARY_CACHE[key] = (ts - (api._VETTING_SUMMARY_TTL_S + 2.0), payload)

    t0 = time.monotonic()
    r3 = client.get("/vetting/summary?range=6h")
    elapsed_stale = time.monotonic() - t0
    assert r3.status_code == 200
    assert r3.json()["seq"] == 1
    assert elapsed_stale < 0.100, f"stale hit took {elapsed_stale:.3f}s"

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._VETTING_SUMMARY_CACHE_LOCK:
            if key not in api._VETTING_SUMMARY_REFRESHING and api._VETTING_SUMMARY_CACHE.get(key, (0, {}))[1].get("seq") == 2:
                break
        time.sleep(0.01)
    assert client.get("/vetting/summary?range=6h").json()["seq"] == 2

    # 4. Generation guard: POST /vetting/{run_id}/feedback during in-flight refresh prevents stale overwrite
    gate_call_n.append(3)
    with api._VETTING_SUMMARY_CACHE_LOCK:
        ts, payload = api._VETTING_SUMMARY_CACHE[key]
        api._VETTING_SUMMARY_CACHE[key] = (ts - (api._VETTING_SUMMARY_TTL_S + 2.0), payload)

    assert client.get("/vetting/summary?range=6h").json()["seq"] == 2
    assert bg_entered.wait(timeout=3.0)

    fb = client.post("/vetting/run-1/feedback", json={"verdict": "agree"})
    assert fb.status_code == 200
    bg_release.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._VETTING_SUMMARY_CACHE_LOCK:
            if key not in api._VETTING_SUMMARY_REFRESHING:
                break
        time.sleep(0.01)

    with api._VETTING_SUMMARY_CACHE_LOCK:
        assert key not in api._VETTING_SUMMARY_CACHE
    api._invalidate_vetting_summary_cache()


def test_items_swr_background_refresh_pushes_when_asks_change(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    api = _load_api("_inbox_items_swr_push")
    monkeypatch.setattr(api, "_ITEMS_SWR_ENABLED", True)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    monkeypatch.setattr(api, "_store", lambda: SimpleNamespace(_home=lambda: tmp_path))
    fake_watcher = SimpleNamespace(thread=object(), start=lambda: None, check=lambda: False)
    monkeypatch.setattr(api, "_watch", lambda: fake_watcher)

    pushed: list[dict] = []
    monkeypatch.setattr(api, "_emit", lambda payload: pushed.append(dict(payload)))

    asks_state = [[{"id": "ask-1", "card_id": "t_1", "state": "open", "updated_at": "2026-12-09T12:00:00Z"}]]

    def _gather():
        return {
            "items": [],
            "asks": list(asks_state[0]),
            "asks_ok": True,
            "social_sessions": [],
            "discussions": {},
            "profile": "default",
            "feed": api.FEED_ID,
        }

    monkeypatch.setattr(api, "_gather_items_payload", _gather)

    app = fastapi.FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    # Canonical priming caches 1 open ask without a background wakeup.
    # Ordinary cold fills now emit a wakeup for clients that saw warming.
    r1 = client.get("/items?refresh=1")
    assert r1.status_code == 200
    assert len(r1.json()["asks"]) == 1
    assert pushed == []

    # Resolve the ask externally (e.g. via CLI) and age the cache past TTL into SWR window
    asks_state[0] = []
    key = api._items_cache_key()
    with api._ITEMS_CACHE_LOCK:
        ts, payload = api._ITEMS_CACHE[key]
        api._ITEMS_CACHE[key] = (ts - (api._ITEMS_TTL_S + 2.0), payload)

    # Stale hit returns old ask immediately, then background refresh sees 0 asks and pushes plugin.inbox.changed
    r2 = client.get("/items")
    assert r2.status_code == 200
    assert len(r2.json()["asks"]) == 1

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if pushed and key not in api._ITEMS_REFRESHING:
            break
        time.sleep(0.01)

    assert len(pushed) == 1
    assert pushed[0]["reason"] == "swr_changed"
    # Subsequent read gets the refreshed 0-ask payload
    assert client.get("/items").json()["asks"] == []
    api._invalidate_items_cache()


def test_sse_invalidates_warm_asks_without_polling(tmp_path, monkeypatch):
    import io
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    api = _load_api("_inbox_watch_asks")
    pushed = []
    watcher = api._Watch(emit=pushed.append)
    key = (str(tmp_path), "default")
    api._ITEMS_CACHE[key] = (time.monotonic(), {"asks": [{"id": "ask-1"}]})
    stream = api._event_stream(('http://127.0.0.1:1', 'fixture-token'), watcher.notify)
    monkeypatch.setattr(api, '_all_asks', lambda *args: pytest.fail('polling asks'))
    # An external CLI resolution commits a cards invalidation, without an
    # Inbox sidecar change. Keep a bounded stale display but never call it fresh;
    # Desktop's event-driven refresh=1 read still bypasses it.
    stream.consume(io.BytesIO(b'event: change\nid: 1\ndata: {"topic":"cards"}\n\n'))
    assert key in api._ITEMS_CACHE
    assert key in api._ITEMS_DIRTY
    assert pushed == [{"feed": api.FEED_ID, "seq": 1}]


def test_items_swr_hit_isolated_from_wedged_default_executor(tmp_path, monkeypatch):
    import asyncio
    import concurrent.futures

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    api = _load_api("_inbox_items_exec_isolation")
    monkeypatch.setattr(api, "_ITEMS_SWR_ENABLED", True)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    monkeypatch.setattr(api, "_store", lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(api, "_watch", lambda: SimpleNamespace(thread=object(), start=lambda: None))
    monkeypatch.setattr(api, "_emit", lambda payload: None)
    monkeypatch.setattr(
        api,
        "_gather_items_payload",
        lambda *, include_asks=True: {
            "items": [{"session_id": "s-1"}],
            "asks": [],
            "asks_ok": True,
            "social_sessions": [],
            "discussions": {},
            "profile": "default",
            "feed": api.FEED_ID,
        },
    )

    # Warm cache before wedging the default loop executor.
    first = asyncio.run(api.items())
    assert first["items"] == [{"session_id": "s-1"}]

    gate = threading.Event()

    async def _probe_under_wedged_default_executor():
        loop = asyncio.get_running_loop()
        wedged = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="wedged-default")
        loop.set_default_executor(wedged)
        fut = wedged.submit(gate.wait, 5.0)
        try:
            t0 = time.monotonic()
            warm = await api.items()
            warm_elapsed = time.monotonic() - t0
            assert warm["items"] == [{"session_id": "s-1"}]
            assert warm_elapsed < 0.050, f"warm hit blocked on default executor ({warm_elapsed:.3f}s)"

            # Mark cache dirty (SSE invalidation) and verify stale SWR hit still bypasses default executor.
            api._invalidate_items_cache(clear=False, stale=True)
            t1 = time.monotonic()
            stale = await api.items()
            stale_elapsed = time.monotonic() - t1
            assert stale["items"] == [{"session_id": "s-1"}]
            assert stale_elapsed < 0.050, f"stale hit blocked on default executor ({stale_elapsed:.3f}s)"
        finally:
            gate.set()
            fut.result(timeout=2.0)
            wedged.shutdown(wait=True)

    asyncio.run(_probe_under_wedged_default_executor())
    api._invalidate_items_cache()

