"""Contract tests for the Three-Column lane control bridge (no live writes)."""
from contextlib import nullcontext
import importlib.util
from pathlib import Path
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
    bridge._cp_request = Mock(return_value={"lane": {"effective_role_policy": {"dials": {"accelerate": "med"}}}})
    bridge.invalidate_cache = Mock()
    return bridge, tmp_path


@pytest.mark.parametrize("level,minutes", [("off", None), ("low", 120), ("med", 60), ("high", 30)])
def test_frequency_cp_then_atomic_cron_and_retry(env, level, minutes):
    bridge, home = env
    record = {"id": "job1", "schedule": {"kind": "interval", "minutes": 60}}
    events = []
    def cp(*args, **kw):
        if args[2] == "GET":
            return {"lanes": [{"name": "alpha", "effective_role_policy": {"dials": {"judge": "high", "accelerate": "low"}}}]}
        events.append("cp")
        assert kw["body"]["role_policy"]["dials"]["judge"] == "high"
        return {"lane": {"effective_role_policy": {"dials": {"accelerate": level}}}}
    def update(jid, updates):
        events.append("cron")
        record.update(updates)
        return dict(record)
    jobs = SimpleNamespace(use_cron_store=lambda home: nullcontext(), resolve_job_ref=Mock(return_value=record), update_job=Mock(side_effect=update), get_job=Mock(side_effect=lambda jid: dict(record)))
    with patch.dict(sys.modules, {"cron": SimpleNamespace(jobs=jobs)}), patch.object(bridge, "_cp_request", side_effect=cp):
        for _ in range(2):
            assert bridge.update_role_frequency(home, "alpha", {"dials": {"accelerate": level}})["ok"]
    assert events == ["cp", "cron", "cp", "cron"]
    assert record["enabled"] == (level != "off")
    if minutes:
        assert record["schedule"] == {"kind": "interval", "minutes": minutes}
    assert record["attach_to_session"] is False
    assert record["deliver"] == record["failure_deliver"] == "local"


def test_frequency_partial_failure_and_preset(env):
    bridge, home = env
    jobs = SimpleNamespace(use_cron_store=lambda home: nullcontext(), resolve_job_ref=Mock(return_value={"id": "j"}), update_job=Mock(side_effect=RuntimeError("disk full")))
    with patch.dict(sys.modules, {"cron": SimpleNamespace(jobs=jobs)}):
        with pytest.raises(RuntimeError, match="disk full"):
            bridge.update_role_frequency(home, "alpha", {"preset": "balanced"})
        assert bridge._cp_request.call_count == 1
        bridge._cp_request.side_effect = RuntimeError("CP unavailable")
        jobs.update_job.reset_mock()
        with pytest.raises(RuntimeError, match="CP unavailable"):
            bridge.update_role_frequency(home, "alpha", {"preset": "balanced"})
        jobs.update_job.assert_not_called()


def test_approval_contract_and_attribution(env):
    bridge, home = env
    payload = {"actor": "repopt:saturate", "approval_overrides": {"critic_promoter": {"limit_usd": 15, "ttl_seconds": 7200}, "vetter": None}}
    bridge.update_role_frequency(home, "a", payload)
    body = bridge._cp_request.call_args.kwargs["body"]
    assert body == {"actor": "operator:desktop", "approval_overrides": payload["approval_overrides"]}
    for bad in [True, 5.0, 10, "15", [], {}]:
        with pytest.raises(ValueError):
            bridge.update_role_frequency(home, "a", {"approval_overrides": {"critic_promoter": {"limit_usd": bad}}})


@pytest.mark.parametrize("mode,cap,ttl", [("elastic", None, None), ("pinned", 8, None), ("burst", 12, 7200), ("paused", 0, None), ("override_ci_guard", 4, 21600)])
def test_throttle_modes_and_human_pin(env, mode, cap, ttl):
    bridge, home = env
    bridge.update_throttle(home, "a", {"mode": mode, "max_concurrent_runs": cap, "ttl_seconds": ttl, "target_share_pct": 40, "actor": "repopt:watch-main"})
    body = bridge._cp_request.call_args.kwargs["body"]
    assert body["actor"] == "operator:desktop"
    assert "target_share_pct" not in body, "fleet pool share was removed; legacy field is ignored"
    if mode == "elastic":
        assert body["clear_max_concurrent_runs"] is True
    else:
        assert body["max_concurrent_runs"] == cap
        assert body["max_concurrent_runs_ttl_seconds"] == ttl
        assert "pin-red" in body["reason"]


