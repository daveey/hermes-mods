"""Contract tests for the Three-Column lane control bridge (no live writes)."""
import importlib.util
from pathlib import Path
from email.message import Message
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

HERE = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env(tmp_path):
    bridge = load("_lane_controls_bridge_test", HERE / "repopt_bridge.py")
    bridge._cp_config = Mock(return_value=("https://example.com", "test"))
    lifecycle = {"paused": False, "pause_epoch": 4}
    def request(base, token, method, path, **kwargs):
        if method == "GET" and path.endswith("/policy"):
            return {"revision": 7}
        if method == "PATCH" and path.endswith("/policy"):
            return {"policy": {"revision": 8}, "revision": 8}
        if method == "POST" and path.endswith(("/pause", "/resume")):
            lifecycle["paused"] = path.endswith("/pause")
            return {"lane": {"name": "a", **lifecycle}}
        if method == "GET" and path == "/v1/lanes":
            return {"lanes": [{"name": name, "max_concurrent_runs": None, **lifecycle} for name in ("a", "alpha", "lane/space")]}
        raise AssertionError((method, path, kwargs))
    bridge._cp_request = Mock(side_effect=request)
    bridge.invalidate_cache = Mock()
    return bridge, tmp_path


@pytest.mark.parametrize("level", ["off", "low", "med", "high", "future-registry-level"])
def test_frequency_is_thin_policy_write_without_cron(env, level):
    bridge, home = env
    jobs = Mock()
    with patch.dict(sys.modules, {"cron": SimpleNamespace(jobs=jobs)}):
        out = bridge.update_role_frequency(home, "lane/space", {"dials": {"accelerate": level}, "ttl_seconds": 600})
    calls = bridge._cp_request.call_args_list
    assert [(c.args[2], c.args[3]) for c in calls] == [
        ("GET", "/v1/lanes/lane%2Fspace/policy"),
        ("PATCH", "/v1/lanes/lane%2Fspace/policy"), ("GET", "/v1/lanes")]
    assert calls[1].kwargs["body"] == {
        "actor": "operator:desktop", "reason": "desktop lane policy update",
        "expected_revision": 7, "changes": {"roles.dials.accelerate": level}, "ttl_seconds": 600}
    assert out["ok"] and out["lane"]["name"] == "lane/space"
    assert "cron" not in out
    assert not jobs.mock_calls


def test_preset_and_cp_failure(env):
    bridge, home = env
    bridge.update_role_frequency(home, "alpha", {"preset": "new-registry-preset"})
    assert bridge._cp_request.call_args_list[1].kwargs["body"]["changes"] == {"roles.preset": "new-registry-preset"}
    bridge._cp_request.reset_mock(side_effect=True)
    bridge._cp_request.side_effect = RuntimeError("CP unavailable")
    with pytest.raises(RuntimeError, match="CP unavailable"):
        bridge.update_role_frequency(home, "alpha", {"preset": "balanced"})
    assert bridge._cp_request.call_count == 1
    bridge.invalidate_cache.assert_called_with("alpha")


def test_approval_contract_and_attribution(env):
    bridge, home = env
    payload = {"actor": "repopt:saturate", "approval_overrides": {"critic_promoter": {"limit_usd": 15, "ttl_seconds": 7200}, "vetter": None}}
    with pytest.raises(ValueError, match="same TTL"):
        bridge.update_role_frequency(home, "a", payload)
    bridge._cp_request.assert_not_called()

    payload["approval_overrides"]["vetter"] = {"limit_usd": 30, "ttl_seconds": 7200}
    bridge.update_role_frequency(home, "a", payload)
    calls = bridge._cp_request.call_args_list
    assert [(c.args[2], c.args[3]) for c in calls] == [
        ("GET", "/v1/lanes/a/policy"), ("PATCH", "/v1/lanes/a/policy"), ("GET", "/v1/lanes")]
    assert calls[1].kwargs["body"] == {
        "actor": "operator:desktop", "reason": "desktop lane policy update", "expected_revision": 7,
        "changes": {"approvals.critic_promoter": {"limit_usd": 15}, "approvals.vetter": {"limit_usd": 30}},
        "ttl_seconds": 7200}


