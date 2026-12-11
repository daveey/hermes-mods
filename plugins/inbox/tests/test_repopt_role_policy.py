"""Bridge role policy, concurrency pins, ROI, and preset propagation."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        RepoptBridgeFixture,
    )
else:
    from repopt_test_helpers import (
        RepoptBridgeFixture,
    )


class RepoptBridgeTests(RepoptBridgeFixture, unittest.TestCase):
    def test_role_policy_propagation_and_manager_role_metadata(self) -> None:
        self._setup_sample_repos()
        lanes_calls = 0

        alpha_policy = {
            "preset": "blitz_build",
            "dials": {"build": "high", "accelerate": "high", "retro_hygiene": "low", "judge": "low", "discover": "off"},
        }
        hermes_policy = {
            "preset": "custom",
            "dials": {"build": "med", "accelerate": "high", "retro_hygiene": "high", "judge": "med", "discover": "off"},
        }

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            nonlocal lanes_calls
            if path == "/v1/lanes":
                lanes_calls += 1
                return {
                    "lanes": [
                        {
                            "name": "alpha",
                            "title": "Alpha Loop",
                            "paused": False,
                            "running": 1,
                            "total": 5,
                            "role_policy": alpha_policy,
                            "effective_role_policy": alpha_policy,
                            "role_policy_set_by": "david:inbox-ui",
                            "role_policy_set_at": "2026-12-05T01:00:00Z",
                            "role_policy_expires_at": "2026-12-06T01:00:00Z",
                        },
                        {
                            "name": "hermes",
                            "title": "Hermes Core",
                            "paused": False,
                            "running": 2,
                            "total": 20,
                            "role_policy": hermes_policy,
                            "effective_role_policy": hermes_policy,
                            "role_policy_set_by": "david:inbox-ui",
                            "role_policy_set_at": "2026-12-05T02:00:00Z",
                            "role_policy_expires_at": None,
                        },
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "manager", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                        {"role": "accelerate", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                        {"role": "builder", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 5, "completed_runs": 5, "active_work_seconds": 1200.0, "input_tokens": 100_000, "output_tokens": 20_000, "cost_usd": 1.0},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/alpha/situational-slug":
                return {"counts": {"running": 1, "ready": 1}}
            if path == "/v1/cards":
                return {"cards": [], "has_more": False}
            if path == "/v1/lanes/alpha/dependencies":
                return {"edges": [], "truncated": False}
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        self.assertIn("manager", self.bridge.ROLE_ORDER)
        self.assertEqual(self.bridge.ROLE_META["manager"]["color"], "#6366f1")

        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        # Single /v1/lanes call — zero N+1 overhead
        self.assertEqual(lanes_calls, 1)
        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["role_policy"], alpha_policy)
        self.assertEqual(by_lane["alpha"]["effective_role_policy"], alpha_policy)
        self.assertEqual(by_lane["alpha"]["role_policy_set_by"], "david:inbox-ui")
        self.assertEqual(by_lane["alpha"]["role_policy_set_at"], "2026-12-05T01:00:00Z")
        self.assertEqual(by_lane["alpha"]["role_policy_expires_at"], "2026-12-06T01:00:00Z")
        self.assertEqual(by_lane["hermes"]["role_policy"], hermes_policy)
        # Canonical tie-break ordering places builder, accelerate, manager cleanly
        self.assertEqual([r["role"] for r in by_lane["alpha"]["by_role"]], ["builder", "accelerate", "manager"])

        # Single-loop view attaches role_policy fields onto telemetry.rolesAndRoi without N+1
        self.bridge.invalidate_cache()
        lanes_calls = 0
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            view = self.bridge.get_loop_view(self.hermes_home, "alpha")
        self.assertEqual(lanes_calls, 1)
        rr = view["telemetry"]["rolesAndRoi"]
        self.assertEqual(rr["role_policy"], alpha_policy)
        self.assertEqual(rr["effective_role_policy"], alpha_policy)
        self.assertEqual(rr["role_policy_set_by"], "david:inbox-ui")
        self.assertEqual(rr["role_policy_expires_at"], "2026-12-06T01:00:00Z")


    def test_concurrency_pin_fields_propagated_to_project_role_mixes(self) -> None:
        self._setup_sample_repos()
        lanes_calls = 0

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            nonlocal lanes_calls
            if path == "/v1/lanes":
                lanes_calls += 1
                return {
                    "lanes": [
                        {
                            "name": "alpha",
                            "title": "Alpha Loop",
                            "paused": False,
                            "running": 2,
                            "total": 10,
                            "max_concurrent_runs": 12,
                            "max_concurrent_runs_set_by": "david",
                            "max_concurrent_runs_reason": "burst for launch",
                            "max_concurrent_runs_expires_at": "2026-12-06T08:00:00Z",
                        },
                        {
                            "name": "hermes",
                            "title": "Hermes Core",
                            "paused": False,
                            "running": 1,
                            "total": 8,
                            "max_concurrent_runs": 1,
                            "max_concurrent_runs_set_by": "repopt:watch-main",
                            "max_concurrent_runs_reason": "red_main_cap=1",
                            "max_concurrent_runs_expires_at": None,
                        },
                    ]
                }
            if path in ("/v1/lanes/alpha/role-telemetry", "/v1/lanes/hermes/role-telemetry"):
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                    ],
                    "role_series": {},
                }
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        self.assertEqual(lanes_calls, 1)
        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs"], 12)
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_set_by"], "david")
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_reason"], "burst for launch")
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_expires_at"], "2026-12-06T08:00:00Z")

        self.assertEqual(by_lane["hermes"]["max_concurrent_runs"], 1)
        self.assertEqual(by_lane["hermes"]["max_concurrent_runs_set_by"], "repopt:watch-main")
        self.assertEqual(by_lane["hermes"]["max_concurrent_runs_reason"], "red_main_cap=1")
        self.assertIsNone(by_lane["hermes"]["max_concurrent_runs_expires_at"])


    def test_role_roi_propagation_and_older_cp_fallback(self) -> None:
        self._setup_sample_repos()
        alpha_roi = {
            "judge": {"reviews_total": 8, "revisions_requested": 3, "catch_rate_pct": 37.5},
            "retro": {"cards_done": 4, "runs": 5, "avg_runs_per_card": 1.25, "net_loc_delta": -42, "loc_samples": 4},
            "scout": {
                "cards_done": 2,
                "proposals_total": 5,
                "proposals_shipped": 3,
                "ship_rate_pct": 60.0,
                "friction_runs_24h": 4,
                "friction_runs_prev_24h": 8,
                "friction_delta_pct": -50.0,
            },
        }

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "title": "Alpha Loop", "paused": False, "running": 1, "total": 5},
                        {"name": "hermes", "title": "Hermes Core", "paused": False, "running": 1, "total": 8},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 5, "completed_runs": 5, "active_work_seconds": 1200.0, "input_tokens": 100_000, "output_tokens": 20_000, "cost_usd": 1.0},
                    ],
                    "role_series": {},
                    "role_roi": alpha_roi,
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                # Simulate older Aurora CP without `role_roi`
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.5},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/alpha/situational-slug":
                return {"counts": {"running": 1, "ready": 0}}
            if path == "/v1/cards":
                return {"cards": [], "has_more": False}
            if path == "/v1/lanes/alpha/dependencies":
                return {"edges": [], "truncated": False}
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["role_roi"], alpha_roi)
        self.assertIsNone(by_lane["hermes"]["role_roi"])

        self.bridge.invalidate_cache()
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            view = self.bridge.get_loop_view(self.hermes_home, "alpha")
        self.assertEqual(view["telemetry"]["roleMix"]["role_roi"], alpha_roi)
        self.assertEqual(view["telemetry"]["rolesAndRoi"]["role_roi"], alpha_roi)


    def test_update_lane_role_policy_validation_and_forwarding(self) -> None:
        calls: list[tuple[str, str, Any]] = []

        def _fake_req(base, tok, method, path, params=None, body=None, timeout=8.0):
            calls.append((method, path, body))
            if method == "GET" and path.endswith("/policy"):
                return {"revision": 7, "switches": {key: {} for key in ("roles.preset", "roles.dials.build", "roles.dials.retro_hygiene")}}
            if method == "GET":
                return {"lanes": [{"name": "alpha"}]}
            self.assertEqual((method, path), ("PATCH", "/v1/lanes/alpha/policy"))
            # These fixture rejections represent CP validation, not client enums.
            if (body["changes"].get("roles.preset") == "turbo_bogus"
                or "roles.dials.unknown_dial" in body["changes"]
                or body["changes"].get("roles.dials.build") == "max"
                or body.get("ttl_seconds", 1) < 0):
                raise ValueError("CP rejected policy")
            return {"policy": {"revision": 8}}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=_fake_req,
        )
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp):
            res = self.bridge.update_lane_role_policy(
                self.hermes_home,
                "alpha",
                {
                    "preset": "blitz_build",
                    "dials": {"build": "high", "retro_hygiene": "low"},
                    "ttl_seconds": 21600,
                },
            )
            self.assertTrue(res["ok"])
            self.assertEqual(calls[-1][:2], ("GET", "/v1/lanes"))
            self.assertEqual(calls[-2][2], {
                "actor": "operator:desktop", "reason": "desktop lane policy update", "expected_revision": 7,
                "changes": {"roles.preset": "blitz_build", "roles.dials.build": "high", "roles.dials.retro_hygiene": "low"},
                "ttl_seconds": 21600})

            res_clear = self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"clear": True})
            self.assertTrue(res_clear["ok"])
            self.assertEqual(calls[-2][2]["changes"], {"roles.preset": None, "roles.dials.build": None, "roles.dials.retro_hygiene": None})

            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "turbo_bogus"})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"dials": {"unknown_dial": "high"}})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"dials": {"build": "max"}})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "balanced", "ttl_seconds": -5})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "balanced", "ttl_seconds": True})


    def test_list_loops_propagates_role_policy_presets_from_cp(self) -> None:
        self._setup_sample_repos()
        cp_presets = {
            "blitz_build": {
                "build": "high",
                "accelerate": "high",
                "retro_hygiene": "low",
                "judge": "low",
                "discover": "off",
            },
            "balanced": {
                "build": "med",
                "accelerate": "med",
                "retro_hygiene": "med",
                "judge": "med",
                "discover": "low",
            },
            "turbo_ship": {
                "build": "high",
                "accelerate": "high",
                "retro_hygiene": "off",
                "judge": "med",
                "discover": "off",
            },
        }
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {
                    "lanes": [{"name": "alpha", "running": 1, "ready": 2, "paused": False}],
                    "role_policy_presets": cp_presets,
                }
                if path == "/v1/lanes"
                else {}
            ),
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.hermes_home)
        self.assertTrue(res["cp_available"])
        self.assertEqual(res["role_policy_presets"], cp_presets)

        # Absent role_policy_presets from CP -> None (UI falls back to built-in)
        fake_cp_no_presets = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "alpha", "running": 1, "ready": 2, "paused": False}]}
                if path == "/v1/lanes"
                else {}
            ),
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp_no_presets),
        ):
            self.bridge.invalidate_cache()
            res2 = self.bridge.list_loops_and_repos(self.hermes_home)
        self.assertIsNone(res2["role_policy_presets"])


if __name__ == "__main__":
    unittest.main()
