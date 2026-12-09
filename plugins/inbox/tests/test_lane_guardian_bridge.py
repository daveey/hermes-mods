"""Unit tests for Lane Guardian bridge helpers in `repopt_bridge.py` and FastAPI routes in `plugin_api.py`."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
BRIDGE_PATH = HERE / "repopt_bridge.py"
API_PATH = HERE / "dashboard" / "plugin_api.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _fake_repoptimizer():
    class LaneNotFound(LookupError):
        pass

    def _discover(home=None, *, search_dirs=None, **_kw):
        return [
            {
                "lane": "alpha",
                "repo": "org/alpha",
                "repo_path": str(Path(search_dirs[0]) / "alpha") if search_dirs else "/tmp/alpha",
                "manifest_ok": True,
                "merge_mode": "pr",
                "source": "scan",
            }
        ]

    def _build_unified_view(getter, lane_name, *, loop=None, repo_dir=None, **_kw):
        if getter is not None:
            getter("/v1/lanes", None)
        return {
            "version": 2,
            "lane_status": "active",
            "header": {"title": lane_name},
            "telemetry": {"metrics": {"done": 2, "total": 5}, "rolesAndRoi": {}},
        }

    return SimpleNamespace(
        loop_view=SimpleNamespace(
            LaneNotFound=LaneNotFound,
            build_unified_view=_build_unified_view,
        ),
        telemetry=SimpleNamespace(collect_snapshot=lambda *_a, **_kw: {}),
        loop_registry=SimpleNamespace(discover=_discover),
    )


class LaneGuardianBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lane-guardian-bridge-"))
        self.hermes_home = self.tmp / ".hermes"
        self.hermes_home.mkdir(parents=True, exist_ok=True)
        self.code_root = self.tmp / "code"
        (self.code_root / "alpha").mkdir(parents=True, exist_ok=True)
        self.bridge = _load_module("_test_lane_guardian_repopt_bridge", BRIDGE_PATH)
        self.bridge.invalidate_cache()

    def tearDown(self) -> None:
        self.bridge.invalidate_cache()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_list_loops_and_view_passthrough_and_defaults(self) -> None:
        fake_repopt = _fake_repoptimizer()
        alpha_state = {
            "status": "accelerating",
            "active_accelerate_card_id": "card-99",
            "anomalies": [{"id": "an-1", "summary": "Stalled gate", "fanout": 5}],
            "pending_suggestions": [{"id": "s-1", "summary": "Raise cap"}],
        }
        cp_lanes = {
            "lanes": [
                {
                    "name": "alpha",
                    "running": 2,
                    "ready": 1,
                    "max_concurrent_runs": 4,
                    "guardian_mode": "auto",
                    "guardian_mode_set_by": "david:inbox-ui",
                    "guardian_mode_set_at": "2026-12-08T01:00:00Z",
                    "guardian_state": alpha_state,
                    "guardian_updated_at": "2026-12-08T01:05:00Z",
                },
                {
                    "name": "hermes",
                    "running": 1,
                    "ready": 0,
                    "max_concurrent_runs": 6,
                    # No guardian fields from CP -> safe defaults
                },
            ]
        }

        def fake_get(_base_url, _token, path, params=None, timeout=8.0):
            if path == "/v1/lanes":
                return cp_lanes
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            if path.endswith("/role-telemetry"):
                return {"by_role": [], "role_series": {}}
            return {}

        fake_cp = SimpleNamespace(get=fake_get, config=lambda _h: ("http://127.0.0.1:8780", "tok"))
        with (
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_collect_loop_heartbeats", return_value={"system_health": {"alerts": [], "degraded_count": 0}, "per_lane": {}}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home, force_refresh=True)
            loops_by_lane = {x["lane"]: x for x in res["loops"]}
            extra_by_lane = {x["lane"]: x for x in res["lanes_without_loop"]}

            self.assertEqual(loops_by_lane["alpha"]["guardian_mode"], "auto")
            self.assertEqual(loops_by_lane["alpha"]["guardian_mode_set_by"], "david:inbox-ui")
            self.assertEqual(loops_by_lane["alpha"]["guardian_mode_set_at"], "2026-12-08T01:00:00Z")
            self.assertEqual(loops_by_lane["alpha"]["guardian_state"], alpha_state)
            self.assertEqual(loops_by_lane["alpha"]["guardian_updated_at"], "2026-12-08T01:05:00Z")

            self.assertEqual(extra_by_lane["hermes"]["guardian_mode"], "advise")
            self.assertIsNone(extra_by_lane["hermes"]["guardian_mode_set_by"])
            self.assertEqual(extra_by_lane["hermes"]["guardian_state"], {})
            self.assertIsNone(extra_by_lane["hermes"]["guardian_updated_at"])

            view = self.bridge.get_loop_view(self.hermes_home, "alpha")
            self.assertEqual(view["guardian"]["guardian_mode"], "auto")
            self.assertEqual(view["guardian"]["guardian_state"], alpha_state)
            self.assertEqual(view["lane_summary"]["guardian_mode"], "auto")
            self.assertEqual(view["lane_summary"]["guardian_state"], alpha_state)

    def test_guardian_bridge_helpers_validation_and_forwarding(self) -> None:
        calls: list[tuple[str, str, dict]] = []

        def fake_req(base_url, token, method, path, *, params=None, body=None, timeout=8.0):
            calls.append((method, path, body))
            return {"lane": "alpha", "guardian_mode": body.get("guardian_mode", "auto")}

        with (
            mock.patch.object(self.bridge, "_cp_config", return_value=("http://127.0.0.1:8780", "tok")),
            mock.patch.object(self.bridge, "_cp_request", side_effect=fake_req),
        ):
            r_upd = self.bridge.update_lane_guardian(self.hermes_home, "alpha", {"guardian_mode": "AUTO"})
            self.assertTrue(r_upd["ok"])
            self.assertEqual(calls[-1], ("PUT", "/v1/lanes/alpha/guardian", {"actor": "david:inbox-ui", "guardian_mode": "auto"}))

            r_trig = self.bridge.trigger_lane_guardian(self.hermes_home, "alpha", {"kind": "accelerate"})
            self.assertTrue(r_trig["ok"])
            self.assertEqual(calls[-1], ("POST", "/v1/lanes/alpha/guardian/trigger", {"kind": "accelerate", "actor": "david:inbox-ui"}))

            r_app = self.bridge.apply_lane_guardian_suggestion(self.hermes_home, "alpha", "sug-1")
            self.assertTrue(r_app["ok"])
            self.assertEqual(calls[-1], ("POST", "/v1/lanes/alpha/guardian/suggestions/sug-1/apply", {"actor": "david:inbox-ui"}))

            r_dis = self.bridge.dismiss_lane_guardian_suggestion(self.hermes_home, "alpha", "sug-2", {"reason": "noisy"})
            self.assertTrue(r_dis["ok"])
            self.assertEqual(
                calls[-1],
                ("POST", "/v1/lanes/alpha/guardian/suggestions/sug-2/dismiss", {"reason": "noisy", "actor": "david:inbox-ui"}),
            )

            with self.assertRaises(ValueError):
                self.bridge.update_lane_guardian(self.hermes_home, "alpha", {"guardian_mode": "turbo"})
            with self.assertRaises(ValueError):
                self.bridge.trigger_lane_guardian(self.hermes_home, "alpha", {"kind": "bogus"})
            with self.assertRaises(ValueError):
                self.bridge.apply_lane_guardian_suggestion(self.hermes_home, "alpha", "")
            with self.assertRaises(ValueError):
                self.bridge.dismiss_lane_guardian_suggestion(self.hermes_home, "", "sug-1")

    def test_fastapi_routes_wire_to_bridge_and_map_errors(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        api_mod = _load_module("_test_lane_guardian_plugin_api", API_PATH)
        app = FastAPI()
        app.include_router(api_mod.router)
        client = TestClient(app)

        fake_inbox = SimpleNamespace(home=self.hermes_home)
        calls: list[tuple[str, str, dict]] = []

        def fake_req(base_url, token, method, path, *, params=None, body=None, timeout=8.0):
            calls.append((method, path, body))
            return {"lane": "babybear", "echo": body}

        with (
            mock.patch.object(api_mod, "_inbox", return_value=fake_inbox),
            mock.patch.object(api_mod, "_repopt", return_value=self.bridge),
            mock.patch.object(self.bridge, "_cp_config", return_value=("http://127.0.0.1:8780", "tok")),
            mock.patch.object(self.bridge, "_cp_request", side_effect=fake_req),
        ):
            r1 = client.put("/loops/lanes/babybear/guardian", json={"guardian_mode": "auto"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(calls[-1][0], "PUT")
            self.assertEqual(calls[-1][1], "/v1/lanes/babybear/guardian")

            r2 = client.post("/loops/lanes/babybear/guardian/trigger", json={"kind": "retro"})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(calls[-1][1], "/v1/lanes/babybear/guardian/trigger")

            r3 = client.post("/loops/lanes/babybear/guardian/suggestions/s-42/apply")
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(calls[-1][1], "/v1/lanes/babybear/guardian/suggestions/s-42/apply")

            r4 = client.post("/loops/lanes/babybear/guardian/suggestions/s-42/dismiss", json={"reason": "later"})
            self.assertEqual(r4.status_code, 200)
            self.assertEqual(calls[-1][1], "/v1/lanes/babybear/guardian/suggestions/s-42/dismiss")

            r_bad_mode = client.put("/loops/lanes/babybear/guardian", json={"guardian_mode": "invalid"})
            self.assertEqual(r_bad_mode.status_code, 400)

            r_bad_kind = client.post("/loops/lanes/babybear/guardian/trigger", json={"kind": "invalid"})
            self.assertEqual(r_bad_kind.status_code, 400)

    def test_guardian_and_role_trigger_auto_bootstrap_unregistered_lane_on_404(self) -> None:
        import io
        import urllib.error

        registered: set[str] = set()
        calls: list[tuple[str, str]] = []

        def fake_req(base_url, token, method, path, *, params=None, body=None, timeout=8.0):
            calls.append((method, path))
            if method == "POST" and path == "/v1/lanes":
                registered.add(body["name"])
                return {"lane": {"name": body["name"]}}
            if path.startswith("/v1/lanes/"):
                lane_seg = path.split("/")[3]
                if lane_seg not in registered:
                    raise urllib.error.HTTPError(path, 404, "Not Found", {}, io.BytesIO(b'{"detail":"unknown lane"}'))
            if path.endswith("/guardian/trigger"):
                return {"lane": "newloop", "card_id": "c-1"}
            if path.startswith("/v1/cards/"):
                return {"card": {"id": "c-1", "worker_session_id": "s-1"}}
            return {"lane": {"name": "newloop", "guardian_mode": "auto"}}

        with (
            mock.patch.object(self.bridge, "_cp_config", return_value=("http://127.0.0.1:8780", "tok")),
            mock.patch.object(self.bridge, "_cp_request", side_effect=fake_req),
        ):
            res_upd = self.bridge.update_lane_guardian(self.hermes_home, "newloop", {"guardian_mode": "auto"})
            self.assertTrue(res_upd["ok"])
            self.assertIn("newloop", registered)
            self.assertEqual(
                calls[:3],
                [
                    ("PUT", "/v1/lanes/newloop/guardian"),
                    ("POST", "/v1/lanes"),
                    ("PUT", "/v1/lanes/newloop/guardian"),
                ],
            )

            registered.clear()
            calls.clear()
            res_role = self.bridge.trigger_role(self.hermes_home, "newloop", {"role": "accelerate"})
            self.assertEqual(res_role, {"ok": True, "card_id": "c-1", "session_id": "s-1"})
            self.assertEqual(
                calls[:3],
                [
                    ("POST", "/v1/lanes/newloop/guardian/trigger"),
                    ("POST", "/v1/lanes"),
                    ("POST", "/v1/lanes/newloop/guardian/trigger"),
                ],
            )

    def test_idle_ephemeral_probe_lanes_and_linked_worktrees_are_filtered(self) -> None:
        fake_repopt = _fake_repoptimizer()
        # Linked git worktree (.git is a file) and duplicate clone of configured org/alpha
        linked_wt = self.code_root / "alpha-worker-wt"
        linked_wt.mkdir(parents=True, exist_ok=True)
        (linked_wt / ".git").write_text("gitdir: /tmp/alpha/.git/worktrees/wt1\n", encoding="utf-8")

        dup_clone = self.code_root / "alpha-import-r61"
        (dup_clone / ".git").mkdir(parents=True, exist_ok=True)
        (dup_clone / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:org/alpha.git\n', encoding="utf-8")

        real_unconf = self.code_root / "fresh-repo"
        (real_unconf / ".git").mkdir(parents=True, exist_ok=True)
        (real_unconf / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:org/fresh-repo.git\n', encoding="utf-8")

        telemetry_queries: list[str] = []
        cp_lanes = {
            "lanes": [
                {"name": "alpha", "running": 1, "ready": 0, "max_concurrent_runs": 4},
                {"name": "default", "running": 0, "ready": 0, "max_concurrent_runs": None},
                {"name": "noop-release-canary-be566de0cc", "running": 0, "ready": 0, "paused": True, "max_concurrent_runs": 1},
                {"name": "ae378-probe-178451b8", "running": 0, "ready": 0},
                {"name": "rv-ae37-0f155081", "running": 0, "ready": 0},
                {"name": "f340-probe", "running": 0, "ready": 0},
                {"name": "active-probe", "running": 1, "ready": 0},
            ]
        }

        def fake_get(_base_url, _token, path, params=None, timeout=8.0):
            if path == "/v1/lanes":
                return cp_lanes
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            if path.endswith("/role-telemetry"):
                telemetry_queries.append(path)
                return {
                    "window_days": 30,
                    "by_role": [{"role": "builder", "runs": 1, "completed_runs": 1, "active_work_seconds": 60, "input_tokens": 100, "output_tokens": 50, "cost_usd": 0.01}],
                    "role_series": {},
                }
            return {}

        fake_cp = SimpleNamespace(get=fake_get, config=lambda _h: ("http://127.0.0.1:8780", "tok"))
        with (
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_collect_loop_heartbeats", return_value={"system_health": {"alerts": [], "degraded_count": 0}, "per_lane": {}}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home, window="30d", force_refresh=True)

        lwl_names = {x["lane"] for x in res["lanes_without_loop"]}
        pm_names = {x["lane"] for x in res["project_role_mixes"]}
        self.assertEqual(lwl_names, {"default", "active-probe"})
        self.assertIn("default", pm_names)
        self.assertIn("active-probe", pm_names)
        for dead in ("noop-release-canary-be566de0cc", "ae378-probe-178451b8", "rv-ae37-0f155081", "f340-probe"):
            self.assertNotIn(dead, lwl_names)
            self.assertNotIn(dead, pm_names)
            self.assertNotIn(f"/v1/lanes/{dead}/role-telemetry", telemetry_queries)

        unconf_names = [u["name"] for u in res["unconfigured_repos"]]
        self.assertEqual(unconf_names, ["fresh-repo"])


if __name__ == "__main__":
    unittest.main()