def test_throttle_only_clears_legacy_cap(env):
    bridge, home = env
    out = bridge.update_throttle(home, "a", {"mode": "elastic", "max_concurrent_runs": None, "target_share_pct": 40})
    assert out["mode"] == "elastic" and out["lane"]["max_concurrent_runs"] is None
    assert bridge._cp_request.call_args_list[1].kwargs["body"] == {
        "actor": "operator:desktop", "reason": "desktop elastic", "expected_revision": 7,
        "changes": {"throttle.mode": "elastic", "throttle.cap": None}}


@pytest.mark.parametrize("payload", [{"mode": []}, {"mode": "elastic", "max_concurrent_runs": 4}, {"mode": "pinned", "max_concurrent_runs": True}, {"mode": "pinned", "max_concurrent_runs": -1}, {"mode": "pinned", "max_concurrent_runs": 100_001}, {"mode": "burst", "max_concurrent_runs": 8}, {"mode": "paused"}, {"mode": "elastic", "ttl_seconds": 7200}])
def test_throttle_rejects_invalid_before_write(env, payload):
    bridge, home = env
    with pytest.raises(ValueError):
        bridge.update_throttle(home, "a", payload)
    bridge._cp_request.assert_not_called()


@pytest.mark.parametrize("cap", [0, 1, 33, "5", True, -1])
def test_governor_rejects_all_non_null_caps_before_any_request(env, cap):
    bridge, home = env
    with pytest.raises(ValueError, match="uncapped"):
        bridge.update_lane_governor(home, "a", {"max_concurrent_runs": cap, "paused": True})
    bridge._cp_request.assert_not_called()


@pytest.mark.parametrize("paused,expected", [(True, None), (False, 4), (False, 9)])
def test_governor_lifecycle_and_authoritative_readback(env, paused, expected):
    bridge, home = env
    payload = {"paused": paused, "reason": "operator action"}
    if not paused:
        payload["expected_epoch"] = expected
    out = bridge.update_lane_governor(home, "a", payload)
    calls = bridge._cp_request.call_args_list
    posts = [c for c in calls if c.args[2] == "POST"]
    assert len(posts) == 1
    assert posts[0].args[3] == "/v1/lanes/a/" + ("pause" if paused else "resume")
    assert posts[0].kwargs["body"] == {"actor": "operator:desktop", "reason": "operator action", **({"expected_epoch": expected} if not paused else {})}
    assert calls[-1].args[2:] == ("GET", "/v1/lanes")
    assert out["ok"] and out["lane"]["max_concurrent_runs"] is None
    assert all(c.args[2] != "PUT" for c in calls)


@pytest.mark.parametrize("paused", [True, False])
@pytest.mark.parametrize("clear_field", ["max_concurrent_runs", "clear_max_concurrent_runs"])
def test_governor_rejects_combined_policy_and_lifecycle_before_write(env, paused, clear_field):
    bridge, home = env
    payload = {"paused": paused, "expected_epoch": 3,
               clear_field: None if clear_field == "max_concurrent_runs" else True}
    with pytest.raises(ValueError, match="separate"):
        bridge.update_lane_governor(home, "a", payload)
    bridge._cp_request.assert_not_called()


def test_governor_clear_uses_policy_not_legacy_put(env):
    bridge, home = env
    out = bridge.update_lane_governor(home, "a", {"max_concurrent_runs": None})
    assert out["ok"]
    assert bridge._cp_request.call_args_list[1].args[2:] == ("PATCH", "/v1/lanes/a/policy")
    assert bridge._cp_request.call_args_list[1].kwargs["body"]["changes"] == {"throttle.mode": "elastic", "throttle.cap": None}


