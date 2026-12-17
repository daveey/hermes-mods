"""Bridge loop views, portfolio aggregation, and cache coordination."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        BRIDGE_PATH,
        RepoptBridgeFixture,
        _load_module,
    )
else:
    from repopt_test_helpers import (
        BRIDGE_PATH,
        RepoptBridgeFixture,
        _load_module,
    )


class RepoptBridgeTests(RepoptBridgeFixture, unittest.TestCase):
    def test_prefetch_overlaps_fixed_reads_and_preserves_queries_and_errors(self):
        from concurrent.futures import ThreadPoolExecutor
        overlap = threading.Barrier(4)
        calls = []

        def getter(path, params=None):
            calls.append((path, params))
            if path == "/v1/lanes":
                return {"lanes": [{"name": "alpha"}]}
            if path in {"/v1/lanes/alpha/situational-slug", "/v1/lanes/alpha/dependencies",
                        "/v1/asks", "/v1/workers"} and not (params or {}).get("offset"):
                if path == "/v1/asks" and params.get("limit") != 500:
                    return {"asks": ["different query"]}
                overlap.wait(timeout=3)
                if path.endswith("dependencies"):
                    raise ValueError("optional dependency read")
            return {"path": path, "params": params}

        with ThreadPoolExecutor(max_workers=4) as pool:
            get = self.bridge._prefetch_view_getter(getter, "alpha", pool)
            get("/v1/lanes")
            self.assertEqual(get("/v1/lanes/alpha/situational-slug")["path"],
                             "/v1/lanes/alpha/situational-slug")
            with self.assertRaisesRegex(ValueError, "optional dependency"):
                get("/v1/lanes/alpha/dependencies", {"limit": 5000})
            get("/v1/workers")
            get("/v1/asks", {"limit": 500, "lane": "alpha"})
            self.assertEqual(get("/v1/asks", {"lane": "alpha", "limit": 1}),
                             {"asks": ["different query"]})
            get("/v1/cards", {"lane": "alpha", "offset": 500})
        self.assertEqual(sum(p == "/v1/workers" for p, _ in calls), 1)
        self.assertIn(("/v1/cards", {"lane": "alpha", "offset": 500}), calls)

    def test_prefetch_missing_lane_does_not_fan_out(self):
        from concurrent.futures import ThreadPoolExecutor
        getter = mock.Mock(return_value={"lanes": []})
        with ThreadPoolExecutor(max_workers=4) as pool:
            get = self.bridge._prefetch_view_getter(getter, "missing", pool)
            self.assertEqual(get("/v1/lanes"), {"lanes": []})
        getter.assert_called_once_with("/v1/lanes", None)

    def test_portfolio_revalidation_returns_snapshot_without_forcing_or_evicting(self):
        key = f"{self.hermes_home}|7d"
        view_key = (str(self.hermes_home), "alpha", None)
        snapshot = {"loops": [{"lane": "alpha"}]}
        self.bridge._LIST_CACHE[key] = (time.monotonic(), snapshot)
        self.bridge._VIEW_CACHE[view_key] = (time.monotonic(), {"lane": "alpha"})
        generation = self.bridge._CACHE_GEN
        with mock.patch.object(self.bridge, "_schedule_list_refresh") as schedule:
            result = self.bridge.list_loops_and_repos(self.hermes_home, revalidate=True)
        self.assertIs(result, snapshot)
        schedule.assert_called_once()
        self.assertIn(view_key, self.bridge._VIEW_CACHE)
        self.assertEqual(self.bridge._CACHE_GEN, generation)

    def test_portfolio_invalidation_during_refresh_runs_trailing_refresh(self):
        key = f"{self.hermes_home}|7d"
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def compute(*args):
            calls.append(1)
            if len(calls) == 1:
                started.set()
                self.assertTrue(release.wait(3))
            else:
                finished.set()

        with mock.patch.object(self.bridge, "_compute_loops_and_repos", side_effect=compute):
            self.bridge._schedule_list_refresh(self.hermes_home, None, "7d", 168, key)
            self.assertTrue(started.wait(3))
            self.bridge._schedule_list_refresh(self.hermes_home, None, "7d", 168, key, revalidate=True)
            release.set()
            self.assertTrue(finished.wait(3))
        self.assertEqual(len(calls), 2)

    def test_get_loop_view_singleflight_rechecks_cache_after_waiting(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import threading

        entered = threading.Event()
        release = threading.Event()
        waiting = threading.Event()
        result = {"lane": "alpha"}
        cache_key = (str(self.hermes_home), "alpha", None)
        real_key_lock = self.bridge._key_lock

        def key_lock(locks, key):
            if entered.is_set():
                waiting.set()
            return real_key_lock(locks, key)

        def compute(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test did not release first computation")
            with self.bridge._CACHE_LOCK:
                self.bridge._VIEW_CACHE[cache_key] = (self.bridge.time.monotonic(), result)
            return result

        with mock.patch.object(self.bridge, "_load_repoptimizer", return_value=object()), \
             mock.patch.object(self.bridge, "_key_lock", side_effect=key_lock), \
             mock.patch.object(self.bridge, "_compute_loop_view", side_effect=compute) as compute_mock:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.bridge.get_loop_view, self.hermes_home, "alpha")
                try:
                    self.assertTrue(entered.wait(5), "cold cache did not reach computation")
                    second = pool.submit(self.bridge.get_loop_view, self.hermes_home, "alpha")
                    self.assertTrue(waiting.wait(5), "second caller did not wait for singleflight")
                finally:
                    release.set()
                self.assertIs(first.result(timeout=5), result)
                self.assertIs(second.result(timeout=5), result)
            self.assertEqual(compute_mock.call_count, 1)
            self.assertIs(self.bridge.get_loop_view(self.hermes_home, "alpha"), result)
            self.assertEqual(compute_mock.call_count, 1)


    def test_list_loops_and_repos_active_missing_lane_aurora_only_and_unconfigured(self) -> None:
        self._setup_sample_repos()
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: {
                "lanes": [
                    {
                        "name": "alpha",
                        "title": "Alpha Loop",
                        "session_id": "bound-alpha",
                        "paused": False,
                        "max_concurrent_runs": 4,
                        "running": 2,
                        "ready": 3,
                        "blocked": 1,
                        "settled": 6,
                        "total": 12,
                        "in_ci_mq": 1,
                        "closed_today": 2,
                    },
                    {
                        "name": "babybear",
                        "title": "BabyBear",
                        "session_id": "bound-babybear",
                        "paused": True,
                        "max_concurrent_runs": 2,
                        "running": 0,
                        "ready": 4,
                        "blocked": 0,
                        "settled": 10,
                        "total": 14,
                    },
                ]
            },
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        self.assertTrue(res["available"])
        self.assertTrue(res["cp_available"])

        loops_by_lane = {lp["lane"]: lp for lp in res["loops"]}
        self.assertEqual(set(loops_by_lane.keys()), {"alpha", "beta"})
        self.assertEqual(loops_by_lane["alpha"]["session_id"], "bound-alpha")
        self.assertIsNone(loops_by_lane["beta"]["session_id"])
        self.assertEqual(res["lanes_without_loop"][0]["session_id"], "bound-babybear")
        self.assertEqual(res["aurora_lanes"]["alpha"]["session_id"], "bound-alpha")
        self.assertEqual(loops_by_lane["alpha"]["status"], "active")
        self.assertEqual(loops_by_lane["alpha"]["running"], 2)
        self.assertEqual(loops_by_lane["alpha"]["max_concurrent_runs"], 4)
        self.assertEqual(loops_by_lane["alpha"]["settled_pct"], 50.0)
        self.assertEqual(loops_by_lane["beta"]["status"], "missing_lane")

        self.assertEqual([x["lane"] for x in res["lanes_without_loop"]], ["babybear"])
        self.assertEqual(res["lanes_without_loop"][0]["status"], "paused")
        self.assertIn("babybear", res["aurora_lanes"])
        self.assertFalse(res["aurora_lanes"]["babybear"]["has_loop"])
        self.assertTrue(res["aurora_lanes"]["alpha"]["has_loop"])

        self.assertEqual([r["name"] for r in res["unconfigured_repos"]], ["gamma-repo"])
        gamma_entry = res["unconfigured_repos"][0]
        self.assertTrue(gamma_entry["has_non_loop_hermes_dir"])
        self.assertEqual(gamma_entry["detected_subsystems"], ["python", "rust"])


    def test_list_loops_enriches_portfolio_telemetry_from_loop_view(self) -> None:
        self._setup_sample_repos()
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: {
                "lanes": [
                    {
                        "name": "alpha",
                        "title": "Alpha Loop",
                        "session_id": "bound-alpha",
                        "paused": False,
                        "max_concurrent_runs": 1,
                        "concurrency_capped": True,
                        "max_concurrent_runs_reason": "Throttle red_main_cap=1",
                        "running": 2,
                        "ready": 0,
                        "blocked": 5,
                    }
                ]
            },
        )
        rich_view = {
            "version": 2,
            "lane": "alpha",
            "lane_status": "active",
            "header": {
                "outcomes": {"r4_fail_timeout_ratio": 0.05},
                "concurrency": {"limiter": {"kind": "concurrency", "text": "at max (2/1)"}},
                "probes": [{"id": "p1", "points": [{"passed": True}]}],
            },
            "queue": {"proposed_specs": [{"file": "docs/specs/proposed/s1.md"}], "active_specs": []},
            "active": [{"id": "c1"}, {"id": "c2"}],
            "telemetry": {
                "metrics": {
                    "done": 75,
                    "total": 100,
                    "settledPct": 75.0,
                    "running": 2,
                    "scheduled": 4,
                    "blocked": 19,
                    "remaining": 25,
                    "closedToday": 12,
                    "closed72h": 30,
                    "rollingRatePerDay": 10.0,
                    "rollingEtaDays": 2.5,
                    "cbTrippedCount": 3,
                },
                "nextFanoutGate": {"nodeKey": "c_gate", "title": "Core Gate", "downstreamCount": 9},
                "rootBlockers": [{"nodeKey": "c_gate", "title": "Core Gate", "transitiveUnblocks": 9}],
                "burnSeries": [{"label": "D1", "scope": 100, "done": 60, "rem": 40}, {"label": "D2", "scope": 100, "done": 75, "rem": 25}],
                "groups": [{"id": "g1", "total": 4, "settled": 4}, {"id": "g2", "total": "bad", "done": 1}],
                "workers": [{"name": "worker-a1", "active": 6, "max": 16}],
            },
        }
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(
                self.bridge,
                "get_loop_view",
                side_effect=lambda home, lane, **_kw: rich_view if lane == "alpha" else {},
            ),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        alpha = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        self.assertEqual(alpha["settled"], 75)
        self.assertEqual(alpha["total"], 100)
        self.assertEqual(alpha["settled_pct"], 75.0)
        self.assertEqual(alpha["closed_today"], 12)
        self.assertEqual(alpha["rolling_rate_per_day"], 10.0)
        self.assertEqual(alpha["rolling_eta_days"], 2.5)
        self.assertEqual(alpha["cb_tripped"], 3)
        self.assertEqual(alpha["pending_specs"], 1)
        self.assertEqual(alpha["r4_health"], "R4 OK")
        self.assertEqual(alpha["max_concurrent_runs_reason"], "Throttle red_main_cap=1")
        self.assertEqual(alpha["next_gate"]["title"], "Core Gate")
        self.assertEqual(alpha["root_blockers_count"], 1)
        self.assertEqual(len(alpha["burn_series"]), 2)
        self.assertEqual(alpha["groups_total"], 2)
        self.assertEqual(alpha["groups_done"], 1)
        self.assertEqual(res["workers"][0]["name"], "worker-a1")


    def test_role_mix_normalization_and_portfolio_aggregation(self) -> None:
        raw_a = {
            "window_days": 7,
            "by_role": [
                {"role": "builder", "lens": None, "runs": 10, "completed_runs": 8, "active_work_seconds": 3600.0, "input_tokens": 800_000, "output_tokens": 200_000, "cost_usd": 4.0},
                {"role": "vetter", "lens": None, "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 200_000, "output_tokens": 50_000, "cost_usd": 1.0},
            ],
            "role_series": {
                "builder": [{"bucket": 0, "runs": 4, "tokens": 400_000, "cost_usd": 1.5, "active_work_seconds": 1200.0}, {"bucket": 1, "runs": 6, "tokens": 600_000, "cost_usd": 2.5, "active_work_seconds": 2400.0}],
                "vetter": [{"bucket": 0, "runs": 2, "tokens": 100_000, "cost_usd": 0.4, "active_work_seconds": 300.0}, {"bucket": 1, "runs": 2, "tokens": 150_000, "cost_usd": 0.6, "active_work_seconds": 300.0}],
            },
        }
        raw_b = {
            "window_days": 7,
            "by_role": [
                {"role": "builder", "lens": None, "runs": 5, "completed_runs": 5, "active_work_seconds": 1800.0, "input_tokens": 500_000, "output_tokens": 250_000, "cost_usd": 3.0},
            ],
            "role_series": {
                "builder": [{"bucket": 0, "runs": 2, "tokens": 250_000, "cost_usd": 1.0, "active_work_seconds": 600.0}, {"bucket": 1, "runs": 3, "tokens": 500_000, "cost_usd": 2.0, "active_work_seconds": 1200.0}],
            },
        }
        mix_a = self.bridge._normalize_role_mix(raw_a)
        mix_b = self.bridge._normalize_role_mix(raw_b)
        self.assertIsNotNone(mix_a)
        self.assertIsNotNone(mix_b)
        self.assertEqual(len(mix_a["series"]), 2)
        self.assertEqual(mix_a["series"][0], {"bucket": 0, "runs": 6, "active_minutes": 25.0, "tokens": 500_000, "cost_usd": 1.9})
        self.assertEqual(mix_a["series"][1], {"bucket": 1, "runs": 8, "active_minutes": 45.0, "tokens": 750_000, "cost_usd": 3.1})
        agg = self.bridge._aggregate_role_mix([mix_a, mix_b])
        self.assertIsNotNone(agg)
        self.assertEqual(agg["totals"]["runs"], 19)
        self.assertEqual(agg["totals"]["active_minutes"], 100.0)
        self.assertEqual(agg["totals"]["tokens"], 2_000_000)
        self.assertEqual(agg["totals"]["cost_usd"], 8.0)
        builder = next(r for r in agg["by_role"] if r["role"] == "builder")
        self.assertEqual(builder["time_pct"], 90.0)
        self.assertEqual(builder["tokens_pct"], 87.5)
        self.assertEqual(builder["cost_pct"], 87.5)
        self.assertEqual(len(builder["series"]), 2)
        self.assertEqual(builder["series"][1]["tokens"], 1_100_000)


    def test_list_loops_builds_project_role_mixes_across_configured_and_aurora_only_lanes(self) -> None:
        self._setup_sample_repos()
        role_calls: list[str] = []

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "title": "Alpha Loop", "session_id": "bound-alpha", "paused": False, "running": 1, "total": 5},
                        {"name": "hermes", "title": "Hermes Core", "session_id": "bound-hermes", "paused": False, "running": 2, "total": 20},
                        {"name": "askeve", "title": "AskEve", "paused": True, "running": 0, "total": 4},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                role_calls.append("alpha")
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 6, "completed_runs": 6, "active_work_seconds": 1800.0, "input_tokens": 400_000, "output_tokens": 100_000, "cost_usd": 2.5},
                        {"role": "accelerate", "runs": 2, "completed_runs": 2, "active_work_seconds": 600.0, "input_tokens": 80_000, "output_tokens": 20_000, "cost_usd": 0.5},
                    ],
                    "role_series": {
                        "builder": [{"bucket": i, "runs": 1 if i >= 8 else 0, "tokens": 50_000, "cost_usd": 0.2, "active_work_seconds": 120.0} for i in range(14)],
                        "accelerate": [{"bucket": i, "runs": 1 if i >= 12 else 0, "tokens": 10_000, "cost_usd": 0.05, "active_work_seconds": 60.0} for i in range(14)],
                    },
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                role_calls.append("hermes")
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 12, "completed_runs": 11, "active_work_seconds": 5400.0, "input_tokens": 900_000, "output_tokens": 300_000, "cost_usd": 6.0},
                        {"role": "retro", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 150_000, "output_tokens": 50_000, "cost_usd": 1.0},
                    ],
                    "role_series": {
                        "builder": [{"bucket": i, "runs": 1, "tokens": 100_000, "cost_usd": 0.5, "active_work_seconds": 360.0} for i in range(14)],
                        "retro": [{"bucket": i, "runs": 0, "tokens": 10_000, "cost_usd": 0.05, "active_work_seconds": 30.0} for i in range(14)],
                    },
                }
            if path == "/v1/lanes/askeve/role-telemetry":
                role_calls.append("askeve")
                return {"window_days": 7, "by_role": [], "role_series": {}}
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

        # Each active Aurora lane is fetched once; missing_lane `beta` is skipped
        self.assertEqual(sorted(role_calls), ["alpha", "askeve", "hermes"])

        # Sorted descending by active_minutes: hermes (100m) then alpha (40m); empty askeve omitted
        pmixes = res["project_role_mixes"]
        self.assertEqual([p["lane"] for p in pmixes], ["hermes", "alpha"])
        self.assertEqual([p["session_id"] for p in pmixes], ["bound-hermes", "bound-alpha"])
        self.assertEqual(pmixes[0]["title"], "Hermes Core")
        self.assertFalse(pmixes[0]["has_loop"])
        self.assertEqual(pmixes[0]["status"], "active")
        self.assertEqual(len(pmixes[0]["series"]), 14)
        self.assertEqual(pmixes[0]["series"][0]["active_minutes"], 6.5)

        self.assertEqual(pmixes[1]["title"], "Alpha Loop")
        self.assertTrue(pmixes[1]["has_loop"])
        self.assertEqual(len(pmixes[1]["series"]), 14)
        self.assertEqual(pmixes[1]["series"][13]["runs"], 2)

        # Attached to loops, aurora_lanes, and lanes_without_loop
        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        beta_loop = next(lp for lp in res["loops"] if lp["lane"] == "beta")
        self.assertIn("role_mix", alpha_loop)
        self.assertNotIn("role_mix", beta_loop)
        self.assertIn("role_mix", res["aurora_lanes"]["hermes"])
        self.assertNotIn("role_mix", res["aurora_lanes"]["askeve"])
        hermes_no_loop = next(x for x in res["lanes_without_loop"] if x["lane"] == "hermes")
        self.assertIn("role_mix", hermes_no_loop)

        # Portfolio role_mix sums alpha + hermes without double-counting alpha
        self.assertEqual(res["role_mix"]["totals"]["runs"], 23)
        self.assertEqual(res["role_mix"]["totals"]["active_minutes"], 140.0)
        self.assertEqual(res["role_mix"]["totals"]["tokens"], 2_000_000)
        self.assertEqual(res["role_mix"]["totals"]["cost_usd"], 10.0)


    def test_list_loops_shares_lanes_and_workers_and_skips_duplicate_7d_role_mix_retry(self) -> None:
        self._setup_sample_repos()
        calls: list[str] = []

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            calls.append(path)
            if path == "/v1/lanes":
                return {"lanes": [{"name": "alpha", "title": "Alpha Loop", "paused": False, "running": 1, "total": 5}]}
            if path == "/v1/workers":
                return {"workers": [{"worker_id": "w1", "status": "idle"}]}
            if path == "/v1/lanes/alpha/role-telemetry":
                raise TimeoutError("simulated timeout")
            return {}

        seen_shared: list[dict] = []

        def _fake_view(home, lane, campaign_id=None, *, _discovered=None, _raw_lane=None, _shared_responses=None):
            if _shared_responses is not None:
                seen_shared.append(dict(_shared_responses))
            return {"version": 2, "lane": lane, "lane_status": "active", "telemetry": {"roleMix": None}}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", side_effect=_fake_view),
        ):
            self.bridge.list_loops_and_repos(self.hermes_home, window="7d")

        # /v1/lanes and /v1/workers are fetched once and shared; 7d role-telemetry is not retried after get_loop_view
        self.assertEqual(calls.count("/v1/lanes"), 1)
        self.assertEqual(calls.count("/v1/workers"), 1)
        self.assertEqual(calls.count("/v1/lanes/alpha/role-telemetry"), 0)
        self.assertTrue(seen_shared)
        self.assertIn("/v1/lanes", seen_shared[0])
        self.assertIn("/v1/workers", seen_shared[0])
        cached = next(iter(self.bridge._LIST_CACHE.values()))[1]
        seed = next(lp for lp in cached["loops"] if lp["lane"] == "alpha")["deck_view"]
        self.assertTrue(seed["compact"])
        self.assertEqual(seed["lane"], "alpha")


    def test_get_loop_view_active_missing_lane_and_unknown(self) -> None:
        self._setup_sample_repos()

        def _fake_get(base, tok, path, params=None, timeout=8.0):
            if path == "/v1/lanes":
                return {"lanes": [{"name": "alpha", "paused": False, "max_concurrent_runs": 3}]}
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
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            active_view = self.bridge.get_loop_view(self.hermes_home, "alpha")
            self.assertEqual(active_view["version"], 2)
            self.assertEqual(active_view["lane_status"], "active")
            self.assertIn("telemetry", active_view)
            self.assertIn("metrics", active_view["telemetry"])

            missing_view = self.bridge.get_loop_view(self.hermes_home, "beta")
            self.assertEqual(missing_view["version"], 2)
            self.assertEqual(missing_view["lane_status"], "missing_lane")
            self.assertIn("telemetry", missing_view)

            with self.assertRaises(KeyError):
                self.bridge.get_loop_view(self.hermes_home, "totally-unknown-lane")



def test_get_loop_view_serves_stale_while_revalidating_in_background(tmp_path) -> None:
    bridge = _load_module("repopt_bridge", BRIDGE_PATH)
    bridge.invalidate_cache()
    home = tmp_path / "hermes"
    home.mkdir()
    cache_key = (str(home), "hermes", None)
    stale_payload = {"lane": "hermes", "version": 1}
    fresh_payload = {"lane": "hermes", "version": 2}
    refreshed = threading.Event()

    def _fake_compute(*_args, **_kwargs):
        with bridge._CACHE_LOCK:
            bridge._VIEW_CACHE[cache_key] = (time.monotonic(), fresh_payload)
        refreshed.set()
        return fresh_payload

    with bridge._CACHE_LOCK:
        bridge._VIEW_CACHE[cache_key] = (time.monotonic() - (bridge._TTL_S + 5.0), stale_payload)

    with (
        mock.patch.object(bridge, "_load_repoptimizer", return_value=SimpleNamespace()),
        mock.patch.object(bridge, "_compute_loop_view", side_effect=_fake_compute),
    ):
        first = bridge.get_loop_view(home, "hermes")
        assert first == stale_payload
        assert refreshed.wait(timeout=3.0)
        second = bridge.get_loop_view(home, "hermes")
        assert second == fresh_payload
    bridge.invalidate_cache()


if __name__ == "__main__":
    unittest.main()

def test_compact_loop_view_strips_heavy_fields_without_mutating_cache():
    import json
    bridge = _load_module("compact_bridge_test", BRIDGE_PATH)
    card = {"id": "c1", "st": "running", "ms": "m1", "chronologyEvents": ["x" * 500_000],
            "skillRoiRuns": ["x" * 200_000], "harnessRoiRuns": ["x" * 100_000]}
    view = {"lane": "alpha", "telemetry": {"cards": [card], "dagNodes": [{"id": "c1"}],
            "groups": [{"id": "m1"}], "commandDocuments": ["x" * 836_000], "chronology": ["x" * 57_000]},
            "active": [card]}
    before = json.dumps(view)
    compact = bridge.compact_loop_view(view)
    assert len(json.dumps(compact)) < 150_000
    assert compact["telemetry"]["cards"] == [{"id": "c1", "st": "running", "ms": "m1"}]
    assert compact["telemetry"]["dagNodes"] == [{"id": "c1", "status": "running"}]
    assert json.dumps(view) == before
    history = {"telemetry": {"cards": [
        {"id": f"done-{i}", "st": "done", "ms": "m1", "title": "historical card" * 50}
        for i in range(1000)
    ], "dagNodes": [{"cardIds": ["done-0"]}]}}
    summary = bridge.compact_loop_view(history)
    assert summary["telemetry"]["settledByGroup"] == {"m1": 1000}
    assert summary["telemetry"]["dagNodes"][0]["status"] == "done"
    assert len(json.dumps(summary)) < 150_000


def test_compact_does_not_walk_settled_card_fields():
    bridge = _load_module("compact_no_settled_walk", BRIDGE_PATH)

    class NoWalk(dict):
        def items(self):
            raise AssertionError("settled card detail traversed")

    view = {"telemetry": {"cards": [
        {"id": "done-1", "st": "done", "ms": "m1", "title": NoWalk(large="history")},
        {"id": "held-1", "st": "blocked", "wait": {"kind": "human"}},
    ], "dagNodes": [{"cardIds": ["done-1"]}]}}
    result = bridge.compact_loop_view(view)
    assert result["telemetry"]["cards"] == [{"id": "held-1", "st": "blocked", "wait": {"kind": "human"}}]
    assert result["telemetry"]["settledByGroup"] == {"m1": 1}
    assert result["telemetry"]["dagNodes"][0]["status"] == "done"
    assert len(view["telemetry"]["cards"]) == 2


def test_http_default_projects_but_explicit_full_preserves_explorer(tmp_path):
    bridge = _load_module("http_default_test", BRIDGE_PATH)
    view = {"lane": "alpha", "telemetry": {"cards": [], "commandDocuments": ["large"]}}
    with mock.patch.object(bridge, "get_loop_view", return_value=view):
        assert "commandDocuments" not in bridge.read_loop_view(tmp_path, "alpha")["telemetry"]
        assert bridge.read_loop_view(tmp_path, "alpha", compact=False) is view
        assert view["telemetry"]["commandDocuments"] == ["large"]


def test_compact_does_not_traverse_discarded_card_history():
    bridge = _load_module("compact_no_history_walk", BRIDGE_PATH)
    class NoWalk(dict):
        def items(self):
            raise AssertionError("discarded card history traversed")
    card = {"id": "c1", "st": "running", "runs": [NoWalk(secret="history")],
            "body": NoWalk(large="body"), "wait": {"kind": "ci"}}
    view = {"telemetry": {"cards": [card]}}
    result = bridge.compact_loop_view(view)
    assert result["telemetry"]["cards"] == [{"id": "c1", "st": "running", "wait": {"kind": "ci"}}]
    assert "runs" in card
    result["telemetry"]["cards"][0]["wait"]["kind"] = "changed"
    assert card["wait"]["kind"] == "ci"


def test_discovery_single_flight_ttl_isolation_and_failure(tmp_path):
    from types import SimpleNamespace
    from concurrent.futures import ThreadPoolExecutor
    bridge = _load_module("discovery_cache_test", BRIDGE_PATH)
    now = [100.0]
    calls = []
    def discover(home, **kw):
        calls.append(str(home))
        return [{"lane": "alpha", "nested": {"value": 1}}]
    registry = SimpleNamespace(discover=discover)
    repopt = SimpleNamespace(loop_registry=registry)
    with mock.patch.object(bridge, "_code_root", return_value=tmp_path), \
         mock.patch.object(bridge.time, "monotonic", side_effect=lambda: now[0]):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(lambda _: bridge._discover_loops(tmp_path, repopt), range(20)))
        assert len(calls) == 1
        rows[0][0]["nested"]["value"] = 2
        assert bridge._discover_loops(tmp_path, repopt)[0]["nested"]["value"] == 1
        now[0] += 36
        bridge._discover_loops(tmp_path, repopt)
        assert len(calls) == 2
        bridge.invalidate_cache()
        bridge._discover_loops(tmp_path, repopt)
        assert len(calls) == 3
        bridge._discover_loops(tmp_path / "other", repopt)
        assert len(calls) == 4
        registry2 = SimpleNamespace(discover=mock.Mock(side_effect=RuntimeError("offline")))
        with __import__('pytest').raises(RuntimeError):
            bridge._discover_loops(tmp_path, SimpleNamespace(loop_registry=registry2))
        registry2.discover = mock.Mock(return_value=[])
        assert bridge._discover_loops(tmp_path, SimpleNamespace(loop_registry=registry2)) == []
        assert bridge._discover_loops(tmp_path, SimpleNamespace(loop_registry=registry2)) == []
        assert registry2.discover.call_count == 1


def test_compact_preserves_lane_health_circuit_breaker_fields():
    bridge = _load_module("compact_health_test", BRIDGE_PATH)
    fields = {"rc": 3, "mr": 3, "cc": 4, "mc": 4, "run_count": 3,
              "max_runs": 3, "comment_count": 4, "max_comments": 4,
              "block_reason": "comment budget exceeded"}
    card = {"id": "blocked-card", "st": "blocked", "cbTripped": True, **fields}
    projected = bridge.compact_loop_view({"telemetry": {"cards": [card]}})
    assert projected["telemetry"]["cards"][0] == card


def test_force_refresh_preserves_view_swr_while_portfolio_is_recomputing(tmp_path):
    bridge = _load_module("refresh_bridge_test", BRIDGE_PATH)
    key = (str(tmp_path), "alpha", None)
    stale = {"lane": "alpha"}
    bridge._VIEW_CACHE[key] = (time.monotonic(), stale)
    entered, release = threading.Event(), threading.Event()

    def compute(*args):
        entered.set()
        assert release.wait(5)
        return {}

    with mock.patch.object(bridge, "_load_repoptimizer", return_value=object()), \
         mock.patch.object(bridge, "_compute_loops_and_repos", side_effect=compute), \
         mock.patch.object(bridge, "_schedule_view_refresh") as schedule:
        worker = threading.Thread(target=lambda: bridge.list_loops_and_repos(tmp_path, force_refresh=True))
        worker.start()
        try:
            assert entered.wait(5)
            assert bridge.get_loop_view(tmp_path, "alpha") is stale
            schedule.assert_called_once()
        finally:
            release.set()
            worker.join(5)

def test_http_refresh_serves_cached_projection_and_schedules_rebuild(tmp_path):
    bridge = _load_module("http_refresh_test", BRIDGE_PATH)
    key = (str(tmp_path), "alpha", None)
    cached = {"lane": "alpha", "telemetry": {"cards": []}}
    bridge._VIEW_CACHE[key] = (time.monotonic(), cached)
    with mock.patch.object(bridge, "_load_repoptimizer", return_value=object()), \
         mock.patch.object(bridge, "_compute_loop_view", side_effect=AssertionError("blocking rebuild")), \
         mock.patch.object(bridge, "_schedule_view_refresh") as schedule:
        result = bridge.read_loop_view(tmp_path, "alpha", refresh=True)
        assert result["compact"] is True
        assert result["lane"] == "alpha"
        schedule.assert_called_once()
        assert bridge.read_loop_view(tmp_path, "alpha", compact=False) is cached


def test_direct_forced_view_does_not_replay_pre_event_cache(tmp_path):
    bridge = _load_module("forced_view_test", BRIDGE_PATH)
    key = (str(tmp_path), "alpha", None)
    bridge._VIEW_CACHE[key] = (time.monotonic(), {"old": True})
    with mock.patch.object(bridge, "_load_repoptimizer", return_value=object()), \
         mock.patch.object(bridge, "_compute_loop_view", return_value={"fresh": True}) as compute:
        assert bridge.get_loop_view(tmp_path, "alpha", force_refresh=True) == {"fresh": True}
        compute.assert_called_once()


def test_schedule_list_refresh_preserves_fresh_view_cache_and_reuses_pools(tmp_path):
    bridge = _load_module("list_refresh_preserves_views_test", BRIDGE_PATH)
    view_key = (str(tmp_path), "alpha", None)
    fresh_ts = time.monotonic()
    bridge._VIEW_CACHE[view_key] = (fresh_ts, {"lane": "alpha"})
    done = threading.Event()

    def compute(*args):
        done.set()
        return {"loops": []}

    with mock.patch.object(bridge, "_compute_loops_and_repos", side_effect=compute):
        bridge._schedule_list_refresh(tmp_path, None, "7d", 168, f"{tmp_path}|7d", revalidate=True)
        assert done.wait(3)
    assert bridge._VIEW_CACHE[view_key][0] == fresh_ts
    assert bridge._bridge_pool("_SHARED_CP_POOL", 3, "repopt-shared") is bridge._bridge_pool("_SHARED_CP_POOL", 3, "repopt-shared")
    assert bridge._bridge_pool("_CP_PREFETCH_POOL", 4, "repopt-cp") is bridge._bridge_pool("_CP_PREFETCH_POOL", 4, "repopt-cp")


def test_revalidate_coalesces_fresh_list_and_view_snapshots_and_memoizes_compact_view(tmp_path):
    bridge = _load_module("revalidate_coalesce_test", BRIDGE_PATH)
    list_key = f"{tmp_path}|7d"
    view_key = (str(tmp_path), "alpha", None)
    now = bridge.time.monotonic()
    bridge._LIST_CACHE[list_key] = (now, {"loops": [{"lane": "alpha"}]})
    full_view = {"lane": "alpha", "telemetry": {"cards": [{"id": "t_1", "st": "ready", "title": "x"}], "commandDocuments": ["big"]}}
    bridge._VIEW_CACHE[view_key] = (now, full_view)

    with mock.patch.object(bridge, "_compute_loops_and_repos") as compute_list, \
         mock.patch.object(bridge, "_compute_loop_view") as compute_view:
        # Sub-5s revalidate bursts return cached snapshots without spawning rebuild threads.
        assert bridge.list_loops_and_repos(tmp_path, revalidate=True)["loops"][0]["lane"] == "alpha"
        first_compact = bridge.read_loop_view(tmp_path, "alpha", refresh=True)
        second_compact = bridge.read_loop_view(tmp_path, "alpha", refresh=True)
        assert first_compact is second_compact
        assert "commandDocuments" not in first_compact["telemetry"]
        compute_list.assert_not_called()
        compute_view.assert_not_called()

    # Once snapshot age exceeds _REVALIDATE_MIN_AGE_S, revalidate schedules a background refresh.
    old = bridge.time.monotonic() - bridge._REVALIDATE_MIN_AGE_S - 1.0
    bridge._LIST_CACHE[list_key] = (old, {"loops": [{"lane": "alpha"}]})
    done = threading.Event()
    with mock.patch.object(bridge, "_compute_loops_and_repos", side_effect=lambda *a: done.set() or {"loops": []}):
        bridge.list_loops_and_repos(tmp_path, revalidate=True)
        assert done.wait(3)