@pytest.mark.parametrize("payload", [{"mode": []}, {"mode": "elastic", "max_concurrent_runs": 4}, {"mode": "pinned", "max_concurrent_runs": True}, {"mode": "pinned", "max_concurrent_runs": -1}, {"mode": "pinned", "max_concurrent_runs": 100_001}, {"mode": "burst", "max_concurrent_runs": 8}, {"mode": "paused", "ttl_seconds": 1}])
def test_throttle_rejects_invalid_before_write(env, payload):
    bridge, home = env
    with pytest.raises(ValueError):
        bridge.update_throttle(home, "a", payload)
    bridge._cp_request.assert_not_called()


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
        bridge._cp_request.return_value = {"runs": []}
        assert client.get("/lanes/a/role-logs?role=accelerate").json()["entries"] == []
        assert client.get("/lanes/a/role-logs?role=accelerate&limit=0").status_code == 400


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


def test_frequency_real_cron_profile_isolation(env):
    jobs = pytest.importorskip("cron.jobs")
    bridge, root = env
    homes = [root / "default", root / "profiles" / "other"]
    for home in homes:
        home.mkdir(parents=True, exist_ok=True)
        with jobs.use_cron_store(home):
            jobs.create_job("bounded manager pass", "every 60m", name="repo-manager-alpha", deliver="local")
    bridge._cp_request.return_value = {"lane": {"effective_role_policy": {"dials": {"accelerate": "high"}}}}
    bridge.update_role_frequency(homes[1], "alpha", {"preset": "blitz_build"})
    with jobs.use_cron_store(homes[0]):
        assert jobs.resolve_job_ref("repo-manager-alpha")["schedule"]["minutes"] == 60
    with jobs.use_cron_store(homes[1]):
        actual = jobs.resolve_job_ref("repo-manager-alpha")
        assert actual["schedule"]["minutes"] == 30
        assert actual["attach_to_session"] is False
        assert actual["deliver"] == actual["failure_deliver"] == "local"


def test_ensure_lane_session_reuses_existing_and_creates_when_missing(env):
    bridge, home = env
    # 1. Existing repopt: Relay session is reused without POST /v1/sessions
    bridge._cp_request.return_value = {
        "sessions": [
            {"id": "project_inbox_relay", "title": "Relay background tasks", "cwd": "/home/ubuntu/code/relay", "source": "desktop"},
            {"id": "local-existing-relay", "title": "repopt: Relay", "cwd": "/home/ubuntu/code/relay", "source": "desktop", "metadata": {"created_source": "desktop"}},
        ]
    }
    res = bridge.ensure_lane_session(home, "relay", {"repo_path": "/home/ubuntu/code/relay"})
    assert res == {
        "ok": True,
        "created": False,
        "session_id": "local-existing-relay",
        "title": "repopt: Relay",
        "cwd": "/home/ubuntu/code/relay",
    }
    assert all(call.args[2] != "POST" for call in bridge._cp_request.call_args_list)
    first_get_params = bridge._cp_request.call_args_list[0].kwargs["params"]
    assert first_get_params["local_created_sources"] == "desktop,gui,local"
    assert first_get_params["cwd_prefix"] == "/home/ubuntu/code/relay"

    # 2. Missing repopt: Relay (only project_inbox_relay present) creates repopt: Relay, re-homes cards, and archives inbox
    calls = []

    def fake_cp(url, tok, method, path, body=None, params=None, timeout=None):
        calls.append((method, path, body, params))
        if method == "GET" and path == "/v1/sessions":
            return {"sessions": [{"id": "project_inbox_relay", "title": "Relay background tasks", "cwd": "/home/ubuntu/code/relay", "source": "desktop"}]}
        if method == "POST" and path == "/v1/sessions":
            return {"session": {"id": body["id"], "title": body["title"]}}
        if method == "GET" and path == "/v1/cards":
            return {"cards": [
                {"id": "t_r0", "owning_session_id": "project_inbox_relay"},
                {"id": "t_other", "owning_session_id": "local-someone"},
            ]}
        return {"ok": True}

    bridge._cp_request.side_effect = fake_cp
    created = bridge.ensure_lane_session(home, "relay", {"repo_path": "/home/ubuntu/code/relay", "title": "relay"})
    assert created["ok"] is True
    assert created["created"] is True
    assert created["session_id"].startswith("local-")
    assert created["title"] == "repopt: Relay"
    assert created["cwd"] == "/home/ubuntu/code/relay"
    assert created["rehomed_cards"] == 1

    post_sessions = [c for c in calls if c[0] == "POST" and c[1] == "/v1/sessions"]
    assert len(post_sessions) == 1
    post_body = post_sessions[0][2]
    assert post_body["source"] == "desktop"
    assert post_body["metadata"]["created_source"] == "desktop"
    assert post_body["pinned"] is False
    assert post_body["cwd"] == "/home/ubuntu/code/relay"

    assert any(c[0] == "PATCH" and c[1] == "/v1/cards/t_r0" and c[2] == {"owning_session_id": created["session_id"]} for c in calls)
    assert any(c[0] == "POST" and c[1] == f"/v1/sessions/{created['session_id']}/refresh-outcome" for c in calls)
    assert any(c[0] == "PATCH" and c[1] == "/v1/sessions/project_inbox_relay" and c[2] == {"archived": True, "hidden": True} for c in calls)