@pytest.mark.parametrize("response,message", [({}, "revision"), ({"revision": True}, "revision")])
def test_missing_revision_never_writes(env, response, message):
    bridge, home = env
    bridge._cp_request.side_effect = None
    bridge._cp_request.return_value = response
    with pytest.raises(RuntimeError, match=message):
        bridge.update_role_frequency(home, "a", {"preset": "balanced"})
    assert bridge._cp_request.call_count == 1


def test_policy_conflict_is_not_retried(env):
    import urllib.error
    bridge, home = env
    bridge._cp_request.side_effect = [{"revision": 7}, urllib.error.HTTPError("url", 409, "stale", Message(), None)]
    with pytest.raises(urllib.error.HTTPError) as caught:
        bridge.update_role_frequency(home, "a", {"preset": "balanced"})
    assert caught.value.code == 409
    assert bridge._cp_request.call_count == 2
    bridge.invalidate_cache.assert_called_once_with("a")


@pytest.mark.parametrize("response", [{}, {"lanes": [{"name": "other"}]}, TimeoutError()])
@pytest.mark.parametrize("lifecycle", [False, True])
def test_acknowledgement_survives_failed_readback(env, response, lifecycle):
    bridge, home = env
    ack = {"lane": {"name": "a", "paused": True, "pause_epoch": 7}} if lifecycle else {"policy": {}, "revision": 8}
    bridge._cp_request.side_effect = [ack, response] if lifecycle else [{"revision": 7}, ack, response]
    out = (bridge.update_lane_governor(home, "a", {"paused": True}) if lifecycle
           else bridge.update_throttle(home, "a", {"mode": "elastic"}))
    assert out["ok"] and out["refresh_confirmed"] is False
    assert all(out[key] == value for key, value in ack.items())
    assert [call.args[2] for call in bridge._cp_request.call_args_list] == (
        ["POST", "GET"] if lifecycle else ["GET", "PATCH", "GET"]
    )
    bridge.invalidate_cache.assert_called_once_with("a")


@pytest.mark.parametrize("readback,confirmed", [
    ({"paused": False, "pause_epoch": 7}, False),
    ({"paused": False, "pause_epoch": 8}, False),
    ({"paused": True}, False),
    ({"paused": True, "pause_epoch": 8}, True),
    ({"paused": False, "pause_epoch": 9}, True),
])
def test_lifecycle_readback_must_not_replace_newer_ack(env, readback, confirmed):
    bridge, home = env
    ack = {"lane": {"name": "a", "paused": True, "pause_epoch": 8}}
    bridge._cp_request.side_effect = [ack, {"lanes": [{"name": "a", **readback}]}]
    out = bridge.update_lane_governor(home, "a", {"paused": True})
    assert out["refresh_confirmed"] is confirmed
    assert out["lane"] == ({"name": "a", **readback} if confirmed else ack["lane"])
    assert bridge._cp_request.call_count == 2




@pytest.mark.parametrize("row,confirmed", [
    ({"max_concurrent_runs": 3}, False),
    ({}, False),
    ({"max_concurrent_runs": None, "available_actions": ["clear_concurrency"]}, False),
    ({"max_concurrent_runs": None, "available_actions": []}, True),
])
def test_cap_clear_does_not_confirm_stale_projection(env, row, confirmed):
    bridge, home = env
    ack = {"policy": {"revision": 8}, "revision": 8}
    bridge._cp_request.side_effect = [{"revision": 7}, ack, {"lanes": [{"name": "a", **row}]}]
    out = bridge.update_throttle(home, "a", {"mode": "elastic"})
    assert out["refresh_confirmed"] is confirmed
    assert out["policy"] == ack["policy"]
    if not confirmed:
        assert "lane" not in out


def test_governor_resume_requires_explicit_epoch(env):
    bridge, home = env
    with pytest.raises(ValueError, match="expected_epoch"):
        bridge.update_lane_governor(home, "a", {"paused": False})
    bridge._cp_request.assert_not_called()


