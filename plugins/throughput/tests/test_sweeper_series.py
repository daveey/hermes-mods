from __future__ import annotations

import importlib.util
import json
import urllib.parse
from pathlib import Path

import pytest

from throughput_under_test import sampler as sampler_mod
from throughput_under_test import store as store_mod
from throughput_under_test import sweeper_series

API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


def test_sweeper_series_builds_bucketed_vm_payload(tmp_path: Path):
    end = 1_764_720_000  # aligned to minute
    bucket_s = 900  # 24h -> 15m buckets (96 buckets)
    since = end - 24 * 3600

    def fake_fetch(url: str) -> dict:
        parsed = urllib.parse.urlsplit(url)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        query = qs.get("query", "")
        if parsed.path == "/api/v1/query":
            return {
                "status": "success",
                "data": {
                    "result": [
                        {"metric": {"__name__": "agy_sweeper_up"}, "value": [end, "1"]},
                        {"metric": {"__name__": "agy_sweeper_sweep_interval_seconds"}, "value": [end, "38.2"]},
                        {"metric": {"__name__": "agy_sweeper_sweep_duration_seconds"}, "value": [end, "1.4"]},
                        {"metric": {"__name__": "agy_sweeper_sweeps_total"}, "value": [end, "1633"]},
                        {"metric": {"__name__": "agy_sweeper_sessions_monitored", "host": "macbook"}, "value": [end, "17"]},
                        {"metric": {"__name__": "agy_sweeper_prestaged_tokens"}, "value": [end, "1210407"]},
                        {"metric": {"__name__": "agy_sweeper_prestaged_handoffs"}, "value": [end, "3"]},
                        {"metric": {"__name__": "agy_sweeper_sessions_affected"}, "value": [end, "14"]},
                        {"metric": {"__name__": "agy_sweeper_session_hits_avg"}, "value": [end, "2.5"]},
                        {"metric": {"__name__": "agy_sweeper_session_hits_max"}, "value": [end, "6"]},
                        {"metric": {"__name__": "hermes_compaction_tokens_reclaimed_total"}, "value": [end, "461297"]},
                        {"metric": {"__name__": "hermes_session_rotation_tokens_saved_total"}, "value": [end, "645846"]},
                        {"metric": {"__name__": "hermes_compaction_sessions_affected"}, "value": [end, "6"]},
                        {"metric": {"__name__": "hermes_session_rotation_sessions_affected"}, "value": [end, "8"]},
                        {"metric": {"__name__": "hermes_compactions_total"}, "value": [end, "8"]},
                        {"metric": {"__name__": "hermes_session_rotations_total"}, "value": [end, "4"]},
                        {"metric": {"__name__": "hermes_compaction_session_hits_max"}, "value": [end, "3"]},
                    ]
                },
            }
        # query_range: step timestamps are start=since+bucket_s .. end
        t1 = since + bucket_s  # maps to bucket 0 for increase()
        t5 = since + 5 * bucket_s  # maps to bucket 4 for increase()
        if "agy_sweeper_sweeps_total" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t1, "22"], [t5, "24"]]}]}}
        if "agy_sweeper_actions_total" in query:
            return {
                "data": {
                    "result": [
                        {"metric": {"action": "prestage_handoff"}, "values": [[t1, "2"], [t5, "1"]]},
                        {"metric": {"action": "auto_resume_transient"}, "values": [[t5, "3"]]},
                    ]
                }
            }
        if "hermes_compactions_total" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t5, "2"]]}]}}
        if "hermes_session_rotations_total" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t1, "1"]]}]}}
        if "hermes_compaction_tokens_reclaimed_total" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t5, "180000"]]}]}}
        if "hermes_session_rotation_tokens_saved_total" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t1, "145000"]]}]}}
        if "agy_sweeper_prestaged_tokens" in query:
            return {"data": {"result": [{"metric": {}, "values": [[t1, "800000"], [t5, "1210407"]]}]}}
        return {"data": {"result": []}}

    out = sweeper_series.build(
        "24h",
        root=tmp_path,
        now=end,
        vm_url="http://vm.test",
        fetch_json=fake_fetch,
    )
    assert out["ok"] is True
    assert out["has_series"] is True
    assert out["bucket_s"] == 900
    assert len(out["sweeps"]) == 96
    assert out["sweeps"][0] == 22.0
    assert out["sweeps"][4] == 24.0
    assert out["actions"]["prestage_handoff"][0] == 2.0
    assert out["actions"]["prestage_handoff"][4] == 1.0
    assert out["actions"]["auto_resume_transient"][4] == 3.0
    assert out["actions"]["hermes_compaction"][4] == 2.0
    assert out["actions"]["session_rotate"][0] == 1.0
    assert out["tokens"]["hermes_rotated"][0] == 145000.0
    assert out["tokens"]["hermes_compacted"][4] == 180000.0
    assert out["tokens"]["agy_prestaged"][1] == 800000.0
    assert out["tokens"]["agy_prestaged"][5] == 1210407.0

    s = out["summary"]
    assert s["source"] == "victoriametrics"
    assert s["agy_up"] is True
    assert s["sweep_interval_s"] == 38.2
    assert s["sweeps_in_window"] == 46
    assert s["window_reclaimed_tokens"] == 325000
    assert s["total_reclaimed_tokens"] == 461297 + 645846
    assert s["agy_sessions_affected"] == 14
    assert s["agy_hits_avg"] == 2.5
    assert s["agy_hits_max"] == 6
    assert s["grafana_uid"] == "hermes-sweeper"


