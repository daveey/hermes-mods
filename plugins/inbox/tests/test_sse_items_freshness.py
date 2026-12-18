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


def test_event_burst_keeps_stale_snapshot_and_refreshes_once(api, canonical, monkeypatch):
    rows, reads = canonical
    old = api._get_items_cached()
    key = api._items_cache_key()
    pushed, scheduled = [], []
    monkeypatch.setattr(api, "_schedule_items_refresh", lambda key, **kw: scheduled.append(key))
    watch = api._Watch(emit=pushed.append)
    for _ in range(20):
        watch.notify("cards", "unrelated")
    assert api._ITEMS_CACHE[key][1] is old
    assert api._get_items_cached() is old
    assert reads == [True], "global events must not turn every safety read into CP fanout"
    assert scheduled == [key], "retained event-invalidated entries must be stale, not fresh"
    assert len(pushed) == 20
    rows["items"][0]["state"] = "new"
    assert api._get_items_cached(refresh=True)["items"][0]["state"] == "new"


def test_concurrent_cold_reads_share_one_gather(api, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def gather():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return {"items": ["shared"]}
    monkeypatch.setattr(api, "_gather_items_payload", gather)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(api._get_items_cached) for _ in range(8)]
        try:
            assert entered.wait(5)
            # All workers must reach the cold-read path before releasing the owner.
            import time
            time.sleep(0.05)
        finally:
            release.set()
        results = [f.result(5) for f in futures]
    assert calls == [1]
    assert all(result is results[0] for result in results)


def test_event_during_gather_keeps_result_dirty(api, canonical, monkeypatch):
    rows, reads = canonical
    gather = api._gather_items_payload
    def interrupted():
        payload = gather()
        api._Watch(emit=lambda _: None).notify("cards", "changed")
        return payload
    monkeypatch.setattr(api, "_gather_items_payload", interrupted)
    api._get_items_cached()
    key = api._items_cache_key()
    assert key in api._ITEMS_DIRTY
    monkeypatch.setattr(api, "_gather_items_payload", gather)
    api._refresh_items_cache(key)
    assert key not in api._ITEMS_DIRTY


def test_event_storm_does_not_extend_stale_lifetime(api, canonical, monkeypatch):
    old = api._get_items_cached()
    key = api._items_cache_key()
    stamp = api.time.monotonic() - api._ITEMS_STALE_TTL_S - 1
    api._ITEMS_CACHE[key] = (stamp, old)
    for _ in range(20):
        api._Watch(emit=lambda _: None).notify("cards", "other")
    assert api._ITEMS_CACHE[key][0] == stamp
    monkeypatch.setattr(api, "_schedule_items_refresh", lambda *a, **kw: pytest.fail("expired read must gather"))
    assert api._get_items_cached() is not old
    assert len(canonical[1]) == 2


def test_post_mutation_read_does_not_join_old_cold_gather(api, canonical, monkeypatch):
    import asyncio
    entered, release = threading.Event(), threading.Event()
    rows, reads = canonical
    gather = api._gather_items_payload
    def blocked():
        payload = gather()
        if len(reads) == 1:
            entered.set()
            assert release.wait(5)
        return payload
    monkeypatch.setattr(api, "_gather_items_payload", blocked)
    monkeypatch.setattr(api, "_watch", lambda: api._Watch(emit=lambda _: None))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(api._get_items_cached)
        try:
            assert entered.wait(5)
            rows["items"][0]["state"] = "new"
            asyncio.run(api._changed())
            second = pool.submit(api._get_items_cached)
            assert second.result(2)["items"][0]["state"] == "new"
        finally:
            release.set()
        assert first.result(2)["items"][0]["state"] == "old"


def test_cold_failure_is_removed_and_retry_succeeds(api, canonical, monkeypatch):
    gather = api._gather_items_payload
    def fail():
        raise RuntimeError("offline")
    monkeypatch.setattr(api, "_gather_items_payload", fail)
    with pytest.raises(RuntimeError, match="offline"):
        api._get_items_cached()
    assert not api._cache_support()._PENDING
    monkeypatch.setattr(api, "_gather_items_payload", gather)
    assert api._get_items_cached()["items"]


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