def test_resume_conflict_is_not_retried_or_replaced_with_cap(env):
    import urllib.error
    bridge, home = env
    bridge._cp_request.side_effect = urllib.error.HTTPError("url", 409, "stale", Message(), None)
    with pytest.raises(urllib.error.HTTPError):
        bridge.update_lane_governor(home, "a", {"paused": False, "expected_epoch": 3})
    assert bridge._cp_request.call_count == 1
    assert bridge._cp_request.call_args.args[2:] == ("POST", "/v1/lanes/a/resume")
    assert bridge._cp_request.call_args.kwargs["body"]["expected_epoch"] == 3


@pytest.mark.parametrize("role", ["accelerate", "retro", "scout", "probes"])
def test_manual_triggers(env, role):
    bridge, home = env
    bridge._cp_request.side_effect = [{"card_id": "c"}, {"card": {"id": "c", "worker_session_id": "s"}}] if role in {"accelerate", "retro"} else [{"card": {"id": "c", "worker_session_id": None}}]
    result = bridge.trigger_role(home, "a", {"role": role, "idempotency_key": "click1"})
    assert result == {"ok": True, "card_id": "c", "session_id": "s" if role in {"accelerate", "retro"} else None}
    body = bridge._cp_request.call_args_list[0].kwargs["body"]
    assert (body.get("actor") or body.get("created_by")) == "operator:desktop"
    if role in {"scout", "probes"}:
        assert body["max_runs"] == 1 and body["max_retries"] == 0
        assert body["assignee"] == "default"


def test_log_normalization_and_session_scope(env):
    bridge, home = env
    runs = [{"session_id": "s", "role": "scout"}]
    msgs = [{"created_at": "now", "role": "assistant", "channel": "analysis", "content": "summary"},
            {"role": "assistant", "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}, {"function": {"name": "kanban_comment", "arguments": "{}"}}, {"function": {"name": "kanban_complete", "arguments": "{}"}}]}]
    bridge._cp_request.side_effect = [{"runs": runs}, {"messages": msgs}]
    result = bridge.get_role_logs(home, "a", "scout")
    assert [e["kind"] for e in result["entries"]] == ["thought", "tool", "mutation", "done"]
    assert bridge._cp_request.call_args.kwargs["params"] == {"channel": "all", "order": "latest", "limit": 80}
    bridge._cp_request.side_effect = None
    bridge._cp_request.return_value = {"runs": runs}
    with pytest.raises(KeyError):
        bridge.get_role_logs(home, "a", "scout", "unrelated")


def test_enrich_preserves_measured_signals_and_unknowns(env):
    bridge, _ = env
    mod = bridge._lane_controls()
    view = {
        "role_timeline": [{"role": "accelerate", "tok_per_min": 15}],
        "active": [
            {"card_id": "c", "group": "running", "status": "running"},
            {"card_id": "m", "group": "manager", "status": "blocked"},
            {"card_id": "ci", "group": "pr_ci", "status": "scheduled"},
            {"card_id": "mq", "group": "merge_queue", "status": "scheduled"},
            {"card_id": "ny", "group": "needs_you", "status": "blocked"},
        ],
        "waiting_on_you": [{"card_id": "a"}],
        "pending_idea_approvals": [{"proposal_id": "p"}],
    }
    summary = {"unblocked": 1, "priorities_changed": 2, "cards_created": 0, "caps_changed": 1}
    lane = {"asks": [{"card_id": "a"}, {"card_id": "b"}], "guardian_state": {"active_meta_ops": [{"role": "accelerate", "numerical_summary": summary}]}, "max_concurrent_runs_set_by": "operator:desktop"}
    result = mod.enrich_view(view, lane)
    assert len(result["waiting_on_you"]) == 3
    assert result["live_tokens_per_min"] == 15
    assert result["active_meta_ops"][0]["numerical_summary"] == summary
    assert [r["card_id"] for r in result["working_now"]] == ["c"]
    assert result["throttle_attribution"]["set_by"] == "operator:desktop"
    assert mod.enrich_view({}, {})["live_tokens_per_min"] is None


def test_routes_use_real_bridge(env):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    bridge, home = env
    api = load("_lane_controls_api_test", HERE / "dashboard" / "plugin_api.py")
    app = fastapi.FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)), patch.object(api, "_repopt", return_value=bridge):
        client = TestClient(app)
        assert client.put("/lanes/a/throttle", json={"mode": "elastic"}).status_code == 200
        assert client.put("/lanes/a/throttle", json={"mode": "bad"}).status_code == 400
        assert client.put("/lanes/a/role-frequency", json={"approval_overrides": {"critic_promoter": {"limit_usd": "ask_all"}}}).status_code == 200
        assert client.post("/lanes/a/trigger-role", json={"role": "unknown"}).status_code == 400
        bridge._cp_request.side_effect = None
        bridge._cp_request.return_value = {"runs": []}
        assert client.get("/lanes/a/role-logs?role=accelerate").json()["entries"] == []
        assert client.get("/lanes/a/role-logs?role=accelerate&limit=0").status_code == 400