def test_sweeper_series_local_fallback_when_vm_unavailable(tmp_path: Path):
    end = 1_764_720_000
    root = tmp_path / "hermes"
    agy_dir = tmp_path / "agy-sweeper"
    (root / "session-rotate").mkdir(parents=True)
    (root / "cache").mkdir(parents=True)
    agy_dir.mkdir(parents=True)

    (agy_dir / "telemetry_summary.json").write_text(
        json.dumps({
            "sweeps_total": 400,
            "sweep_interval_s": 30.0,
            "last_sweep_duration_s": 0.9,
            "sessions_monitored": 9,
            "prestaged_tokens": 310000,
            "prestaged_handoffs": 2,
            "sessions_affected": 5,
            "session_hits": {"avg": 1.8, "max": 4},
        }),
        encoding="utf-8",
    )
    ev_ts = end - 600
    (agy_dir / "events.jsonl").write_text(
        json.dumps({"ts": ev_ts, "action": "prestage_handoff"}) + "\n"
        + json.dumps({"ts": ev_ts, "action": "auto_rotate_session", "tokens_saved": 152000}) + "\n",
        encoding="utf-8",
    )
    (root / "session-rotate" / "metrics.json").write_text(
        json.dumps({
            "rotations_total": 3,
            "rotation_tokens_saved_total": 420000,
            "sessions_affected": 3,
            "session_hits_max": 2,
            "per_session": {"s1": {"at": ev_ts, "rotations": 1, "tokens_saved": 140000}},
        }),
        encoding="utf-8",
    )
    (root / "cache" / "compaction_telemetry.json").write_text(
        json.dumps({
            "compactions_total": 5,
            "tokens_reclaimed_total": 250000,
            "sessions_affected": 4,
            "session_hits_max": 2,
        }),
        encoding="utf-8",
    )

    def broken_fetch(_url: str) -> dict:
        raise OSError("vm offline")

    out = sweeper_series.build(
        "6h",
        root=root,
        now=end,
        vm_url="http://127.0.0.1:1",
        agy_state_dir=agy_dir,
        fetch_json=broken_fetch,
    )
    assert out["ok"] is True
    assert out["has_series"] is True
    assert out["summary"]["source"] == "local"
    assert out["summary"]["sweep_interval_s"] == 30.0
    assert sum(out["actions"]["prestage_handoff"]) == 1.0
    assert sum(out["actions"]["auto_rotate_session"]) == 1.0
    assert sum(out["actions"]["session_rotate"]) == 1.0
    assert out["summary"]["window_reclaimed_tokens"] == 152000 + 140000
    assert out["summary"]["total_reclaimed_tokens"] == 250000 + 420000