def test_worker_and_lane_events_broadcast_without_dirtying_items_cache(api, canonical, monkeypatch):
    _, reads = canonical
    cached = api._get_items_cached()
    key = api._items_cache_key()
    pushed, scheduled = [], []
    monkeypatch.setattr(api, "_schedule_items_refresh", lambda *a, **kw: scheduled.append(1))
    watch = api._Watch(emit=pushed.append)
    watch.notify("workers", "worker-a2")
    watch.notify("lanes", "hermes")
    assert len(pushed) == 2
    assert key not in api._ITEMS_DIRTY
    assert api._get_items_cached() is cached
    assert reads == [True] and scheduled == []


def test_cards_sse_refresh_reuses_profile_snapshot_until_sessions_or_write_invalidation(api, monkeypatch):
    profile_calls = []
    ask_calls = []

    def fake_profiles(prof):
        profile_calls.append(prof)
        return {
            "items": [{"session_id": f"item-{len(profile_calls)}", "state": "open"}],
            "social_sessions": [],
            "discussions": {},
        }

    def fake_asks(prof):
        ask_calls.append(prof)
        return ([{"id": f"ask-{len(ask_calls)}", "card_id": "t_1", "status": "open"}], True)

    monkeypatch.setattr(api, "_all_profile_payload", fake_profiles)
    monkeypatch.setattr(api, "_all_asks", fake_asks)
    monkeypatch.setattr(api, "_asks_configured", lambda: True)
    watch = api._Watch(emit=lambda _: None)
    watch.stream = SimpleNamespace(healthy=True)
    monkeypatch.setattr(api, "_watch", lambda: watch)

    # Initial cold read fetches both profiles and asks.
    first = api._get_items_cached()
    assert len(profile_calls) == 1 and len(ask_calls) == 1
    assert first["items"][0]["session_id"] == "item-1"
    assert first["asks"][0]["id"] == "ask-1"

    # Kanban cards SSE event marks a one-shot cards-only token:
    # forced ?refresh=1 re-fetches Aurora asks immediately while reusing cached profile payload.
    watch.notify("cards", "t_1")
    second = api._get_items_cached(refresh=True)
    assert len(profile_calls) == 1
    assert len(ask_calls) == 2
    assert second["items"][0]["session_id"] == "item-1"
    assert second["asks"][0]["id"] == "ask-2"

    # An explicit/safety ?refresh=1 WITHOUT a preceding cards SSE event must always read canonical profiles fresh.
    manual = api._get_items_cached(refresh=True)
    assert len(profile_calls) == 2
    assert len(ask_calls) == 3
    assert manual["items"][0]["session_id"] == "item-2"

    # An inbox sidecar SSE event (topic="inbox") invalidates any pending cards-only token and forces a fresh read.
    watch.notify("cards", "t_2")
    watch.notify("inbox", "inbox")
    sidecar = api._get_items_cached(refresh=True)
    assert len(profile_calls) == 3
    assert sidecar["items"][0]["session_id"] == "item-3"

    # _event_stream subscribes to topic="inbox" in addition to session-panel's default topics.
    stream = api._event_stream(("http://127.0.0.1:1", "fixture-token"), watch.notify)
    import io
    stream.consume(io.BytesIO(b'event: change\nid: 42\ndata: {"topic":"inbox","entity_id":"inbox"}\n\n'))
    assert stream.cursor == "42"

    # A sessions SSE event invalidates the profile cache so the next forced refresh re-reads profiles.
    watch.notify("sessions", "sess-1")
    third = api._get_items_cached(refresh=True)
    assert len(profile_calls) == 4
    assert third["items"][0]["session_id"] == "item-4"

    # When the CP SSE stream is disconnected/unhealthy, even a cards-notified refresh reads profiles fresh.
    watch.stream.healthy = False
    watch.notify("cards", "t_3")
    fourth = api._get_items_cached(refresh=True)
    assert len(profile_calls) == 5
    assert fourth["items"][0]["session_id"] == "item-5"