def test_dashboard_lifecycle_uncapped_and_preset_routes(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    bridge, home = env
    api = load("_lane_controls_complete_routes", HERE / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)), patch.object(api, "_repopt", return_value=bridge):
        client = TestClient(app)
        for action in ("pause", "resume"):
            bridge._cp_request.reset_mock()
            response = client.post(f"/lanes/a/{action}", json={"expected_epoch": 19})
            assert response.status_code == 200
            post = next(c for c in bridge._cp_request.call_args_list if c.args[2] == "POST")
            assert post.args[3] == f"/v1/lanes/a/{action}"
            if action == "resume":
                assert post.kwargs["body"]["expected_epoch"] == 19
        assert client.put("/lanes/a/throttle", json={"mode": "uncapped"}).status_code == 200
        bridge._cp_request.reset_mock()
        response = client.put("/loops/lanes/a/role-policy", json={"preset": "future-preset", "dials": {"future": "future-level"}, "ttl_seconds": 600})
        assert response.status_code == 200
        write = next(c for c in bridge._cp_request.call_args_list if c.args[2] == "PATCH")
        assert write.kwargs["body"]["changes"] == {"roles.preset": "future-preset", "roles.dials.future": "future-level"}
        assert write.kwargs["body"]["expected_revision"] == 7
        assert write.kwargs["body"]["ttl_seconds"] == 600
        bridge._cp_request.reset_mock()
        original = bridge._cp_request.side_effect
        def current(*args, **kwargs):
            if args[2] == "GET" and args[3].endswith("/policy"):
                return {"revision": 7, "switches": {"roles.preset": {}, "roles.dials.future": {}, "budget.daily_card_cap": {}}}
            return original(*args, **kwargs)
        bridge._cp_request.side_effect = current
        assert client.put("/loops/lanes/a/role-policy", json={"clear": True}).status_code == 200
        write = next(c for c in bridge._cp_request.call_args_list if c.args[2] == "PATCH")
        assert write.kwargs["body"]["changes"] == {"roles.preset": None, "roles.dials.future": None}
        for path in ("/loops/lanes/a/role-policy", "/lanes/a/role-frequency"):
            bridge._cp_request.reset_mock()
            assert client.put(path, json={"preset": "balanced", "max_concurrent_runs": 1}).status_code == 400
            bridge._cp_request.assert_not_called()


def test_routes_map_cp_timeout_and_url_errors_cleanly(env):
    import urllib.error
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    bridge, home = env
    api = load("_lane_controls_api_timeout_test", HERE / "dashboard" / "plugin_api.py")
    app = fastapi.FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)), patch.object(api, "_repopt", return_value=bridge):
        client = TestClient(app)
        bridge._cp_request.side_effect = TimeoutError("timed out")
        resp = client.put("/lanes/a/role-frequency", json={"approval_overrides": {"critic_promoter": {"limit_usd": 30}}})
        assert resp.status_code == 504
        assert "timed out" in resp.json()["detail"].lower()
        assert bridge._cp_request.call_args.kwargs["timeout"] == 20.0

        bridge._cp_request.side_effect = urllib.error.URLError(TimeoutError("socket timed out"))
        assert client.put("/lanes/a/role-frequency", json={"approval_overrides": {"critic_promoter": {"limit_usd": 30}}}).status_code == 504

        bridge._cp_request.side_effect = urllib.error.URLError("connection refused")
        assert client.put("/lanes/a/role-frequency", json={"approval_overrides": {"critic_promoter": {"limit_usd": 30}}}).status_code == 502


