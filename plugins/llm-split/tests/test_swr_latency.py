"""SWR latency and generation-guard regression tests for plugins/llm-split/dashboard/plugin_api.py."""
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


def test_split_swr_latency_and_generation_guard(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("llm_split_swr_guard_under_test", API)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    c = api.core()
    monkeypatch.setattr(c, "hermes_root", lambda: tmp_path)

    calls = 0
    bg_entered = threading.Event()
    bg_release = threading.Event()
    gate_call_n: list[int] = []

    def _slow_snapshot(root):
        nonlocal calls
        calls += 1
        n = calls
        time.sleep(0.35)
        if gate_call_n and n == gate_call_n[0]:
            bg_entered.set()
            assert bg_release.wait(timeout=5.0)
        return {"mode": "auto", "seq": n, "pools": []}

    def _fake_apply(root, mode, share):
        return {"mode": mode, "seq": 99, "share": share, "pools": []}

    monkeypatch.setattr(c, "snapshot", _slow_snapshot)
    monkeypatch.setattr(c, "apply", _fake_apply)

    app = fastapi.FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    # 1. Cold miss
    r1 = client.get("/v1/split")
    assert r1.status_code == 200
    assert r1.json()["seq"] == 1
    assert calls == 1

    # 2. Warm hit < 100 ms
    t0 = time.monotonic()
    r2 = client.get("/v1/split")
    elapsed_warm = time.monotonic() - t0
    assert r2.status_code == 200
    assert r2.json()["seq"] == 1
    assert elapsed_warm < 0.100, f"warm hit took {elapsed_warm:.3f}s"
    assert calls == 1

    # 3. Stale hit < 100 ms + background refresh updates cached value
    key = str(tmp_path.resolve())
    with api._SPLIT_CACHE_LOCK:
        ts, payload = api._SPLIT_CACHE[key]
        api._SPLIT_CACHE[key] = (ts - (api._SPLIT_TTL_S + 2.0), payload)

    t0 = time.monotonic()
    r3 = client.get("/v1/split")
    elapsed_stale = time.monotonic() - t0
    assert r3.status_code == 200
    assert r3.json()["seq"] == 1
    assert elapsed_stale < 0.100, f"stale hit took {elapsed_stale:.3f}s"

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._SPLIT_CACHE_LOCK:
            if key not in api._SPLIT_REFRESHING and api._SPLIT_CACHE.get(key, (0, {}))[1].get("seq") == 2:
                break
        time.sleep(0.01)
    assert client.get("/v1/split").json()["seq"] == 2

    # 4. Generation guard: PUT /v1/split during in-flight background refresh prevents stale overwrite
    gate_call_n.append(3)
    with api._SPLIT_CACHE_LOCK:
        ts, payload = api._SPLIT_CACHE[key]
        api._SPLIT_CACHE[key] = (ts - (api._SPLIT_TTL_S + 2.0), payload)

    assert client.get("/v1/split").json()["seq"] == 2
    assert bg_entered.wait(timeout=3.0)

    put_resp = client.put("/v1/split", json={"mode": "manual", "share": {"anthropic": 50}})
    assert put_resp.status_code == 200
    assert put_resp.json()["seq"] == 99
    bg_release.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._SPLIT_CACHE_LOCK:
            if key not in api._SPLIT_REFRESHING:
                break
        time.sleep(0.01)

    # Post-PUT state (seq=99) must remain intact, not overwritten by stale bg call #3
    assert client.get("/v1/split").json()["seq"] == 99

    # 5. Bounded cache eviction
    with api._SPLIT_CACHE_LOCK:
        for i in range(api._SPLIT_CACHE_MAX + 10):
            api._SPLIT_CACHE[f"/root/{i}"] = (float(i), {"seq": i})
        api._evict_oldest_locked(api._SPLIT_CACHE, api._SPLIT_CACHE_MAX)
        assert len(api._SPLIT_CACHE) == api._SPLIT_CACHE_MAX
    api._invalidate_split_cache()