def test_ensure_lane_session_route(env):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    bridge, home = env
    api = load("_lane_controls_ensure_api_test", HERE / "dashboard" / "plugin_api.py")
    app = fastapi.FastAPI()
    app.include_router(api.router)
    bridge._cp_request.return_value = {
        "sessions": [{"id": "local-relay-1", "title": "repopt: Relay", "cwd": "/home/ubuntu/code/relay", "source": "desktop"}]
    }
    with patch.object(api, "_inbox", return_value=SimpleNamespace(home=home)), patch.object(api, "_repopt", return_value=bridge):
        client = TestClient(app)
        resp = client.post("/lanes/relay/ensure-session", json={"repo_path": "/home/ubuntu/code/relay"})
        assert resp.status_code == 200
        assert resp.json()["session_id"] == "local-relay-1"
        assert resp.json()["created"] is False


@pytest.mark.parametrize('row', [
    {'id': 'unrelated', 'title': 'Fix a test', 'source': 'desktop'},
    {'id': 'cli', 'title': 'repopt: Relay', 'source': 'local', 'created_source': 'cli'},
    {'id': 'legacy', 'title': 'repopt: Relay', 'source': 'local'},
    {'id': 'wrong-lane', 'title': 'repopt: Other', 'source': 'desktop'},
])
def test_ensure_lane_session_never_reuses_unrelated_cwd_thread(env, row):
    bridge, home = env
    row = {**row, 'cwd': '/code/relay'}
    def cp(url, token, method, path, **kw):
        if method == 'GET' and path == '/v1/sessions':
            return {'sessions': [row]}
        return {'ok': True}
    bridge._cp_request.side_effect = cp
    result = bridge.ensure_lane_session(home, 'relay', {'repo_path': '/code/relay'})
    assert result['created'] is True
    assert result['session_id'] != row['id']
    created = [c.kwargs['body'] for c in bridge._cp_request.call_args_list
               if c.args[2:] == ('POST', '/v1/sessions')]
    assert len(created) == 1
    assert created[0]['source'] == 'desktop'
    assert created[0]['title'] == 'repopt: Relay'


def test_ensure_lane_session_reuses_display_title_and_peer_refreshed_desktop(env):
    bridge, home = env
    bridge._cp_request.return_value = {'sessions': [{
        'id': 'standing', 'title': 'repopt: Example Repo', 'source': 'local',
        'metadata': {'created_source': 'desktop'}, 'cwd': '/code/example',
    }]}
    result = bridge.ensure_lane_session(home, 'example', {
        'repo_path': '/code/example', 'title': 'Example Repo'})
    assert result['session_id'] == 'standing'
    assert result['created'] is False
    assert all(c.args[2] == 'GET' for c in bridge._cp_request.call_args_list)


@pytest.mark.parametrize('suffix', [' (Cont.)', ' (Cont. 3)', ' (cOnT. 12)'])
def test_lane_session_does_not_treat_retired_suffix_as_lane_identity(env, suffix):
    bridge, home = env
    row = {'id': 'rotated', 'title': 'repopt: Relay' + suffix, 'source': 'desktop'}
    bridge._cp_request.return_value = {'sessions': [row]}
    result = bridge.ensure_lane_session(home, 'relay')
    assert result['created'] is True
    assert result['session_id'] != 'rotated'
    assert result['title'] == 'repopt: Relay'


