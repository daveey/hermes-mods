"""Tests for 12-hour worker trouble history in runners dashboard plugin_api."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_plugin_api():
    path = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("runners_plugin_api_trouble_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_is_machine_problematic_flags_holds_blocks_lost_disk_stale():
    mod = _load_plugin_api()
    now_ms = 1_700_000_000_000
    assert not mod._is_machine_problematic({"state": "active", "metrics": {"disk_free_gb": 80, "at": now_ms - 5_000}}, now_ms)
    assert not mod._is_machine_problematic({"state": "stopped", "claim_hold_reason": "ignored"}, now_ms)
    assert not mod._is_machine_problematic({"state": "launching", "claim_hold_reason": "ignored"}, now_ms)
    assert mod._is_machine_problematic({"state": "lost"}, now_ms)
    assert mod._is_machine_problematic({"state": "active", "claim_hold_reason": "claim_reply_lost_or_ambiguous"}, now_ms)
    assert mod._is_machine_problematic({"state": "active", "health_guard": {"claim_blocked_reason": "high_load"}}, now_ms)
    assert mod._is_machine_problematic({"state": "active", "claim_errors": {"count": 2, "reason": "500"}}, now_ms)
    assert mod._is_machine_problematic({"state": "active", "metrics": {"disk_free_gb": 20, "at": now_ms}}, now_ms)
    assert mod._is_machine_problematic({"state": "active", "metrics": {"disk_free_gb": 80, "at": now_ms - 700_000}}, now_ms)


def test_record_and_build_trouble_history_12_hourly_buckets(tmp_path, monkeypatch):
    mod = _load_plugin_api()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(mod, "_trouble_history_buckets", {})
    monkeypatch.setattr(mod, "_trouble_history_loaded", False)
    monkeypatch.setattr(mod, "_query_vm_trouble_buckets", lambda _now: {})

    hour_ms = mod._HOUR_MS
    t0 = 472_000 * hour_ms + 10 * 60_000  # 10m into an hour
    two_troubled = [
        {"state": "active", "claim_hold_reason": "claim_reply_lost_or_ambiguous"},
        {"state": "active", "claim_blocked_reason": "high_load"},
        {"state": "active"},
    ]
    series = mod._record_and_build_trouble_history(two_troubled, t0)
    assert len(series) == 12
    assert all(p["count"] == 0 for p in series[:-1])
    assert series[-1]["count"] == 2

    # When current hour recovers to 0, live rightmost bucket drops to 0,
    # while moving to the next hour preserves the previous hour's peak of 2.
    series_recovered = mod._record_and_build_trouble_history([{"state": "active"}], t0 + 60_000)
    assert series_recovered[-1]["count"] == 0

    series_next_hour = mod._record_and_build_trouble_history([{"state": "active"}], t0 + hour_ms)
    assert len(series_next_hour) == 12
    assert series_next_hour[-2]["count"] == 2
    assert series_next_hour[-1]["count"] == 0
