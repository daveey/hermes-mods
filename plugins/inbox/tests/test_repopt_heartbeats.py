"""Loop cron, gateway, and watch-main heartbeat health."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        _make_git_dir,
        _write_minimal_repopt,
        _build_fake_repoptimizer,
        LoopHeartbeatsFixture,
    )
else:
    from repopt_test_helpers import (
        _make_git_dir,
        _write_minimal_repopt,
        _build_fake_repoptimizer,
        LoopHeartbeatsFixture,
    )


class LoopHeartbeatsTests(LoopHeartbeatsFixture, unittest.TestCase):
    def test_graceful_fallback_when_files_absent(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=1_700_000_000.0)
        sh = res["system_health"]
        self.assertIsNone(sh["gateway"])
        self.assertFalse(sh["watch_main"]["present"])
        self.assertFalse(sh["watch_main"]["stale"])
        self.assertEqual(sh["degraded_count"], 0)
        self.assertEqual(sh["alerts"], [])
        self.assertEqual(
            res["per_lane"]["babybear"],
            {"manager": None, "watch_main": None, "stalled": False, "status": "ok"},
        )


    def test_healthy_state_across_watch_main_cron_and_gateway(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "state").mkdir(parents=True)
        (self.home / "cron").mkdir(parents=True)
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": "2026-12-06T15:58:00Z",
                "lanes": {
                    "babybear": {
                        "ok": True,
                        "action": "steady",
                        "main_state": "green",
                        "error": None,
                        "consecutive_errors": 0,
                        "last_run_at": "2026-12-06T15:58:00Z",
                        "last_ok_at": "2026-12-06T15:58:00Z",
                    }
                },
            }),
            encoding="utf-8",
        )
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-bb-1",
                        "name": "repo-manager-babybear",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 120},
                        "last_status": "ok",
                        "last_run_at": "2026-12-06T15:42:00Z",
                        "last_error": None,
                        "failure_streak": 0,
                    }
                ]
            }),
            encoding="utf-8",
        )
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout=(
                "ActiveState=active\n"
                "SubState=running\n"
                "NRestarts=0\n"
                "ActiveEnterTimestamp=Sun 2026-12-06 10:00:00 UTC\n"
            ),
        )
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(self.bridge.subprocess, "run", return_value=fake_proc),
        ):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=now_ts)

        sh = res["system_health"]
        self.assertEqual(sh["degraded_count"], 0)
        self.assertEqual(sh["alerts"], [])
        self.assertFalse(sh["gateway"]["degraded"])
        self.assertFalse(sh["gateway"]["crash_looping"])
        self.assertTrue(sh["watch_main"]["present"])
        self.assertFalse(sh["watch_main"]["stale"])
        self.assertAlmostEqual(sh["watch_main"]["age_s"], 120.0, places=1)

        bb = res["per_lane"]["babybear"]
        self.assertEqual(bb["status"], "ok")
        self.assertFalse(bb["stalled"])
        self.assertFalse(bb["manager"]["stale"])
        self.assertEqual(bb["manager"]["consecutive_failures"], 0)
        self.assertTrue(bb["watch_main"]["ok"])
        self.assertFalse(bb["watch_main"]["stale"])


    def test_failing_cron_consecutive_failures_and_stale(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "cron").mkdir(parents=True)
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-bb-fail",
                        "name": "repo-manager-babybear",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 120},
                        "last_status": "error",
                        "last_run_at": "2026-12-06T14:00:00Z",
                        "last_success_at": "2026-12-06T10:00:00Z",
                        "last_error": "Subscription quota unavailable",
                        "failure_streak": 3,
                    }
                ]
            }),
            encoding="utf-8",
        )
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=now_ts)

        bb = res["per_lane"]["babybear"]
        self.assertEqual(bb["status"], "error")
        self.assertTrue(bb["stalled"])
        self.assertEqual(bb["manager"]["consecutive_failures"], 3)
        self.assertTrue(bb["manager"]["stale"])
        self.assertAlmostEqual(bb["manager"]["last_success_age_s"], 21600.0, places=1)
        self.assertEqual(bb["manager"]["last_error"], "Subscription quota unavailable")

        alerts = res["system_health"]["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["source"], "manager")
        self.assertEqual(alerts[0]["severity"], "error")
        self.assertIn("x3", alerts[0]["title"])
        self.assertIn("Subscription quota unavailable", alerts[0]["detail"])


    def test_watch_main_error_and_stale_over_10m(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "state").mkdir(parents=True)
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": "2026-12-06T15:40:00Z",  # 20m ago (> 600s)
                "lanes": {
                    "hermes": {
                        "ok": False,
                        "action": "error",
                        "main_state": "unknown",
                        "error": "gh api rate limit exceeded",
                        "consecutive_errors": 2,
                        "last_run_at": "2026-12-06T15:40:00Z",
                        "last_ok_at": "2026-12-06T15:00:00Z",
                    }
                },
            }),
            encoding="utf-8",
        )
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["hermes"], now=now_ts)

        sh = res["system_health"]
        self.assertTrue(sh["watch_main"]["stale"])
        self.assertAlmostEqual(sh["watch_main"]["age_s"], 1200.0, places=1)
        self.assertEqual(sh["degraded_count"], 2)
        alert_ids = {a["id"] for a in sh["alerts"]}
        self.assertEqual(alert_ids, {"watch-main:global", "watch-main:hermes"})
        lane_alert = next(a for a in sh["alerts"] if a["id"] == "watch-main:hermes")
        self.assertEqual(lane_alert["severity"], "error")
        self.assertIn("gh api rate limit exceeded", lane_alert["detail"])

        h = res["per_lane"]["hermes"]
        self.assertEqual(h["status"], "error")
        self.assertTrue(h["stalled"])
        self.assertFalse(h["watch_main"]["ok"])
        self.assertTrue(h["watch_main"]["stale"])


    def test_gateway_crash_loop_detection(self) -> None:
        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout=(
                "ActiveState=active\n"
                "SubState=running\n"
                "NRestarts=7\n"
                "ActiveEnterTimestamp=Sun 2026-12-06 15:59:30 UTC\n"
            ),
        )
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(self.bridge.subprocess, "run", return_value=fake_proc),
        ):
            res = self.bridge._collect_loop_heartbeats(self.home, [], now=now_ts)

        gw = res["system_health"]["gateway"]
        self.assertIsNotNone(gw)
        self.assertTrue(gw["crash_looping"])
        self.assertTrue(gw["degraded"])
        self.assertEqual(gw["n_restarts"], 7)
        self.assertAlmostEqual(gw["uptime_s"], 30.0, places=1)
        self.assertEqual(res["system_health"]["degraded_count"], 1)
        self.assertEqual(res["system_health"]["alerts"][0]["source"], "gateway")
        self.assertEqual(res["system_health"]["alerts"][0]["severity"], "error")
        self.assertIn("crash-looping", res["system_health"]["alerts"][0]["title"])


    def test_cron_jobs_json_and_list_loops_attaches_system_health_and_lane_health(self) -> None:
        import json

        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        (self.home / "cron").mkdir(parents=True)
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-alpha",
                        "name": "repo-manager-alpha",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 60},
                        "last_status": "error",
                        "last_run_at": "2026-12-06T14:00:00Z",
                        "last_error": "boom 2",
                        "consecutive_failures": 2,
                    }
                ]
            }),
            encoding="utf-8",
        )
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "alpha", "title": "Alpha", "paused": False, "running": 1, "ready": 1, "total": 5}]}
                if path == "/v1/lanes"
                else {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 1000, "output_tokens": 500, "cost_usd": 0.5}],
                    "role_series": {},
                }
            ),
        )
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            res = self.bridge.list_loops_and_repos(self.home)

        self.assertIn("system_health", res)
        self.assertEqual(res["system_health"]["degraded_count"], 1)
        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        alpha_pm = next(pm for pm in res["project_role_mixes"] if pm["lane"] == "alpha")
        for obj in (alpha_loop, alpha_pm):
            self.assertEqual(obj["health"]["status"], "error")
            self.assertTrue(obj["health"]["stalled"])
            self.assertEqual(obj["health"]["manager"]["consecutive_failures"], 2)
            self.assertEqual(obj["health"]["manager"]["last_error"], "boom 2")

    def test_list_loops_populates_tokens_per_sec_and_needs_you_per_lane(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        def _cp_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "paused": False, "running": 2, "ready": 1, "max_concurrent_runs": 6},
                        {"name": "default", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": None},
                        {"name": "idle_lane", "paused": True, "running": 0, "ready": 0, "max_concurrent_runs": 4},
                    ]
                }
            if path == "/v1/asks":
                return {
                    "asks": [
                        {"ask_id": "a1", "lane": "alpha"},
                        {"ask_id": "a2", "session_id": "project_inbox_alpha"},
                        {"ask_id": "a3", "context": {"lane": "default"}},
                        {"ask_id": "closed", "lane": "alpha", "status": "closed"},
                        {"ask_id": "resolved", "lane": "default", "status": "resolved"},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 4, "completed_runs": 4, "input_tokens": 360000, "output_tokens": 72000, "active_work_seconds": 600, "cost_usd": 1.2}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 1, "tokens": 0}, {"bucket": 1, "runs": 3, "tokens": 30240000}]},
                }
            if path == "/v1/lanes/default/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 2, "completed_runs": 2, "input_tokens": 100000, "output_tokens": 8000, "active_work_seconds": 300, "cost_usd": 0.4}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 0, "tokens": 0}, {"bucket": 1, "runs": 2, "tokens": 6048000}]},
                }
            if path == "/v1/lanes/idle_lane/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 5, "completed_runs": 5, "input_tokens": 900000, "output_tokens": 100000, "active_work_seconds": 1200, "cost_usd": 2.0}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 5, "tokens": 1000000}, {"bucket": 1, "runs": 0, "tokens": 0}]},
                }
            return {}

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.home)

        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        self.assertEqual(alpha_loop["tokens_per_sec"], 100.0)
        self.assertEqual(alpha_loop["tokens_per_min"], 6000.0)
        self.assertEqual(alpha_loop["needs_you"], 2)

        def_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "default")
        self.assertEqual(def_lane["tokens_per_sec"], 20.0)
        self.assertEqual(def_lane["tokens_per_min"], 1200.0)
        self.assertEqual(def_lane["needs_you"], 1)

        idle_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "idle_lane")
        self.assertEqual(idle_lane["tokens_per_sec"], 0.0)
        self.assertEqual(idle_lane["tokens_per_min"], 0.0)
        self.assertEqual(idle_lane["needs_you"], 0)

        pm_by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(pm_by_lane["alpha"]["tokens_per_sec"], 100.0)
        self.assertEqual(pm_by_lane["alpha"]["tokens_per_min"], 6000.0)
        self.assertEqual(pm_by_lane["alpha"]["running"], 2)
        self.assertEqual(pm_by_lane["alpha"]["needs_you"], 2)
        self.assertEqual(pm_by_lane["default"]["tokens_per_sec"], 20.0)
        self.assertEqual(pm_by_lane["default"]["tokens_per_min"], 1200.0)
        self.assertEqual(pm_by_lane["default"]["needs_you"], 1)

    def test_extract_portfolio_telemetry_prefers_pipeline_running_and_projects_ci_mq(self):
        view = {
            "header": {
                "pipeline": {"running": 1, "pr_ci": 2, "merge_queue": 1},
                "concurrency": {"running": 1, "max": 4},
                "counts": {"running": 1},
            },
            "telemetry": {
                "metrics": {"total": 100, "done": 70, "running": 16, "scheduled": 3, "blocked": 10},
            },
            "active": [
                {"card_id": "t_run", "group": "running", "status": "running"},
                {"card_id": "t_mgr", "group": "manager", "status": "blocked"},
                {"card_id": "t_ci", "group": "pr_ci", "status": "scheduled"},
                {"card_id": "t_mq", "group": "merge_queue", "status": "scheduled"},
                {"card_id": "t_ny", "group": "needs_you", "status": "blocked"},
            ],
        }
        out, _ = self.bridge._extract_portfolio_telemetry(view, {"running": 1, "total": 100})
        self.assertEqual(out["running"], 1)
        self.assertEqual(out["in_ci_mq"], 3)
        self.assertEqual(out["active_count"], 1)

    def test_singleflight_shared_asks_captured_role_telemetry_and_clean_repo_title(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")
        unlinked = code_root / "repoptimizer"
        _make_git_dir(unlinked)
        _write_minimal_repopt(unlinked, lane="repoptimizer", slug="softmax-universe/repoptimizer")

        call_lock = threading.Lock()
        cp_calls: list[tuple[str, Any]] = []
        entered_evt = threading.Event()
        release_evt = threading.Event()

        def _cp_get(base, tok, path, params=None, timeout=6.0):
            with call_lock:
                cp_calls.append((path, params))
            if path == "/v1/lanes":
                entered_evt.set()
                release_evt.wait(timeout=3.0)
                return {
                    "lanes": [
                        {"name": "alpha", "paused": False, "running": 2, "ready": 1, "max_concurrent_runs": 6},
                        {"name": "default", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": 4},
                    ]
                }
            if path == "/v1/asks":
                return {
                    "asks": [
                        {"ask_id": "a1", "card": {"lane": "alpha"}},
                        {"ask_id": "a2", "session_id": "hub:project_inbox_alpha"},
                        {"ask_id": "a3", "lane": "other"},
                    ]
                }
            if path == "/v1/workers":
                return {"workers": []}
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 3, "completed_runs": 3, "input_tokens": 200000, "output_tokens": 50000, "active_work_seconds": 300, "cost_usd": 0.9}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 3, "tokens": 6048000}]},
                }
            return {}

        seen_lane_asks: list[list[dict]] = []
        fake_repopt = _build_fake_repoptimizer()
        orig_build = fake_repopt.loop_view.build_unified_view

        def _realistic_build(getter, lane_name, **kw):
            base = orig_build(getter, lane_name, **kw)
            if getter is not None and base.get("lane_status") != "missing_lane":
                asks_for_lane = getter("/v1/asks", {"lane": lane_name, "limit": 500})
                seen_lane_asks.append(list(asks_for_lane.get("asks") or []))
                getter(f"/v1/lanes/{lane_name}/role-telemetry", None)
            return base

        fake_repopt.loop_view.build_unified_view = _realistic_build
        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get)

        results: list[dict] = []
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            t1 = threading.Thread(target=lambda: results.append(self.bridge.list_loops_and_repos(self.home)))
            t2 = threading.Thread(target=lambda: results.append(self.bridge.list_loops_and_repos(self.home)))
            t1.start()
            self.assertTrue(entered_evt.wait(timeout=2.0))
            t2.start()
            release_evt.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        self.assertEqual(len(results), 2)
        paths = [p for p, _ in cp_calls]
        self.assertEqual(paths.count("/v1/lanes"), 1, "concurrent cold list_loops_and_repos calls coalesce via singleflight")
        self.assertEqual(paths.count("/v1/asks"), 1, "shared /v1/asks response serves per-lane asks filter with 1 HTTP call")
        self.assertEqual(paths.count("/v1/lanes/alpha/role-telemetry"), 1, "captured 7d role-telemetry avoids duplicate second fetch")
        self.assertEqual(len(seen_lane_asks), 1)
        self.assertEqual([a["ask_id"] for a in seen_lane_asks[0]], ["a1", "a2"])

        loops_by = {lp["lane"]: lp for lp in results[0]["loops"]}
        self.assertEqual(loops_by["repoptimizer"]["title"], "repoptimizer", "strips owner/ org prefix from missing_lane repo slug")
        self.assertEqual(loops_by["alpha"]["needs_you"], 2)
        self.assertEqual(loops_by["alpha"]["tokens_per_sec"], 10.0)
        self.assertEqual(loops_by["alpha"]["tokens_per_min"], 600.0)
        unlinked_aurora = {ln["lane"]: ln for ln in results[0]["lanes_without_loop"]}
        self.assertIn("health", unlinked_aurora["default"], "lanes_without_loop carries health from aurora_lanes")

        fail_default_rt = [False]

        def _cp_get_with_default_rt(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes/default/role-telemetry":
                if fail_default_rt[0]:
                    raise TimeoutError("simulated transient role-telemetry timeout")
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 5, "completed_runs": 5, "input_tokens": 300000, "output_tokens": 80000, "active_work_seconds": 600, "cost_usd": 1.2}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 5, "tokens": 3024000}]},
                }
            return _cp_get(base, tok, path, params=params, timeout=timeout)

        flaky_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get_with_default_rt)
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=flaky_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            ok_res = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            def_ok = next(ln for ln in ok_res["lanes_without_loop"] if ln["lane"] == "default")
            self.assertEqual(def_ok["tokens_per_min"], 300.0)
            fail_default_rt[0] = True
            degraded_res = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            def_deg = next(ln for ln in degraded_res["lanes_without_loop"] if ln["lane"] == "default")
            self.assertEqual(def_deg["tokens_per_min"], 300.0, "retains last-good role_mix across transient role-telemetry timeout")
            self.assertIn("default", {p["lane"] for p in degraded_res["project_role_mixes"]})

    def test_authoritative_empty_asks_not_inflated_by_next_gate_human_hold(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        gamma = code_root / "gamma"
        _make_git_dir(gamma)
        _write_minimal_repopt(gamma, lane="gamma", slug="softmax-universe/gamma")

        asks_fail = [False]

        def _cp_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {
                            "name": "gamma",
                            "paused": False,
                            "running": 5,
                            "blocked": 3,
                            "next_gate": {"cardId": "t_1", "hasHumanHold": True},
                        }
                    ]
                }
            if path == "/v1/asks":
                if asks_fail[0]:
                    raise TimeoutError("asks unavailable")
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_repopt = _build_fake_repoptimizer()
        orig_build = fake_repopt.loop_view.build_unified_view

        def _with_hold_gate(getter, lane_name, **kw):
            base = orig_build(getter, lane_name, **kw)
            base["telemetry"] = {
                **(base.get("telemetry") or {}),
                "nextFanoutGate": {"cardId": "t_1", "hasHumanHold": True},
            }
            return base

        fake_repopt.loop_view.build_unified_view = _with_hold_gate
        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get)

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            res_live = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            gamma_live = next(lp for lp in res_live["loops"] if lp["lane"] == "gamma")
            self.assertEqual(gamma_live["needs_you"], 0, "authoritative /v1/asks=[] must not be inflated by next_gate.hasHumanHold")
            self.assertEqual(res_live["aurora_lanes"]["gamma"]["needs_you"], 0)
            self.assertEqual(next(p for p in res_live["project_role_mixes"] if p["lane"] == "gamma")["needs_you"], 0)

            asks_fail[0] = True
            self.bridge.invalidate_cache()
            res_fb = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            gamma_fb = next(lp for lp in res_fb["loops"] if lp["lane"] == "gamma")
            self.assertEqual(gamma_fb["needs_you"], 0, "does not invent asks from next_gate.hasHumanHold when /v1/asks fails")
            self.assertEqual(res_fb["aurora_lanes"]["gamma"]["needs_you"], 0)
            self.assertEqual(next(p for p in res_fb["project_role_mixes"] if p["lane"] == "gamma")["needs_you"], 0)



def test_cron_delivery_warning_does_not_mask_as_stale_execution_failure(tmp_path):
    import json, time
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "repopt_bridge.py"
    spec = importlib.util.spec_from_file_location("_delivery_warning_bridge", path)
    assert spec is not None and spec.loader is not None
    repopt_bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repopt_bridge)

    cron_dir = tmp_path / "cron"
    cron_dir.mkdir(parents=True)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (cron_dir / "jobs.json").write_text(json.dumps({"jobs": [{
        "id": "job1",
        "name": "repo-manager-craftmax",
        "enabled": True,
        "schedule": {"minutes": 120},
        "last_status": "ran, but the result was not delivered (AuthorityRefusal)",
        "last_run_at": now_iso,
        "consecutive_failures": 0,
        "last_failure": {"detail": "GatewayUnavailableError: Gateway starting: deadline"},
    }]}), encoding="utf-8")

    with mock.patch.object(repopt_bridge, "_collect_gateway_health", return_value=None):
        hb = repopt_bridge._collect_loop_heartbeats(tmp_path, lanes=["craftmax"])
    alerts = hb["system_health"]["alerts"]
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "warn"
    assert alerts[0]["title"] == "repo-manager-craftmax delivery warning"
    assert "GatewayUnavailableError" not in alerts[0]["detail"]
    assert "ran, but" in alerts[0]["detail"]


def test_hermes_llm_lane_rates_override_cp_role_mix(tmp_path: Path) -> None:
    import importlib.util
    import urllib.request

    # Components resolve cross-component names (e.g. ``_aurora_cp_env_helper``) in the facade.
    mod_path = Path(__file__).resolve().parents[1] / "repopt_bridge.py"
    spec = importlib.util.spec_from_file_location("repopt_bridge_lane_rates_test", mod_path)
    assert spec and spec.loader
    port = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(port)

    (tmp_path / "aurora-cp.env").write_text("HERMES_LLM_URL=http://127.0.0.1:8765\nHERMES_LLM_TOKEN=tok\n", encoding="utf-8")
    payload = json.dumps({
        "step_seconds": 60,
        "points": [
            {"ts": 1, "by_key": {"hermes": {"io_tokens": 1_200_000}, "craftmax": {"io_tokens": 600_000}}},
            {"ts": 2, "by_key": {"hermes": {"io_tokens": 1_800_000}, "craftmax": {"io_tokens": 1_200_000}}},
            {"ts": 3, "by_key": {"hermes": {"io_tokens": 999_999}}},
        ],
    }).encode("utf-8")

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return payload

    with mock.patch.object(urllib.request, "urlopen", return_value=_Resp()):
        rates = port._fetch_hermes_llm_lane_rates(tmp_path)
    # Only 3 points (<6), so all 3 points are averaged over 3 minutes:
    assert rates["hermes"] == round((1_200_000 + 1_800_000 + 999_999) / 3.0, 1)
    assert rates["craftmax"] == 600_000.0


if __name__ == "__main__":
    unittest.main()
