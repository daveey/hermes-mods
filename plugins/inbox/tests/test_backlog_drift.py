"""Backlog drift is advisory only, including in Guardian auto mode."""
import importlib.util
from pathlib import Path
from unittest import mock

import pytest


def bridge():
    path = Path(__file__).resolve().parents[1] / "repopt_bridge.py"
    spec = importlib.util.spec_from_file_location("drift_bridge", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


NOW = 1_800_000_000


def lane(**kw):
    return {"name": "alpha", "effective_role_policy": {"discover": "high"}, **kw}


def card(**kw):
    return {"id": "pilot", "title": "Flagship pilot", "status": "blocked",
            "updated_at": NOW - 7201, "lane": "alpha", **kw}


def test_existing_view_reads_feed_drift_without_extra_calls(tmp_path):
    from types import SimpleNamespace
    b = bridge()
    calls = []
    ln = lane(guardian_mode="advise")
    rows = [card(updated_at=b.time.time() - 8000)]

    def get(path, params=None):
        calls.append(path)
        if path == "/v1/lanes":
            return {"lanes": [ln]}
        if path == "/v1/cards":
            return {"cards": rows}
        return {}

    def build(getter, name, **kwargs):
        getter("/v1/lanes")
        getter("/v1/cards", {"lane": name})
        return {"header": {}, "telemetry": {"metrics": {"closed24h": 31}}, "active": []}

    repopt = SimpleNamespace(loop_view=SimpleNamespace(build_unified_view=build, LaneNotFound=KeyError))
    with (mock.patch.object(b, "_cp_config", return_value=("example", "test")),
          mock.patch.object(b, "_cp_getter", return_value=get),
          mock.patch.object(b, "_prefetch_view_getter", side_effect=lambda getter, *_: getter),
          mock.patch.object(b, "_fetch_lane_role_mix", return_value=None),
          mock.patch.object(b, "_enrich_pending_idea_approvals"),
          mock.patch.object(b, "_collect_watch_main_health", return_value={}),
          mock.patch.object(b, "_aurora_cp", return_value=SimpleNamespace(get=lambda *_a, **_k: {}))):
        view = b._compute_loop_view(tmp_path, repopt, "alpha", None,
                                    (str(tmp_path), "alpha", None), _discovered=[])
    assert calls == ["/v1/lanes", "/v1/cards"]
    assert view["health"]["backlog_drift"]["status"] == "warn"
    assert view["guardian"]["guardian_state"]["pending_suggestions"][0]["role_policy_patch"] == {"discover": "off"}


def test_portfolio_health_alert_and_guardian_advice(tmp_path):
    from types import SimpleNamespace
    from test_lane_guardian_bridge import _fake_repoptimizer
    b = bridge()
    ln = lane(guardian_mode="advise")
    view = {"guardian": b._extract_guardian(ln),
            "telemetry": {"metrics": {"closed24h": 31}}}
    b._project_backlog_drift(view, ln, [card()], now=NOW)

    def get(_base, _token, path, **kwargs):
        if path == "/v1/lanes":
            return {"lanes": [ln]}
        return {}

    cp = SimpleNamespace(get=get, config=lambda _: ("example", "test"))
    with (mock.patch.object(b, "_load_repoptimizer", return_value=_fake_repoptimizer()),
          mock.patch.object(b, "_aurora_cp", return_value=cp),
          mock.patch.object(b, "_code_root", return_value=tmp_path),
          mock.patch.object(b, "get_loop_view", return_value=view),
          mock.patch.object(b, "_collect_loop_heartbeats", return_value={
              "system_health": {"alerts": [], "degraded_count": 0},
              "per_lane": {"alpha": {"status": "error", "stalled": True}}})):
        result = b.list_loops_and_repos(tmp_path, force_refresh=True)
    entry = result["loops"][0]
    assert entry["health"]["status"] == "error"
    assert entry["health"]["backlog_drift"]["status"] == "warn"
    assert entry["deck_view"]["telemetry"]["backlogDrift"]["status"] == "warn"
    assert entry["guardian_state"]["pending_suggestions"][0]["role_policy_patch"] == {"discover": "off"}
    assert result["system_health"]["alerts"][0]["source"] == "backlog_drift"
    assert result["system_health"]["degraded_count"] == 1


def test_drift_threshold_and_recommendation():
    b = bridge()
    drift = b._backlog_drift_health(lane(), [card()], closed_24h=10, now=NOW)
    assert drift["status"] == "warn"
    assert drift["stalled_cards"][0]["card_id"] == "pilot"
    assert drift["recommendation"]["role_policy_patch"] == {"discover": "off"}
    assert "max_concurrent_runs" not in drift["recommendation"]


@pytest.mark.parametrize("cards,closed,tokens,ln", [
    ([card(updated_at=NOW - 7200)], 10, None, lane()),
    ([card(updated_at=NOW - 60)], 31, None, lane()),
    ([card(status="done")], 31, None, lane()),
    ([card(title="Ordinary task", priority=1)], 31, None, lane()),
    ([card(lane="beta")], 31, None, lane()),
    ([card(updated_at=None)], 31, None, lane()),
    ([card(updated_at="not-a-time")], 31, None, lane()),
    ([card(updated_at=float("nan"))], 31, None, lane()),
    ([card(updated_at=NOW + 60)], 31, None, lane()),
    ([card()], 10, None, lane(effective_role_policy={"dials": None})),
    ([card()], 9, None, lane()),
    ([card()], 31, None, lane(effective_role_policy={"discover": "off"})),
    ([], 31, 429000, lane()),
])
def test_non_drift_controls(cards, closed, tokens, ln):
    assert bridge()._backlog_drift_health(
        ln, cards, closed_24h=closed, tokens_per_min=tokens, now=NOW)["status"] == "ok"


def test_high_burn_priority_and_explicit_progress():
    b = bridge()
    row = card(title="Ship product", priority=2)
    assert b._backlog_drift_health(lane(), [row], tokens_per_min=429000, now=NOW)["status"] == "warn"
    row["last_progress_at"] = NOW - 30
    assert b._backlog_drift_health(lane(), [row], closed_24h=31, now=NOW)["status"] == "ok"


@pytest.mark.parametrize("mode", ["advise", "auto", "off"])
def test_projection_is_read_only_and_preserves_controls(mode):
    b = bridge()
    ln = lane(guardian_mode=mode, max_concurrent_runs=12,
              role_policy={"build": "high", "accelerate": "high", "retro_hygiene": "med", "discover": "high"})
    view = {"guardian": {"guardian_mode": mode, "guardian_state": {"pending_suggestions": [{"id": "existing"}]}},
            "telemetry": {"metrics": {"closed24h": 31}},
            "health": {"status": "error"}}
    with mock.patch.object(b, "_cp_request", side_effect=AssertionError("no writes")):
        b._project_backlog_drift(view, ln, [card()], now=NOW)
    assert view["health"]["status"] == "error"
    assert view["telemetry"]["backlogDrift"]["status"] == "warn"
    suggestions = view["guardian"]["guardian_state"]["pending_suggestions"]
    assert len(suggestions) == (1 if mode == "off" else 2)
    assert suggestions[0] == {"id": "existing"}
    assert ln["max_concurrent_runs"] == 12
    assert ln["role_policy"]["build"] == "high"
    patch, _ = b._extract_portfolio_telemetry(view, {})
    assert patch["backlog_drift"]["status"] == "warn"
    assert b.compact_loop_view(view)["telemetry"]["backlogDrift"]["status"] == "warn"