@pytest.mark.parametrize("sid", ["canonical", "renamed-continuation", "bound:exact-id"])
def test_ensure_lane_session_uses_only_cp_binding(env, sid):
    bridge, home = env
    bridge._cp_request.side_effect = None
    bridge._cp_request.return_value = {"lanes": [
        {"name": "other", "session_id": "wrong"},
        {"name": "relay", "session_id": sid},
    ]}
    result = bridge.ensure_lane_session(home, "relay", {"repo_path": "/code/other", "title": "Other"})
    assert {k: result[k] for k in ("ok", "created", "session_id")} == {"ok": True, "created": False, "session_id": sid}
    assert result["contract"]["alignment"] == "not verified"
    assert "OPTIMIZE.md" in result["context"]
    bridge._cp_request.assert_called_once_with("https://example.com", "test", "GET", "/v1/lanes")
    bridge.invalidate_cache.assert_not_called()


@pytest.mark.parametrize("response,error", [
    ({"lanes": []}, KeyError),
    ({"lanes": [{"name": "other", "session_id": "lookalike"}]}, KeyError),
    ({"lanes": [{"name": "relay"}]}, RuntimeError),
    ({"lanes": [{"name": "relay", "session_id": None}]}, RuntimeError),
    ({"lanes": [{"name": "relay", "session_id": ""}]}, RuntimeError),
    ({"lanes": [{"name": "relay", "session_id": 12}]}, RuntimeError),
    ({"sessions": [{"id": "lookalike", "title": "repopt: Relay", "cwd": "/code/relay"}]}, KeyError),
])
def test_ensure_lane_session_missing_binding_fails_without_writes(env, response, error):
    bridge, home = env
    bridge._cp_request.side_effect = None
    bridge._cp_request.return_value = response
    with pytest.raises(error):
        bridge.ensure_lane_session(home, "relay", {"repo_path": "/code/relay"})
    bridge._cp_request.assert_called_once_with("https://example.com", "test", "GET", "/v1/lanes")


def test_ensure_lane_session_route(env):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    bridge, home = env
    api = load("_lane_controls_ensure_api_test", HERE / "dashboard" / "plugin_api.py")
    app = fastapi.FastAPI()
    app.include_router(api.router)
    bridge._cp_request.side_effect = None
    bridge._cp_request.return_value = {"lanes": [{"name": "relay", "session_id": "local-relay-1"}]}
    with patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)), patch.object(api, "_repopt", return_value=bridge):
        client = TestClient(app)
        resp = client.post("/lanes/relay/ensure-session", json={"repo_path": "/code/relay"})
        assert resp.status_code == 200
        result = resp.json()
        assert result["session_id"] == "local-relay-1" and result["created"] is False
        assert "OPTIMIZE.md" in result["context"]
        bridge._cp_request.assert_called_once_with("https://example.com", "test", "GET", "/v1/lanes")