def test_lane_session_newest_active_wins_independent_of_order(env):
    bridge, home = env
    rows = [
        {'id': 'old', 'title': 'repopt: Relay', 'last_active': 100},
        {'id': 'new', 'title': 'repopt: Relay', 'last_activity_at': '2026-01-02T00:00:00Z'},
        {'id': 'archived', 'title': 'repopt: Relay (Cont. 3)', 'last_active': 9999999999, 'archived': True},
        {'id': 'middle', 'title': 'repopt: Relay', 'started_at': '2026-01-01T00:00:00+00:00'},
    ]
    for ordered in (rows, rows[::-1]):
        bridge._cp_request.return_value = {'sessions': [dict(r, source='desktop') for r in ordered]}
        result = bridge.ensure_lane_session(home, 'relay')
        assert result['session_id'] == 'new'
        assert result['created'] is False


def test_lane_session_reuses_scoped_identity_without_global_rotation_lookup(env):
    bridge, home = env
    def cp(*args, **kw):
        row = {'id': 'scoped', 'title': 'repopt: Relay', 'last_active': 100} if kw.get('params', {}).get('cwd_prefix') else {
            'id': 'global', 'title': 'repopt: Relay (Cont.)', 'last_active': 200}
        return {'sessions': [dict(row, source='desktop')]}
    bridge._cp_request.side_effect = cp
    result = bridge.ensure_lane_session(home, 'relay', {'repo_path': '/code/relay'})
    assert result['session_id'] == 'scoped'
    assert result['created'] is False
    assert bridge._cp_request.call_count == 1
    assert bridge._cp_request.call_args.kwargs['params']['cwd_prefix'] == '/code/relay'


@pytest.mark.parametrize('title', ['repopt: Relay (Cont.) notes', 'Relay Cont discussion', 'repopt: Relay Cont work'])
def test_lane_session_does_not_strip_cont_in_middle(env, title):
    bridge, _ = env
    row = {'id': 'unrelated', 'title': title, 'source': 'desktop'}
    assert bridge._lane_controls()._match_existing_lane_session([row], 'relay', '') is None


def test_build_main_incident_projects_broken_duration_fixer_and_progress(env):
    bridge, _ = env
    lane_controls = bridge._lane_controls()

    # 1. Healthy lane -> main_incident is None
    healthy_view = {"header": {"main": {"state": "green"}}, "saturation": {"main_state": "green"}, "active": []}
    lane_controls.enrich_view(healthy_view, {"max_concurrent_runs": 12}, wm_entry={"main_state": "green", "sha": "abcdef123456"})
    assert healthy_view["main_incident"] is None

    # 2. Red main with active fixer on worker-a1 + queued secondary fix card
    red_view = {
        "header": {"main": {"state": "unknown"}, "concurrency": {"running": 2, "max": 3}},
        "saturation": {"main_state": "red", "cap": 3, "restore_cap": 12},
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
        "saturation": {"main_state": "red", "cap": 3, "restore_cap": 12},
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
    unassigned_view = {"header": {"main": {"state": "red"}}, "saturation": {"main_state": "red", "cap": 3, "restore_cap": 12}, "active": []}
    lane_controls.enrich_view(unassigned_view, red_lane, wm_entry=wm)
    assert unassigned_view["main_incident"]["fix_state"] == "unassigned"
    assert unassigned_view["main_incident"]["primary_fixer"] is None


def test_match_existing_lane_session_preserves_stable_identity_over_retired_titles():
    lane_controls = load("_lane_controls_stable_identity_test", HERE / "lane_controls.py")
    sessions = [
        {"id": "parent", "title": "repopt: Hermes", "source": "desktop", "last_activity_at": "2026-12-09T09:00:00+00:00"},
        {"id": "cont1", "title": "repopt: Hermes (Cont.)", "source": "desktop", "last_activity_at": "2026-12-09T09:12:00+00:00"},
        {"id": "cont2", "title": "repopt: Hermes (Cont. 2)", "source": "desktop", "last_activity_at": "2026-12-09T09:05:00+00:00"},
    ]
    matched = lane_controls._match_existing_lane_session(sessions, "hermes", "/home/ubuntu/code/hermes", "Hermes")
    assert matched is not None
    assert matched["id"] == "parent"



@pytest.mark.parametrize("cap", [33, 44, 200])
def test_throttle_limit_has_no_32_slot_ceiling(env, cap):
    bridge, home = env
    bridge.update_throttle(home, "a", {"mode": "pinned", "max_concurrent_runs": cap, "ttl_seconds": None})
    assert bridge._cp_request.call_args.kwargs["body"]["max_concurrent_runs"] == cap
