"""Tests for 12-hour worker trouble history in plugins/runners/trouble_history.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_mod():
    path = Path(__file__).resolve().parents[1] / "trouble_history.py"
    spec = importlib.util.spec_from_file_location("runners_trouble_history_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_is_machine_problematic_matches_frontend_rules():
    mod = _load_mod()
    now_ms = 1_700_000_000_000
    assert not mod.is_machine_problematic({"state": "active", "load": {"disk_free_gb": 80, "at": now_ms - 5_000}}, now_ms)
    assert not mod.is_machine_problematic({"state": "stopped", "claim_hold_reason": "ignored"}, now_ms)
    assert not mod.is_machine_problematic({"state": "asleep", "claim_hold_reason": "ignored"}, now_ms)
    assert not mod.is_machine_problematic({"state": "unknown", "claim_hold_reason": "ignored"}, now_ms)
    assert not mod.is_machine_problematic({"state": "launching", "claim_hold_reason": "ignored"}, now_ms)
    assert not mod.is_machine_problematic({"state": "draining", "hold_reason": "worker-scaler: enrolling w-1", "hold_at": now_ms - 3_600_000}, now_ms)
    assert not mod.is_machine_problematic({"state": "active", "claim_hold_reason": "none", "claim_blocked_reason": "ok", "ambiguous_claim_hold": {"active": False}}, now_ms)
    assert not mod.is_machine_problematic({"state": "active", "claim_errors": {"count": 1}}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "claim_errors": {"count": 2, "reason": "500"}}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "claim_errors": ["e1", "e2"]}, now_ms)
    assert mod.is_machine_problematic({"state": "lost"}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "claim_hold_reason": "claim_reply_lost_or_ambiguous"}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "health_guard": False}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "health_guard": {"blocked": True, "reason": "tripped"}}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "health_guard": {"status": "unhealthy"}}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "load": {"disk_free_gb": 20, "at": now_ms}}, now_ms)
    assert not mod.is_machine_problematic({"state": "active", "load": {"disk_free_gb": 80, "at": now_ms - 900_000}}, now_ms)
    assert mod.is_machine_problematic({"state": "active", "load": {"disk_free_gb": 80, "at": now_ms - 1_900_000}}, now_ms)
    assert mod.is_machine_problematic({"state": "draining", "busy_slots": 0, "hold_at": now_ms - 1_000_000}, now_ms)


def test_record_and_build_trouble_history_12_hourly_buckets(tmp_path, monkeypatch):
    mod = _load_mod()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(mod, "_history_buckets", {})
    monkeypatch.setattr(mod, "_history_loaded", False)

    hour_ms = mod.HOUR_MS
    t0 = 472_000 * hour_ms + 10 * 60_000
    two_troubled = [
        {"state": "active", "claim_hold_reason": "claim_reply_lost_or_ambiguous"},
        {"state": "active", "claim_blocked_reason": "high_load"},
        {"state": "active"},
    ]
    series = mod.record_and_build_trouble_history(two_troubled, t0, vm_buckets={})
    assert len(series) == 12
    assert all(p["count"] == 0 for p in series[:-1])
    assert series[-1]["count"] == 2

    series_recovered = mod.record_and_build_trouble_history([{"state": "active"}], t0 + 60_000, vm_buckets={})
    assert series_recovered[-1]["count"] == 0

    series_next_hour = mod.record_and_build_trouble_history([{"state": "active"}], t0 + hour_ms, vm_buckets={})
    assert len(series_next_hour) == 12
    assert series_next_hour[-2]["count"] == 2
    assert series_next_hour[-1]["count"] == 0


def test_vm_cache_preserved_on_transient_error(monkeypatch):
    mod = _load_mod()
    hour_ms = mod.HOUR_MS
    cached = {472_000 * hour_ms: 3}
    monkeypatch.setattr(mod, "_vm_cache", {"at": 0.0, "buckets": dict(cached)})
    monkeypatch.setenv("HERMES_VM_URL", "http://127.0.0.1:1")
    result = mod.query_vm_trouble_buckets(472_005 * hour_ms)
    assert result == cached
