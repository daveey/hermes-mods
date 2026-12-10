"""Loop cron, gateway, and watch-main heartbeat health."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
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



def test_cron_delivery_warning_does_not_mask_as_stale_execution_failure(tmp_path):
    import json, time
    import repopt_bridge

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


if __name__ == "__main__":
    unittest.main()
