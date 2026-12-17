"""Forced portfolio reads share trailing work without weakening freshness."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from unittest import mock

from repopt_test_helpers import BRIDGE_PATH, _load_module


def test_compact_projection_does_not_traverse_discarded_telemetry():
    bridge = _load_module("_portfolio_projection", BRIDGE_PATH)

    class Unreadable(dict):
        def items(self):
            raise AssertionError("discarded explorer data traversed")

    view = {"lane": "alpha", "telemetry": {
        "cards": [{"id": "a", "status": "ready"}],
        "calibration": Unreadable(large="explorer-only"),
        "roleRoi": Unreadable(large="explorer-only"),
    }}
    result = bridge.compact_loop_view(view)
    assert set(result["telemetry"]) == {"cards", "settledByGroup"}
    assert result["telemetry"]["cards"] == [{"id": "a", "status": "ready"}]
    assert "calibration" in view["telemetry"]


def test_compact_projection_skips_discarded_card_payloads():
    bridge = _load_module("_portfolio_card_projection", BRIDGE_PATH)

    class Unreadable(dict):
        def items(self):
            raise AssertionError("discarded card payload traversed")

    view = {"telemetry": {"cards": [
        {"id": "a", "status": "ready", "runs": [Unreadable()],
         "body": Unreadable(), "title": "Active"},
        {"id": "b", "status": "done", "group": "g", "runs": [Unreadable()]},
    ]}}
    result = bridge.compact_loop_view(view)
    assert result["telemetry"]["cards"] == [{"id": "a", "status": "ready", "title": "Active"}]
    assert result["telemetry"]["settledByGroup"] == {"g": 1}
    assert "runs" in view["telemetry"]["cards"][0]


def test_forced_burst_shares_trailing_read(tmp_path):
    bridge = _load_module("_portfolio_burst", BRIDGE_PATH)
    started, release = threading.Event(), threading.Event()
    calls = []
    key = f"{tmp_path}|7d"
    view_key = (str(tmp_path), "alpha", "campaign")
    bridge._VIEW_CACHE[view_key] = (time.monotonic(), {"lane": "alpha"})
    bridge._VIEW_CACHE[("other-home", "alpha", None)] = (time.monotonic(), {})

    def compute(*args):
        calls.append(bridge._CACHE_GEN)
        if len(calls) == 1:
            started.set()
            assert release.wait(3)
        return {"generation": calls[-1]}

    with mock.patch.object(bridge, "_load_repoptimizer", return_value=None), \
         mock.patch.object(bridge, "_compute_loops_and_repos", side_effect=compute), \
         ThreadPoolExecutor(max_workers=9) as pool:
        first = pool.submit(bridge.list_loops_and_repos, tmp_path, force_refresh=True)
        assert started.wait(3)
        rest = [pool.submit(bridge.list_loops_and_repos, tmp_path, force_refresh=True) for _ in range(8)]
        coalescer = bridge._forced_list_reads()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with coalescer._COND:
                if coalescer._STATES[key].arrived == 9:
                    break
            time.sleep(.001)
        else:
            raise AssertionError("callers did not arrive")
        release.set()
        assert first.result(timeout=3) == {"generation": 1}
        results = [f.result(timeout=3) for f in rest]
    assert calls == [1, 2]
    assert all(r is results[0] for r in results)
    assert results[0] == {"generation": 2}
    assert bridge._VIEW_CACHE[view_key][0] < time.monotonic() - bridge._TTL_S
    assert bridge._VIEW_CACHE[("other-home", "alpha", None)][0] > time.monotonic() - bridge._TTL_S


def test_forced_error_retry_and_key_isolation(tmp_path):
    bridge = _load_module("_portfolio_isolation", BRIDGE_PATH)
    calls = []

    def compute(home, repopt, win, hours, key):
        calls.append(key)
        if len(calls) == 1:
            raise ValueError("read failed")
        return {"key": key}

    with mock.patch.object(bridge, "_load_repoptimizer", return_value=None), \
         mock.patch.object(bridge, "_compute_loops_and_repos", side_effect=compute):
        try:
            bridge.list_loops_and_repos(tmp_path, force_refresh=True)
        except ValueError as exc:
            assert str(exc) == "read failed"
        else:
            raise AssertionError("error was swallowed")
        for home, window in [(tmp_path, "7d"), (tmp_path, "1d"), (tmp_path / "other", "7d")]:
            result = bridge.list_loops_and_repos(home, window=window, force_refresh=True)
            assert result["key"] == f"{home}|{bridge._normalize_window(window)[0]}"
    assert len(calls) == 4
    assert len(bridge._forced_list_reads()._STATES) == 3
    other = _load_module("_portfolio_other_instance", BRIDGE_PATH)
    assert other._forced_list_reads() is not bridge._forced_list_reads()


def test_background_portfolio_refresh_staggers_expired_views_while_computing_cold_views(tmp_path):
    bridge = _load_module("_portfolio_bg_stagger", BRIDGE_PATH)
    bridge._PORTFOLIO_BG_EXPIRED_BUDGET = 2
    now = time.monotonic()
    lanes = ["l1", "l2", "l3", "l4", "cold"]
    discovered = [{"lane": ln, "repo": f"org/{ln}", "repo_path": str(tmp_path / ln), "status": "active"} for ln in lanes]
    # Seed 4 synchronized expired SWR views (oldest first: l1, l2, l3, l4) and leave "cold" uncached.
    for idx, ln in enumerate(["l1", "l2", "l3", "l4"]):
        age = bridge._TTL_S + 20.0 - idx
        bridge._VIEW_CACHE[(str(tmp_path), ln, None)] = (
            now - age,
            {"lane": ln, "telemetry": {"cards": [{"id": f"old-{ln}", "status": "ready"}]}},
        )

    recomputed: list[str] = []

    def fake_compute_loop_view(home, repopt, lname, camp, vkey, **kwargs):
        recomputed.append(lname)
        view = {"lane": lname, "telemetry": {"cards": [{"id": f"new-{lname}", "status": "ready"}]}}
        bridge._VIEW_CACHE[vkey] = (time.monotonic(), view)
        return view

    cache_key = f"{tmp_path}|7d"
    with mock.patch.object(bridge, "_load_repoptimizer", return_value=object()), \
         mock.patch.object(bridge, "_discover_loops", return_value=discovered), \
         mock.patch.object(bridge, "_cp_config", return_value=None), \
         mock.patch.object(bridge, "_fetch_hermes_llm_lane_rates", return_value={}), \
         mock.patch.object(bridge, "_collect_loop_heartbeats", return_value={"system_health": {"status": "ok", "alerts": []}, "per_lane": {}}), \
         mock.patch.object(bridge, "_compute_loop_view", side_effect=fake_compute_loop_view):
        bridge._BG_REFRESH.active = True
        try:
            res1 = bridge._compute_loops_and_repos(tmp_path, object(), "7d", 168, cache_key)
            # Budget=2 oldest expired (l1, l2) + uncached ("cold") compute immediately; l3/l4 reuse SWR views without self-dirtying.
            assert set(recomputed) == {"l1", "l2", "cold"}
            assert cache_key not in bridge._LIST_DIRTY
            by_lane1 = {lp["lane"]: lp["deck_view"]["telemetry"]["cards"][0]["id"] for lp in res1["loops"]}
            assert by_lane1 == {"l1": "new-l1", "l2": "new-l2", "l3": "old-l3", "l4": "old-l4", "cold": "new-cold"}

            recomputed.clear()
            res2 = bridge._compute_loops_and_repos(tmp_path, object(), "7d", 168, cache_key)
            assert set(recomputed) == {"l3", "l4"}
            assert cache_key not in bridge._LIST_DIRTY
            by_lane2 = {lp["lane"]: lp["deck_view"]["telemetry"]["cards"][0]["id"] for lp in res2["loops"]}
            assert by_lane2 == {"l1": "new-l1", "l2": "new-l2", "l3": "new-l3", "l4": "new-l4", "cold": "new-cold"}
        finally:
            bridge._BG_REFRESH.active = False


def test_background_portfolio_refresh_rotates_past_failing_expired_views(tmp_path):
    bridge = _load_module("_portfolio_bg_fail_rotate", BRIDGE_PATH)
    bridge._PORTFOLIO_BG_EXPIRED_BUDGET = 2
    now = time.monotonic()
    lanes = ["bad1", "bad2", "good1", "good2"]
    discovered = [{"lane": ln, "repo": f"org/{ln}", "repo_path": str(tmp_path / ln), "status": "active"} for ln in lanes]
    for idx, ln in enumerate(lanes):
        age = bridge._TTL_S + 30.0 - idx
        bridge._VIEW_CACHE[(str(tmp_path), ln, None)] = (
            now - age,
            {"lane": ln, "telemetry": {"cards": [{"id": f"old-{ln}", "status": "ready"}]}},
        )

    attempted: list[str] = []

    def fake_compute_loop_view(home, repopt, lname, camp, vkey, **kwargs):
        attempted.append(lname)
        if lname.startswith("bad"):
            raise RuntimeError(f"boom {lname}")
        view = {"lane": lname, "telemetry": {"cards": [{"id": f"new-{lname}", "status": "ready"}]}}
        bridge._VIEW_CACHE[vkey] = (time.monotonic(), view)
        return view

    cache_key = f"{tmp_path}|7d"
    with mock.patch.object(bridge, "_load_repoptimizer", return_value=object()), \
         mock.patch.object(bridge, "_discover_loops", return_value=discovered), \
         mock.patch.object(bridge, "_cp_config", return_value=None), \
         mock.patch.object(bridge, "_fetch_hermes_llm_lane_rates", return_value={}), \
         mock.patch.object(bridge, "_collect_loop_heartbeats", return_value={"system_health": {"status": "ok", "alerts": []}, "per_lane": {}}), \
         mock.patch.object(bridge, "_compute_loop_view", side_effect=fake_compute_loop_view):
        bridge._BG_REFRESH.active = True
        try:
            bridge._compute_loops_and_repos(tmp_path, object(), "7d", 168, cache_key)
            assert set(attempted) == {"bad1", "bad2"}
            attempted.clear()
            res2 = bridge._compute_loops_and_repos(tmp_path, object(), "7d", 168, cache_key)
            assert set(attempted) == {"good1", "good2"}
            by_lane2 = {lp["lane"]: lp["deck_view"]["telemetry"]["cards"][0]["id"] for lp in res2["loops"]}
            assert by_lane2["good1"] == "new-good1" and by_lane2["good2"] == "new-good2"
        finally:
            bridge._BG_REFRESH.active = False