def test_aurora_throughput_config_reads_aurora_cp_env_and_kanban(tmp_path: Path, monkeypatch):
    hermes_root = tmp_path / "hermes-home"
    hermes_root.mkdir(parents=True)
    (hermes_root / ".env").write_text("HERMES_AURORA_PRIMARY=0\n", encoding="utf-8")
    (hermes_root / "aurora-cp.env").write_text(
        "export HERMES_AURORA_KANBAN=1\n"
        "export HERMES_AURORA_CP_URL=\"http://127.0.0.1:18780/\"\n"
        "HERMES_AURORA_CP_TOKEN='tok-test-123'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(hermes_root))
    for k in (
        "HERMES_AURORA_THROUGHPUT",
        "HERMES_AURORA_STORES_FORCE",
        "HERMES_AURORA_PRIMARY",
        "HERMES_AURORA_STORES",
        "HERMES_AURORA_KANBAN",
        "HERMES_AURORA_CP_URL",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)
    store_mod._aurora_guard()["_ENV_FILE_CACHE"].clear()

    series_db = sampler_mod.series_path(hermes_root)
    cfg = store_mod._aurora_throughput_config(series_db)
    assert cfg == ("http://127.0.0.1:18780", "tok-test-123", "default")


def test_plugin_api_upgrades_sqlite_store_and_serves_sweeper_route(tmp_path: Path, monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location("throughput_api_sweeper_test", API)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    hermes_root = tmp_path / "hermes-upgrade"
    hermes_root.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_root))
    for k in (
        "HERMES_AURORA_THROUGHPUT",
        "HERMES_AURORA_STORES_FORCE",
        "HERMES_AURORA_PRIMARY",
        "HERMES_AURORA_STORES",
        "HERMES_AURORA_KANBAN",
        "HERMES_AURORA_CP_URL",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)

    # Simulate an already-loaded pre-cutover backend using explicit nonlive
    # fixtures. New live service construction no longer opens SQLite, even
    # before aurora-cp.env exists.
    p = api.pkg()
    pkg_store = importlib.import_module(p.__name__ + ".store")
    value_store = importlib.import_module(p.__name__ + ".value_store")
    api._state.update(root=hermes_root, store=pkg_store.Store(tmp_path / "legacy-series.sqlite"),
                      value_store=value_store.ValueStore(tmp_path / "legacy-value.sqlite"))
    assert getattr(api._state["store"], "_aurora", None) is None

    # Writing aurora-cp.env with HERMES_AURORA_PRIMARY=1 upgrades _state["store"] in place on next _services().
    (hermes_root / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:18780\nHERMES_AURORA_CP_TOKEN=tok-up\n",
        encoding="utf-8",
    )
    p = api.pkg()
    pkg_store = importlib.import_module(p.__name__ + ".store")
    pkg_store._aurora_guard()["_ENV_FILE_CACHE"].clear()
    api._services()
    assert getattr(api._state["store"], "_aurora", None) == ("http://127.0.0.1:18780", "tok-up", "default")

    monkeypatch.setattr(api, "sweeper_build", lambda r, now=None: {"ok": True, "range": r, "has_series": True})
    app = fastapi.FastAPI()
    app.include_router(api.router, prefix="/api/plugins/throughput")
    c = TestClient(app)
    assert c.get("/api/plugins/throughput/v1/sweeper?range=24h").json() == {
        "ok": True,
        "range": "24h",
        "has_series": True,
    }
    assert c.get("/api/plugins/throughput/v1/sweeper?range=2d").status_code == 400