def test_build_main_incident_projects_broken_duration_fixer_and_progress(env):
    bridge, _ = env
    lane_controls = bridge._lane_controls()

    # 1. Healthy lane -> main_incident is None
    healthy_view = {"header": {"main": {"state": "green"}}, "active": []}
    lane_controls.enrich_view(healthy_view, {"max_concurrent_runs": 12}, wm_entry={"main_state": "green", "sha": "abcdef123456"})
    assert healthy_view["main_incident"] is None

    # 2. Red main with active fixer on worker-a1 + queued secondary fix card
    red_view = {
        "header": {"main": {"state": "unknown"}, "concurrency": {"running": 2, "max": 3}},
        "active": [
            {
                "card_id": "t_fix_1",
                "title": "fix-main: restore green main CI on craftmax [repopt:saturate:fix_main]",
                "status": "running",
                "phase": "working",
                "claimed_at": "2026-12-09T03:38:23+00:00",
                "lease": {"owner": "worker-a1", "health": "ok", "last_heartbeat_at": "2026-12-09T04:14:37+00:00"},
                "runs": 7,
                "consecutive_failures": 0,
                "wip": {"branch": "wip/t_fix_1"},
                "working_session_id": "card_sess_t_fix_1",
                "info": "gh run 48216804873 completed (failure)",
            },
            {
                "card_id": "t_other",
                "title": "feat: unrelated feature work",
                "status": "running",
                "lease": {"owner": "worker-a2", "health": "ok"},
            },
        ],
        "working_soon": [
            {
                "card_id": "t_fix_2",
                "title": "fix(main): d1b-product-evidence test fails after #103",
                "state": "READY",
                "runs": 1,
            }
        ],
    }
    red_lane = {
        "max_concurrent_runs": 3,
        "max_concurrent_runs_set_by": "repopt:watch-main",
        "max_concurrent_runs_set_at": "2026-12-09T01:10:13+00:00",
        "max_concurrent_runs_reason": "red_main_cap: fabric-26-3-smoke on c43376f9 [restore_cap=12]",
    }
    wm = {"main_state": "red", "sha": "43e323806700fddbcd65b9736828efeb3017c478"}
    lane_controls.enrich_view(red_view, red_lane, wm_entry=wm)

    assert red_view["header"]["main"]["state"] == "red"
    assert red_view["header"]["main"]["sha"] == "43e32380"
    inc = red_view["main_incident"]
    assert inc is not None
    assert inc["broken"] is True
    assert inc["broken_since"] == "2026-12-09T01:10:13+00:00"
    assert inc["trigger_reason"] == "fabric-26-3-smoke on c43376f9"
    assert inc["sha"] == "43e32380"
    assert inc["cap"] == 3
    assert inc["restore_cap"] == 12
    assert inc["fix_state"] == "fixing"
    assert inc["queued_count"] == 1
    assert inc["primary_fixer"]["card_id"] == "t_fix_1"
    assert inc["primary_fixer"]["worker"] == "worker-a1"
    assert inc["primary_fixer"]["runs"] == 7
    assert inc["primary_fixer"]["wip_branch"] == "wip/t_fix_1"
    assert inc["primary_fixer"]["progress"] == "gh run 48216804873 completed (failure)"

    # 3. Red main with fix-main card in queue.parked.rows (scheduled on CI) -> fix_state == "waiting",
    # and dependency-blocked card in queue.waiting -> status == "blocked"
    waiting_view = {
        "header": {"main": {"state": "red"}},
        "active": [],
        "queue": {
            "parked": {
                "count": 1,
                "by_reason": {"github_run": 1},
                "rows": [
                    {
                        "card_id": "t_fix_wait",
                        "title": "fix-main: restore green main CI on craftmax [repopt:saturate:fix_main]",
                        "runs": 7,
                        "info": "waiting on github_run",
                    }
                ],
            },
            "waiting": [
                {
                    "card_id": "t_fix_dep_blocked",
                    "title": "fix(main): blocked on dependency",
                    "runs": 1,
                }
            ],
        },
    }
    lane_controls.enrich_view(waiting_view, red_lane, wm_entry=wm)
    assert waiting_view["main_incident"]["fix_state"] == "waiting"
    assert waiting_view["main_incident"]["primary_fixer"]["card_id"] == "t_fix_wait"
    assert waiting_view["main_incident"]["primary_fixer"]["status"] == "scheduled"
    dep_fixer = [f for f in waiting_view["main_incident"]["fixers"] if f["card_id"] == "t_fix_dep_blocked"][0]
    assert dep_fixer["status"] == "blocked"

    # 4. Red main with no fix card -> unassigned
    unassigned_view = {"header": {"main": {"state": "red"}}, "active": []}
    lane_controls.enrich_view(unassigned_view, red_lane, wm_entry=wm)
    assert unassigned_view["main_incident"]["fix_state"] == "unassigned"
    assert unassigned_view["main_incident"]["primary_fixer"] is None


