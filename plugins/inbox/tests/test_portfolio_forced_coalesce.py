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
