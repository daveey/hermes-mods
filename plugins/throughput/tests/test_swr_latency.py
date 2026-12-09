"""SWR latency and generation-guard regression tests for plugins/throughput/dashboard/plugin_api.py."""
from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


@pytest.fixture
def api(local_api_stores):
    spec = importlib.util.spec_from_file_location("throughput_swr_guard_under_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    local_api_stores(mod.pkg())
    return mod


def test_series_swr_latency_and_generation_guard(api, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub"})
    monkeypatch.setattr(api, "note_interest", lambda keys=(): None)

    calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    def _slow_build(range_key, by="gateway"):
        nonlocal calls
        calls += 1
        n = calls
        time.sleep(0.35)
        if gate_call_n and n == gate_call_n[0]:
            bg_entered.set()
            assert bg_release.wait(timeout=5.0)
        return {"range": range_key, "by": by, "seq": n}

    monkeypatch.setattr(api, "build", _slow_build)
    app = fastapi.FastAPI()
    app.include_router(api.router, prefix="/p")
    client = TestClient(app)

    # 1. Cold miss
    assert client.get("/p/v1/series?range=6h").json()["seq"] == 1
    assert calls == 1

    # 2. Warm hit < 100 ms
    t0 = time.monotonic()
    assert client.get("/p/v1/series?range=6h").json()["seq"] == 1
    assert time.monotonic() - t0 < 0.100
    assert calls == 1

    # 3. Stale hit < 100 ms + background refresh updates cached value
    with api._lock:
        ts, payload = api._cache["6h"]
        api._cache["6h"] = (ts - (api.CACHE_S + 2.0), payload)

    t0 = time.monotonic()
    assert client.get("/p/v1/series?range=6h").json()["seq"] == 1
    assert time.monotonic() - t0 < 0.100

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._lock:
            if "6h" not in api._SERIES_REFRESHING and api._cache.get("6h", (0, {}))[1].get("seq") == 2:
                break
        time.sleep(0.01)
    assert client.get("/p/v1/series?range=6h").json()["seq"] == 2

    # 4. Generation guard: invalidation while background refresh is in flight prevents stale overwrite
    gate_call_n.append(3)
    with api._lock:
        ts, payload = api._cache["6h"]
        api._cache["6h"] = (ts - (api.CACHE_S + 2.0), payload)

    assert client.get("/p/v1/series?range=6h").json()["seq"] == 2
    assert bg_entered.wait(timeout=3.0)

    api._invalidate_value_cache()
    bg_release.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._lock:
            if "6h" not in api._SERIES_REFRESHING:
                break
        time.sleep(0.01)

    with api._lock:
        assert "6h" not in api._cache


def test_value_swr_latency_and_generation_guard(api, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub"})
    monkeypatch.setattr(api, "note_interest", lambda keys=(): None)

    calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    def _slow_value_build(range_key, now=None):
        nonlocal calls
        calls += 1
        n = calls
        time.sleep(0.35)
        if gate_call_n and n == gate_call_n[0]:
            bg_entered.set()
            assert bg_release.wait(timeout=5.0)
        return {"range": range_key, "seq": n}

    monkeypatch.setattr(api, "value_build", _slow_value_build)
    app = fastapi.FastAPI()
    app.include_router(api.router, prefix="/p")
    client = TestClient(app)

    # 1. Cold miss
    assert client.get("/p/v1/value?range=6h").json()["seq"] == 1
    assert calls == 1

    # 2. Warm hit < 100 ms
    t0 = time.monotonic()
    assert client.get("/p/v1/value?range=6h").json()["seq"] == 1
    assert time.monotonic() - t0 < 0.100
    assert calls == 1

    # 3. Stale hit < 100 ms + background refresh updates cached value
    key = "value|6h"
    with api._lock:
        ts, payload = api._cache[key]
        api._cache[key] = (ts - (api._VALUE_TTL_S + 2.0), payload)

    t0 = time.monotonic()
    assert client.get("/p/v1/value?range=6h").json()["seq"] == 1
    assert time.monotonic() - t0 < 0.100

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._lock:
            if key not in api._VALUE_REFRESHING and api._cache.get(key, (0, {}))[1].get("seq") == 2:
                break
        time.sleep(0.01)
    assert client.get("/p/v1/value?range=6h").json()["seq"] == 2

    # 4. Generation guard: invalidation while background refresh is in flight prevents stale overwrite
    gate_call_n.append(3)
    with api._lock:
        ts, payload = api._cache[key]
        api._cache[key] = (ts - (api._VALUE_TTL_S + 2.0), payload)

    assert client.get("/p/v1/value?range=6h").json()["seq"] == 2
    assert bg_entered.wait(timeout=3.0)

    api._invalidate_value_cache()
    bg_release.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._lock:
            if key not in api._VALUE_REFRESHING:
                break
        time.sleep(0.01)

    with api._lock:
        assert key not in api._cache


def test_watch_swr_latency_and_generation_guard(api, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub"})
    api._services()

    t_calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    def _slow_throttle(now=None, interest=True):
        nonlocal t_calls
        t_calls += 1
        n = t_calls
        time.sleep(0.35)
        if gate_call_n and n == gate_call_n[0]:
            bg_entered.set()
            assert bg_release.wait(timeout=5.0)
        return {"percent": n * 10, "seq": n, "feed": api.FEED_ID}

    def _slow_build(range_key, by="gateway"):
        time.sleep(0.35)
        return {"range": range_key, "by": by, "ok": True}

    def _slow_value(range_key, now=None):
        time.sleep(0.35)
        return {"range": range_key, "ok": True}

    monkeypatch.setattr(api, "throttle_payload", _slow_throttle)
    monkeypatch.setattr(api, "build", _slow_build)
    monkeypatch.setattr(api, "value_build", _slow_value)

    app = fastapi.FastAPI()
    app.include_router(api.router, prefix="/p")
    with TestClient(app) as client:
        body = {"series": [{"range": "6h", "by": "gateway"}], "advisory": True}
        # 1. Cold miss populates throttle, series, and value caches
        r1 = client.post("/p/v1/watch", json=body)
        assert r1.status_code == 200
        assert r1.json()["throttle"]["seq"] == 1

        # 2. Warm hit returns in < 100 ms
        t0 = time.monotonic()
        r2 = client.post("/p/v1/watch", json=body)
        elapsed_warm = time.monotonic() - t0
        assert r2.status_code == 200
        assert r2.json()["throttle"]["seq"] == 1
        assert elapsed_warm < 0.100, f"warm /v1/watch took {elapsed_warm:.3f}s"

        # 3. Stale hit returns in < 100 ms and refreshes throttle in background
        tkey = api._throttle_cache_key()
        with api._THROTTLE_CACHE_LOCK:
            ts, payload, ref_p, hub_sig = api._THROTTLE_CACHE[tkey]
            api._THROTTLE_CACHE[tkey] = (ts - (api._THROTTLE_TTL_S + 2.0), payload, ref_p, hub_sig)
        with api._lock:
            for k, ttl in (("6h", api.CACHE_S), ("value|6h", api._VALUE_TTL_S)):
                ts, payload = api._cache[k]
                api._cache[k] = (ts - (ttl + 2.0), payload)

        t0 = time.monotonic()
        r3 = client.post("/p/v1/watch", json=body)
        elapsed_stale = time.monotonic() - t0
        assert r3.status_code == 200
        assert r3.json()["throttle"]["seq"] == 1
        assert elapsed_stale < 0.100, f"stale /v1/watch took {elapsed_stale:.3f}s"

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with api._THROTTLE_CACHE_LOCK:
                if tkey not in api._THROTTLE_REFRESHING and api._THROTTLE_CACHE[tkey][1]["seq"] == 2:
                    break
            time.sleep(0.01)
        assert client.post("/p/v1/watch", json=body).json()["throttle"]["seq"] == 2

        # 4. Generation guard: bump _THROTTLE_GEN while background refresh is in flight
        gate_call_n.append(3)
        with api._THROTTLE_CACHE_LOCK:
            ts, payload, ref_p, hub_sig = api._THROTTLE_CACHE[tkey]
            api._THROTTLE_CACHE[tkey] = (ts - (api._THROTTLE_TTL_S + 2.0), payload, ref_p, hub_sig)

        assert client.post("/p/v1/watch", json=body).json()["throttle"]["seq"] == 2
        assert bg_entered.wait(timeout=3.0)

        with api._THROTTLE_CACHE_LOCK:
            api._THROTTLE_GEN += 1
            api._THROTTLE_CACHE[tkey] = (time.monotonic(), {"percent": 99, "seq": 99, "feed": api.FEED_ID}, ref_p, hub_sig)
        bg_release.set()

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with api._THROTTLE_CACHE_LOCK:
                if tkey not in api._THROTTLE_REFRESHING:
                    break
            time.sleep(0.01)

        assert client.post("/p/v1/watch", json=body).json()["throttle"]["seq"] == 99

# Consumer tests inject an explicit reference CP backend; production is Aurora-only.
import pytest as _pytest
pytestmark = _pytest.mark.usefixtures("sqlite_stores")