def test_dashboard_rejects_edits_from_stale_policy_and_pause_snapshots(env):
    import asyncio
    from urllib.error import HTTPError

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    bridge, home = env
    api = load("_lane_controls_conflicts", HERE / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    revision, epoch, paused = 4, 12, True
    switches = {"roles.dials.build": {"effective": "low", "active": True}}
    schema = {"switches": [{"key": "roles.dials.build", "values": ["future-level"]}]}

    def request(base, token, method, path, *, body=None, **kwargs):
        nonlocal paused
        if method == "GET" and path == "/v1/lanes/policy/schema":
            return schema
        if method == "GET" and path == "/v1/lanes/a/policy":
            return {"revision": revision, "switches": switches}
        if method == "GET" and path == "/v1/lanes":
            return {"lanes": [{"name": "a", "paused": paused, "pause_epoch": epoch}]}
        if method == "PATCH" and path == "/v1/lanes/a/policy":
            if body["expected_revision"] != revision:
                raise HTTPError(path, 409, "stale policy revision", None, None)
            switches.update(body["changes"])
            return {"policy": {"revision": revision, "switches": switches}}
        if method == "POST" and path == "/v1/lanes/a/resume":
            if body["expected_epoch"] != epoch:
                raise HTTPError(path, 409, "stale pause epoch", None, None)
            paused = False
            return {"lane": {"name": "a", "paused": paused, "pause_epoch": epoch}}
        raise AssertionError((method, path))

    bridge._cp_request.side_effect = request
    async def exercise_routes():
        nonlocal revision, epoch
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/lanes/policy/schema")).json() == schema
            path = "/loops/lanes/a/role-policy"
            displayed = (await client.get(path)).json()
            assert displayed == {"revision": 4, "switches": switches}
            displayed_epoch = epoch
            revision, epoch = 9, 13
            preserved = switches.copy()

            for route, change in ((path, {"clear": True}), ("/lanes/a/role-frequency", {"dials": {"build": "future-level"}})):
                response = await client.put(route, json={**change, "expected_revision": displayed["revision"]})
                assert response.status_code == 409
                assert bridge._cp_request.call_args.kwargs["body"]["expected_revision"] == 4
                assert switches == preserved

            bridge._cp_request.reset_mock()
            mixed = await client.put(path, json={
                "dials": {"build": "future-level"}, "ttl_seconds": 600,
                "approval_overrides": {"vetter": {"limit_usd": "invalid", "ttl_seconds": 7200}},
                "expected_revision": revision,
            })
            assert mixed.status_code == 400
            assert "same TTL" in mixed.json()["detail"]
            assert switches == preserved
            bridge._cp_request.assert_not_called()

            for payload in ({}, {"expected_epoch": None}, {"expected_epoch": True},
                            {"expected_epoch": -1}, {"expected_epoch": 1.0}):
                assert (await client.post("/lanes/a/resume", json=payload)).status_code == 400
                bridge._cp_request.assert_not_called()
                assert paused
            assert (await client.post("/lanes/a/resume", json={
                "expected_epoch": displayed_epoch, "clear_max_concurrent_runs": True,
                "max_concurrent_runs": None,
            })).status_code == 409
            assert bridge._cp_request.call_count == 1
            assert bridge._cp_request.call_args.kwargs["body"]["expected_epoch"] == 12
            assert paused

    async def run_inline(fn, *args):
        return fn(*args)

    with (
        patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)),
        patch.object(api, "_repopt", return_value=bridge),
        patch.object(api, "asyncio", SimpleNamespace(to_thread=run_inline)),
    ):
        asyncio.run(exercise_routes())
