"""SSE invalidation reads must bypass warm/SWR snapshots (no Hermes core required)."""
from __future__ import annotations

import copy
import importlib.util
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


@pytest.fixture(autouse=True)
def sqlite_unit_fixtures():
    """These cache-only tests do not need conftest's legacy core/SQLite adapter."""


@pytest.fixture
def api(tmp_path, monkeypatch):
    # Match test_swr_latency's loader, but stub every canonical source: no core,
    # database, watcher, credentials, or network is involved in these tests.
    spec = importlib.util.spec_from_file_location("_inbox_sse_items_freshness", API)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_ITEMS_SWR_ENABLED", True)
    monkeypatch.setattr(module, "_profile", lambda: "default")
    monkeypatch.setattr(module, "_store", lambda: SimpleNamespace(_home=lambda: tmp_path))
    monkeypatch.setattr(module, "_watch", lambda: SimpleNamespace(thread=object()))
    return module


@pytest.fixture
def canonical(api, monkeypatch):
    rows = {"items": [{"session_id": "card", "state": "old"}], "asks": [], "asks_ok": True}
    reads = []

    def gather(*, include_asks=True):
        reads.append(include_asks)
        return copy.deepcopy(rows)

    monkeypatch.setattr(api, "_gather_items_payload", gather)
    return rows, reads


def test_cp_events_keep_bounded_snapshot_but_force_reads_are_fresh(api, canonical):
    rows, reads = canonical
    old = api._get_items_cached()
    key = api._items_cache_key()
    timestamp = api._ITEMS_CACHE[key][0]
    pushed = []
    watcher = api._Watch(emit=lambda payload: pushed.append(payload))
    rows['items'][0]['state'] = 'new'
    for _ in range(10):
        watcher.notify()
    assert len(pushed) == 10
    assert api._ITEMS_CACHE[key][0] == timestamp  # events never extend stale lifetime
    assert api._get_items_cached() is old
    assert reads == [True]
    assert api._get_items_cached(refresh=True)['items'][0]['state'] == 'new'
    assert reads == [True, True]


@pytest.mark.parametrize("age", [0, 10])
def test_refresh_bypasses_warm_and_stale_snapshots(api, canonical, age):
    rows, reads = canonical
    old = api._get_items_cached()
    key = api._items_cache_key()
    timestamp, _ = api._ITEMS_CACHE[key]
    api._ITEMS_CACHE[key] = (timestamp - age, old)
    # External canonical mutation: the process-local cache was not invalidated.
    rows["items"][0]["state"] = "new"

    fresh = api._get_items_cached(refresh=True)

    assert fresh["items"][0]["state"] == "new"
    assert old["items"][0]["state"] == "old"
    assert reads == [True, True]
    assert api._get_items_cached() is fresh
    assert reads == [True, True]


@pytest.mark.parametrize("age", [0, 10])
def test_ordinary_reads_keep_warm_and_swr_semantics(api, canonical, monkeypatch, age):
    rows, reads = canonical
    old = api._get_items_cached()
    key = api._items_cache_key()
    timestamp, _ = api._ITEMS_CACHE[key]
    api._ITEMS_CACHE[key] = (timestamp - age, old)
    rows["items"][0]["state"] = "new"
    scheduled = []
    monkeypatch.setattr(api, "_schedule_items_refresh", lambda key, **kw: scheduled.append((key, kw)))

    assert api._get_items_cached() is old
    assert reads == [True]
    assert scheduled == ([(key, {"prev_payload": old})] if age else [])


def test_refresh_fences_older_inflight_read_without_clearing_other_keys(api, canonical, monkeypatch):
    rows, _ = canonical
    old = api._get_items_cached()
    key = api._items_cache_key()
    other_key = ("/unrelated/home", "other-profile")
    api._ITEMS_CACHE[other_key] = (0, {"items": ["unrelated"]})
    other_entry = api._ITEMS_CACHE[other_key]
    entered, release = threading.Event(), threading.Event()
    gather = api._gather_items_payload

    def blocked_gather():
        snapshot = gather()
        entered.set()
        assert release.wait(timeout=5)
        return snapshot

    monkeypatch.setattr(api, "_gather_items_payload", blocked_gather)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(api._refresh_items_cache, key)
        try:
            assert entered.wait(timeout=5)
            rows["items"][0]["state"] = "new"
            monkeypatch.setattr(api, "_gather_items_payload", gather)
            fresh = api._get_items_cached(refresh=True)
            assert fresh["items"][0]["state"] == "new"
        finally:
            release.set()
        assert pending.result(timeout=5) == old

    assert api._ITEMS_CACHE[key][1] is fresh
    assert api._ITEMS_CACHE[other_key] is other_entry


@pytest.mark.parametrize("refresh", [False, True])
def test_partial_reads_cache_separately_from_full_payload(api, canonical, refresh):
    _, reads = canonical
    api._get_items_cached(include_asks=False, refresh=refresh, snapshot=True)
    assert reads == [False]
    # The asks-free snapshot has its own identity and never satisfies a full read.
    assert all(len(k) == 3 and k[2] is False for k in api._ITEMS_CACHE)
    api._get_items_cached(include_asks=False, snapshot=True)
    assert reads == [False]  # second partial read is served from cache
    api._get_items_cached(snapshot=True)
    assert reads == [False, True]


@pytest.mark.parametrize("query, expected", [
    ("", {"include_asks": True, "refresh": False}),
    ("?refresh=0", {"include_asks": True, "refresh": False}),
    ("?refresh=1", {"include_asks": True, "refresh": True}),
    ("?refresh=1&include_asks=0", {"include_asks": False, "refresh": True}),
])
def test_items_route_forwards_refresh_flag(api, monkeypatch, query, expected):
    calls = []

    def get_items(**kwargs):
        calls.append(kwargs)
        return {"items": []}

    monkeypatch.setattr(api, "_get_items_cached", get_items)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        response = client.get("/items" + query)
    assert response.status_code == 200
    assert response.json() == {"items": []}
    assert calls == [expected]
