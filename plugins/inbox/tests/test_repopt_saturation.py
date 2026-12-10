"""Fleet saturation, lane telemetry, and saturation command execution."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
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
    def test_fleet_saturation_per_lane_saturation_and_starved_alerts(self) -> None:
        from datetime import datetime, timezone
        import json

        code_root = Path(self.tmp.name) / "code"
        # alpha: starved by manifest concurrency.min_active_runs=3 (running=1, ready=1 -> 2 < 3)
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")
        (alpha / ".repopt" / "repo-loop.yaml").write_text(
            "version: 2\nlane: alpha\nrepo: softmax-universe/alpha-repo\nconcurrency:\n  min_active_runs: 3\n  research_cap: 4\n",
            encoding="utf-8",
        )
        # beta: healthy + burst_active via max_concurrent_runs_set_by == "repopt:saturate"
        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")
        # gamma: red main + starved via watch-main saturation.min_active_runs=4 + burst_active via status file
        gamma = code_root / "gamma-repo"
        _make_git_dir(gamma)
        _write_minimal_repopt(gamma, lane="gamma", slug="softmax-universe/gamma-repo")
        # delta: paused lane (must be excluded from fleet totals and not marked starved)
        delta = code_root / "delta-repo"
        _make_git_dir(delta)
        _write_minimal_repopt(delta, lane="delta", slug="softmax-universe/delta-repo")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "gamma": {
                        "ok": True,
                        "main_state": "red",
                        "action": "throttle",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 4,
                            "research_cap": 1,
                            "tier": "fix_main",
                            "burst_active": True,
                        },
                    },
                    "beta": {
                        "ok": True,
                        "main_state": "green",
                        "last_run_at": now_iso,
                    },
                },
            }),
            encoding="utf-8",
        )

        lanes_payload = [
            {"name": "alpha", "title": "Alpha", "paused": False, "running": 1, "ready": 1, "max_concurrent_runs": 4, "total": 10},
            {
                "name": "beta",
                "title": "Beta",
                "paused": False,
                "running": 5,
                "ready": 2,
                "max_concurrent_runs": 8,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "total": 10,
            },
            {"name": "gamma", "title": "Gamma", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": 2, "total": 10},
            {"name": "delta", "title": "Delta", "paused": True, "running": 0, "ready": 0, "max_concurrent_runs": 6, "total": 10},
            # Aurora-only active lane rolls into fleet_saturation totals but not starved_lanes
            {"name": "ops", "title": "Ops", "paused": False, "running": 2, "ready": 3, "max_concurrent_runs": 6, "total": 10},
        ]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {"lanes": lanes_payload}
            return {
                "window_days": 7,
                "by_role": [
                    {
                        "role": "builder",
                        "runs": 2,
                        "completed_runs": 2,
                        "active_work_seconds": 300.0,
                        "input_tokens": 500,
                        "output_tokens": 250,
                        "cost_usd": 0.25,
                    }
                ],
                "role_series": {},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            res = self.bridge.list_loops_and_repos(self.home)

        fs = res["fleet_saturation"]
        # Non-paused Aurora lanes: alpha(1r,1rd,4c) + beta(5r,2rd,8c) + gamma(1r,0rd,2c) + ops(2r,3rd,6c)
        self.assertEqual(fs["active_runs"], 9)
        self.assertEqual(fs["ready_cards"], 6)
        self.assertEqual(fs["total_cap"], 20)
        self.assertEqual(fs["utilization_pct"], 45.0)
        self.assertEqual(fs["starved_lanes"], ["alpha", "gamma"])
        self.assertEqual(fs["throttled_lanes"], ["gamma"])

        loops_by = {lp["lane"]: lp for lp in res["loops"]}
        pms_by = {pm["lane"]: pm for pm in res["project_role_mixes"]}

        # alpha: manifest min_active_runs=3, research_cap=4, starved=True, tier=ideate, burst_active=False
        for obj in (loops_by["alpha"], pms_by["alpha"]):
            sat = obj["saturation"]
            self.assertEqual(sat["running"], 1)
            self.assertEqual(sat["ready"], 1)
            self.assertEqual(sat["cap"], 4)
            self.assertEqual(sat["min_active_runs"], 3)
            self.assertEqual(sat["research_cap"], 4)
            self.assertTrue(sat["starved"])
            self.assertEqual(sat["tier"], "ideate")
            self.assertFalse(sat["burst_active"])

        # beta: default min_active_runs=2, not starved, burst_active via repopt:saturate, tier=build
        for obj in (loops_by["beta"], pms_by["beta"]):
            sat = obj["saturation"]
            self.assertEqual(sat["min_active_runs"], 2)
            self.assertEqual(sat["research_cap"], 2)
            self.assertFalse(sat["starved"])
            self.assertEqual(sat["tier"], "build")
            self.assertTrue(sat["burst_active"])

        # gamma: watch-main override min_active_runs=4, research_cap=1, starved=True, tier=fix_main, burst_active=True
        for obj in (loops_by["gamma"], pms_by["gamma"]):
            sat = obj["saturation"]
            self.assertEqual(sat["min_active_runs"], 4)
            self.assertEqual(sat["research_cap"], 1)
            self.assertTrue(sat["starved"])
            self.assertEqual(sat["tier"], "fix_main")
            self.assertTrue(sat["burst_active"])

        # delta: paused -> not starved
        self.assertFalse(loops_by["delta"]["saturation"]["starved"])

        # Low-activity/idle lanes are not flagged as system_health degraded warnings
        sat_alerts = [a for a in res["system_health"]["alerts"] if a.get("source") == "saturation"]
        self.assertEqual(sat_alerts, [])
        self.assertEqual(res["system_health"]["degraded_count"], len(res["system_health"]["alerts"]))


    def test_fleet_saturation_zero_cap_returns_none_utilization(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "uncapped", "paused": False, "running": 3, "ready": 1, "max_concurrent_runs": None}]}
                if path == "/v1/lanes"
                else {"window_days": 7, "by_role": [], "role_series": {}}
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

        fs = res["fleet_saturation"]
        self.assertEqual(fs["active_runs"], 3)
        self.assertEqual(fs["ready_cards"], 1)
        self.assertEqual(fs["total_cap"], 0)
        self.assertIsNone(fs["utilization_pct"])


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
        # 2 buckets over 168h -> 84h (302,400s) per bucket: 30,240,000 / 302,400 = 100.0 tok/s (6000.0 tok/m)
        self.assertEqual(alpha_loop["tokens_per_sec"], 100.0)
        self.assertEqual(alpha_loop["tokens_per_min"], 6000.0)
        self.assertEqual(alpha_loop["needs_you"], 2)

        def_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "default")
        self.assertEqual(def_lane["tokens_per_sec"], 20.0)
        self.assertEqual(def_lane["tokens_per_min"], 1200.0)
        self.assertEqual(def_lane["needs_you"], 1)

        idle_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "idle_lane")
        # Latest bucket has 0 tokens -> must report 0.0 tok/s & 0.0 tok/m (not 7d average) so paused/idle displays properly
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


    def test_fleet_saturation_aligns_with_loop_pipeline_running_and_force_refresh_bypasses_cache(self):
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        calls = {"lanes": 0, "view": 0}
        pipeline_running = [2]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                calls["lanes"] += 1
                # Raw /v1/lanes running (5) includes vetter runs not in status=running cards
                return {"lanes": [{"name": "alpha", "title": "Alpha", "paused": False, "running": 5, "ready": 1, "max_concurrent_runs": 10, "total": 20}]}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        def _fake_view(home, lane, campaign_id=None, *, _discovered=None, _raw_lane=None, _shared_responses=None):
            calls["view"] += 1
            return {
                "version": 2,
                "lane": lane,
                "lane_status": "active",
                "header": {"pipeline": {"running": pipeline_running[0]}},
                "telemetry": {"metrics": {"total": 20, "done": 10, "running": 9}},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "get_loop_view", side_effect=_fake_view),
        ):
            r1 = self.bridge.list_loops_and_repos(self.home)
            self.assertEqual(r1["loops"][0]["running"], 2)
            # fleet_saturation.active_runs matches enriched loop pipeline.running (2), not raw /v1/lanes (5)
            self.assertEqual(r1["fleet_saturation"]["active_runs"], 2)
            self.assertEqual(calls["lanes"], 1)

            # Cached call does not re-fetch
            r2 = self.bridge.list_loops_and_repos(self.home)
            self.assertEqual(calls["lanes"], 1)
            self.assertEqual(r2["fleet_saturation"]["active_runs"], 2)

            # force_refresh=True bypasses cache and picks up fresh counts
            pipeline_running[0] = 4
            r3 = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            self.assertEqual(calls["lanes"], 2)
            self.assertEqual(r3["loops"][0]["running"], 4)
            self.assertEqual(r3["fleet_saturation"]["active_runs"], 4)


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
        self.assertIn("saturation", unlinked_aurora["default"], "lanes_without_loop carries saturation from aurora_lanes")

        # Transient role-telemetry timeout preserves last-good role_mix & tokens_per_min when CP is available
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


    def test_rich_saturation_telemetry_backlog_restore_cap_and_aurora_only_parity(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)

        # alpha: red main with backlog in watch-main status + red_main_research_active
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        # beta: elastic burst with [restore_cap=4] + local docs/ backlog fallback
        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")
        (beta / "docs" / "ideas").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "ideas" / "README.md").write_text("# Ideas\n", encoding="utf-8")
        (beta / "docs" / "ideas" / "idea-1.md").write_text("# Idea 1\n", encoding="utf-8")
        (beta / "docs" / "ideas" / "idea-2.md").write_text("# Idea 2\n", encoding="utf-8")
        (beta / "docs" / "specs" / "proposed").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "specs" / "proposed" / "prop-1.md").write_text("# Prop 1\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "specs" / "active" / "act-1.md").write_text("# Act 1\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active" / "act-2.md").write_text("# Act 2\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active" / "act-3.md").write_text("# Act 3\n", encoding="utf-8")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "alpha": {
                        "ok": True,
                        "main_state": "red",
                        "action": "throttled",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 2,
                            "research_cap": 2,
                            "starved": True,
                            "tier": "fix_main",
                            "burst_active": False,
                            "ideas_count": 12,
                            "proposed_count": 3,
                            "active_specs_count": 4,
                        },
                    },
                    "beta": {
                        "ok": True,
                        "main_state": "green",
                        "action": "noop_green",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 2,
                            "research_cap": 3,
                            "starved": False,
                            "tier": "burst_build",
                            "burst_active": True,
                        },
                    },
                },
            }),
            encoding="utf-8",
        )

        lanes_payload = [
            {
                "name": "alpha",
                "title": "Alpha",
                "paused": False,
                "running": 1,
                "ready": 0,
                "max_concurrent_runs": 1,
                "max_concurrent_runs_set_by": "repopt:watch-main",
                "max_concurrent_runs_reason": "red_main_cap=1 [restore_cap=6]",
                "total": 10,
            },
            {
                "name": "beta",
                "title": "Beta",
                "paused": False,
                "running": 6,
                "ready": 3,
                "max_concurrent_runs": 8,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "max_concurrent_runs_reason": "saturation_burst: util=0.35 ready=5 [restore_cap=4]",
                "total": 20,
            },
            {
                "name": "ops-aurora",
                "title": "Ops Aurora",
                "paused": False,
                "running": 3,
                "ready": 2,
                "max_concurrent_runs": 6,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "max_concurrent_runs_reason": "saturation_burst: util=0.40 ready=4 [restore_cap=2]",
                "total": 15,
            },
        ]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {"lanes": lanes_payload}
            return {
                "window_days": 7,
                "by_role": [
                    {
                        "role": "builder",
                        "runs": 4,
                        "completed_runs": 4,
                        "active_work_seconds": 600.0,
                        "input_tokens": 1000,
                        "output_tokens": 500,
                        "cost_usd": 0.5,
                    }
                ],
                "role_series": {},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.home)
            self.bridge.invalidate_cache()
            beta_view = self.bridge.get_loop_view(self.home, "beta")

        loops_by = {lp["lane"]: lp for lp in res["loops"]}
        a_sat = loops_by["alpha"]["saturation"]
        self.assertEqual(a_sat["tier"], "fix_main")
        self.assertEqual(a_sat["main_state"], "red")
        self.assertTrue(a_sat["red_main_research_active"])
        self.assertEqual(a_sat["restore_cap"], 6)
        self.assertEqual(a_sat["ideas_count"], 12)
        self.assertEqual(a_sat["proposed_count"], 3)
        self.assertEqual(a_sat["active_specs_count"], 4)
        self.assertEqual(a_sat["utilization_pct"], 100.0)
        self.assertFalse(a_sat["floor_met"])

        b_sat = loops_by["beta"]["saturation"]
        self.assertEqual(b_sat["tier"], "burst_build")
        self.assertTrue(b_sat["burst_active"])
        self.assertEqual(b_sat["restore_cap"], 4)
        self.assertEqual(b_sat["utilization_pct"], 75.0)
        self.assertTrue(b_sat["floor_met"])
        # Local docs/ fallback when watch-main status omitted backlog counts
        self.assertEqual(b_sat["ideas_count"], 2)
        self.assertEqual(b_sat["proposed_count"], 1)
        self.assertEqual(b_sat["active_specs_count"], 3)

        # Aurora-only lane parity across lanes_without_loop, aurora_lanes, and project_role_mixes
        lwl_by = {ln["lane"]: ln for ln in res["lanes_without_loop"]}
        pms_by = {pm["lane"]: pm for pm in res["project_role_mixes"]}
        for holder in (lwl_by["ops-aurora"], res["aurora_lanes"]["ops-aurora"], pms_by["ops-aurora"]):
            self.assertEqual(holder["running"], 3)
            self.assertEqual(holder["ready"], 2)
            self.assertIn("health", holder)
            o_sat = holder["saturation"]
            self.assertEqual(o_sat["running"], 3)
            self.assertEqual(o_sat["ready"], 2)
            self.assertEqual(o_sat["cap"], 6)
            self.assertEqual(o_sat["utilization_pct"], 50.0)
            self.assertEqual(o_sat["min_active_runs"], 2)
            self.assertTrue(o_sat["floor_met"])
            self.assertTrue(o_sat["burst_active"])
            self.assertEqual(o_sat["restore_cap"], 2)
            self.assertIsNone(o_sat["ideas_count"])

        # get_loop_view enriches view.saturation and view.header.concurrency attribution
        self.assertTrue(beta_view["saturation"]["has_loop"])
        self.assertEqual(beta_view["saturation"]["tier"], "burst_build")
        self.assertEqual(beta_view["saturation"]["restore_cap"], 4)
        self.assertTrue(beta_view["saturation"]["burst_active"])
        self.assertEqual(beta_view["header"]["concurrency"]["restore_cap"], 4)
        self.assertTrue(beta_view["header"]["concurrency"]["burst_active"])
        self.assertIn("[restore_cap=4]", beta_view["header"]["concurrency"]["reason"])

        # Stale wm_sat.burst_active=True in status file must not override live human pin, watch-main red throttle, or saturate-restore
        for live_actor, live_reason, live_cap in (
            ("david", "manual override", 5),
            ("repopt:watch-main", "red_main_cap=1 [restore_cap=6]", 1),
            ("repopt:saturate-restore", "step down [restore_cap=4]", 4),
        ):
            stale_sat = self.bridge._compute_lane_saturation(
                running=1,
                ready=0,
                cap=live_cap,
                paused=False,
                missing_lane=False,
                set_by=live_actor,
                set_reason=live_reason,
                wm_entry={"main_state": "green", "saturation": {"burst_active": True}},
                manifest_conc=None,
                repo_dir=None,
                has_loop=False,
            )
            self.assertFalse(stale_sat["has_loop"])
            self.assertFalse(stale_sat["burst_active"], f"stale burst_active leaked for actor={live_actor}")


    def test_run_loops_saturate_executes_validates_paths_and_invalidates_cache(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)

        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")

        unconfigured = code_root / "plain-repo"
        _make_git_dir(unconfigured)

        outside = Path(self.tmp.name) / "outside-repo"
        _make_git_dir(outside)
        _write_minimal_repopt(outside, lane="outside", slug="softmax-universe/outside")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status_file = self.home / "state" / "repopt-watch-main-status.json"
        status_file.write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "alpha": {
                        "ok": True,
                        "main_state": "green",
                        "last_run_at": now_iso,
                        "saturation": {"starved": True, "tier": "idle", "ideas_count": 1, "proposed_count": 0, "active_specs_count": 0},
                    }
                },
            }),
            encoding="utf-8",
        )

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:8780", "secret-cp-token"),
            URL_KEYS=("HERMES_AURORA_CP_URL",),
            TOKEN_KEYS=("HERMES_AURORA_CP_TOKEN",),
        )
        fake_repopt = _build_fake_repoptimizer()

        recorded_calls: list[tuple[list[str], dict[str, str], float]] = []

        def _fake_runner(cmd: list[str], env: dict[str, str], timeout_s: float):
            recorded_calls.append((list(cmd), dict(env), timeout_s))
            out_json = {
                "ok": True,
                "execute": True,
                "fleet": {"running": 3, "ready": 4, "total_cap": 12, "utilization": 0.25, "starved_lanes": []},
                "repos": {
                    "alpha": {
                        "lane": "alpha",
                        "tier": "ideate_research",
                        "starved": False,
                        "burst_active": False,
                        "min_active_runs": 2,
                        "research_cap": 2,
                        "ideas_count": 2,
                        "proposed_count": 0,
                        "active_specs_count": 1,
                        "actions": [
                            {
                                "kind": "spawn_card",
                                "tier": "ideate_research",
                                "lane": "alpha",
                                "title": "scout: performance research & ideation on alpha [repopt:saturate:ideate_research]",
                                "executed": True,
                            }
                        ],
                    }
                },
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(out_json), stderr="")

        with (
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "_find_repopt_bin", return_value="/usr/local/bin/repopt"),
        ):
            # Seed caches to verify invalidation
            with self.bridge._CACHE_LOCK:
                self.bridge._LIST_CACHE["seed"] = (time.monotonic(), {"seeded": True})
                self.bridge._VIEW_CACHE[(str(self.home), "alpha", None)] = (time.monotonic(), {"seeded": True})

            # 1. All watched repos
            res_all = self.bridge.run_loops_saturate(self.home, {}, runner=_fake_runner)
            self.assertTrue(res_all["ok"])
            self.assertIsNone(res_all["lane"])
            self.assertEqual(res_all["lanes"], ["alpha", "beta"])
            self.assertEqual(res_all["repo_paths"], [str(alpha.resolve()), str(beta.resolve())])
            self.assertEqual(res_all["spawned_count"], 1)
            self.assertEqual(res_all["spawned_cards"][0]["tier"], "ideate_research")

            cmd0, env0, timeout0 = recorded_calls[0]
            self.assertEqual(
                cmd0,
                ["/usr/local/bin/repopt", "saturate", str(alpha.resolve()), str(beta.resolve()), "--execute", "--json"],
            )
            self.assertEqual(env0["HERMES_AURORA_CP_URL"], "http://127.0.0.1:8780")
            self.assertEqual(env0["HERMES_AURORA_CP_TOKEN"], "secret-cp-token")
            self.assertEqual(timeout0, 45.0)

            with self.bridge._CACHE_LOCK:
                self.assertEqual(len(self.bridge._LIST_CACHE), 0)
                self.assertEqual(len(self.bridge._VIEW_CACHE), 0)

            # Watch-main status file merged fresh saturation snapshot
            merged_status = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertEqual(merged_status["repos"]["alpha"]["saturation"]["tier"], "ideate_research")
            self.assertEqual(merged_status["repos"]["alpha"]["saturation"]["ideas_count"], 2)
            self.assertFalse(merged_status["repos"]["alpha"]["saturation"]["starved"])

            # 2. Single lane refill
            res_alpha = self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_fake_runner)
            self.assertEqual(res_alpha["lane"], "alpha")
            self.assertEqual(res_alpha["lanes"], ["alpha"])
            self.assertEqual(
                recorded_calls[1][0],
                ["/usr/local/bin/repopt", "saturate", str(alpha.resolve()), "--execute", "--json"],
            )

            # 3. Strict validation rejections
            with self.assertRaises(KeyError):
                self.bridge.run_loops_saturate(self.home, {"lane": "nonexistent-lane"}, runner=_fake_runner)
            for bad_payload in (
                "not-a-dict",
                {"lane": "../etc/passwd"},
                {"lane": "--execute"},
                {"lane": True},
                {"repo_path": "../outside-repo"},
                {"repo_path": str(outside)},
                {"repo_path": "--flag-injection"},
                {"repo_path": str(unconfigured)},
                {"repo_paths": []},
            ):
                with self.assertRaises(ValueError):
                    self.bridge.run_loops_saturate(self.home, bad_payload, runner=_fake_runner)  # type: ignore[arg-type]

            # 4. Bounded timeout surfaces clean RuntimeError (503 in plugin_api)
            def _timeout_runner(cmd, env, timeout_s):
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_s)

            with self.assertRaisesRegex(RuntimeError, "timed out"):
                self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_timeout_runner)

            # 4b. Traceback stderr tail extraction + missing status-file lane insertion + immediate unstarve
            long_tb = (
                "Traceback (most recent call last):\n"
                + ("  File \"/very/long/path/frame.py\", line 123, in helper\n    do_something()\n" * 12)
                + "urllib.error.HTTPError: HTTP Error 404: Not Found\n"
            )
            def _tb_runner(cmd, env, timeout_s):
                return SimpleNamespace(returncode=1, stdout="", stderr=long_tb)

            with self.assertRaisesRegex(RuntimeError, "HTTP Error 404: Not Found"):
                self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_tb_runner)

            def _beta_decompose_runner(cmd, env, timeout_s):
                out_json = {
                    "ok": True,
                    "execute": True,
                    "fleet": {"running": 0, "ready": 0, "total_cap": 8, "utilization": 0.0, "starved_lanes": ["beta"]},
                    "repos": {
                        "beta": {
                            "lane": "beta",
                            "repo": "softmax-universe/beta-repo",
                            "main_state": "green",
                            "running": 0,
                            "ready": 0,
                            "min_active_runs": 2,
                            "tier": "burst_build",
                            "starved": True,
                            "burst_active": True,
                            "actions": [
                                {"kind": "cap_burst", "lane": "beta", "from_cap": 4, "to_cap": 6, "executed": True},
                                {"kind": "in_process_decompose", "tier": "decompose", "lane": "beta", "posted_count": 3, "executed": True},
                            ],
                        }
                    },
                }
                return SimpleNamespace(returncode=0, stdout=json.dumps(out_json), stderr="")

            res_beta = self.bridge.run_loops_saturate(self.home, {"lane": "beta"}, runner=_beta_decompose_runner)
            self.assertEqual(res_beta["decomposed_count"], 3)
            self.assertEqual(len(res_beta["burst_actions"]), 1)
            merged_beta = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertIn("beta", merged_beta["repos"])
            self.assertFalse(merged_beta["repos"]["beta"]["saturation"]["starved"])
            self.assertEqual(merged_beta["fleet"]["starved_lanes"], [])

        # 5. Single-worker uvicorn stampede & poll-TTL regression guard
        self.assertGreaterEqual(self.bridge._TTL_S, 30.0)
        self.assertLessEqual(self.bridge._PORTFOLIO_ENRICH_MAX_WORKERS, 4)
        self.assertGreaterEqual(self.bridge._CP_VIEW_GET_TIMEOUT_S, 15.0)


if __name__ == "__main__":
    unittest.main()
