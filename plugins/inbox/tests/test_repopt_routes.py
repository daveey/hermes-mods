"""Loop FastAPI routes, discussion mirroring, and factory share wiring."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        BRIDGE_PATH,
        API_PATH,
        _load_module,
    )
else:
    from repopt_test_helpers import (
        BRIDGE_PATH,
        API_PATH,
        _load_module,
    )


class FastApiLoopRoutesTests(unittest.TestCase):
    def test_loop_routes_and_discuss_mirror_wiring(self) -> None:
        try:
            import fastapi
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi/httpx not installed in this python interpreter")

        api = _load_module("_test_inbox_plugin_api_loops", API_PATH)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                home = Path(tmpdir)
                mirror_evt = threading.Event()
                mirror_calls: list[tuple] = []

                def _fake_mirror(h, card_id, text, author="operator:inbox-discuss"):
                    mirror_calls.append((h, card_id, text, author))
                    mirror_evt.set()
                    return True

                compact_calls = []
                def compact_view(view):
                    compact_calls.append(view)
                    return {**view, "compact": True}

                fake_repopt = SimpleNamespace(
                    compact_loop_view=compact_view,
                    list_loops_and_repos=lambda h, window="7d": {
                        "available": True,
                        "cp_available": True,
                        "window": window,
                        "loops": [{"lane": "alpha", "status": "active"}],
                        "lanes_without_loop": [],
                        "aurora_lanes": {},
                        "unconfigured_repos": [],
                    },
                    get_loop_view=lambda h, lane, campaign_id=None: (
                        (_ for _ in ()).throw(KeyError(f"unknown lane: {lane}"))
                        if lane == "missing"
                        else {"version": 2, "lane_status": "active", "lane": lane, "campaign_id": campaign_id}
                    ),
                    update_lane_governor=lambda h, lane, payload: {"ok": True, "lane": lane, **payload},
                    update_lane_role_policy=lambda h, lane, payload: (
                        (_ for _ in ()).throw(ValueError("invalid preset"))
                        if payload.get("preset") == "bogus"
                        else {"ok": True, "lane": lane, "role_policy": payload}
                    ),
                    preview_bootstrap=lambda rp: (
                        (_ for _ in ()).throw(ValueError("outside ~/code"))
                        if rp == "/etc"
                        else {"ok": True, "repo_path": rp, "lane": "demo"}
                    ),
                    apply_bootstrap=lambda h, payload: {"ok": True, "action": "init", "lane": "demo"},
                    create_repo_idea=lambda h, payload: {"ok": True, "slug": "my-idea", "path": "docs/ideas/my-idea.md"},
                    run_repo_doctor=lambda h, payload: {"ok": True, "lane": payload.get("lane")},
                    decide_proposed_spec=lambda h, payload: {"ok": True, "decision": payload.get("decision")},
                    mirror_discuss_comment=_fake_mirror,
                )

                bridge = _load_module("_test_route_read_bridge", BRIDGE_PATH)
                bridge.get_loop_view = fake_repopt.get_loop_view
                bridge.compact_loop_view = compact_view
                fake_repopt.read_loop_view = bridge.read_loop_view

                fake_inbox = SimpleNamespace(
                    home=home,
                    ensure_discussion=lambda key, **kw: {"ok": True, "session_id": "sess-1", "created": False},
                    _format_discussion_messages=lambda msgs, limit=6: [],
                )

                async def _noop_changed():
                    return None

                app = fastapi.FastAPI()
                app.include_router(api.router)

                with (
                    mock.patch.object(api, "_repopt", return_value=fake_repopt),
                    mock.patch.object(api, "_inbox", return_value=fake_inbox),
                    mock.patch.object(api, "_store", return_value=SimpleNamespace()),
                    mock.patch.object(api, "_changed", side_effect=_noop_changed),
                ):
                    client = TestClient(app)

                    r = client.get("/loops")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["loops"][0]["lane"], "alpha")

                    with mock.patch.object(fake_repopt, "list_loops_and_repos", return_value={"loops": []}) as read:
                        self.assertEqual(client.get("/loops?revalidate=1").status_code, 200)
                        read.assert_called_once_with(home, revalidate=True)
                        read.reset_mock()
                        self.assertEqual(client.get("/loops?refresh=1").status_code, 200)
                        read.assert_called_once_with(home, revalidate=True)
                        read.reset_mock()
                        self.assertEqual(client.get("/loops?refresh=1&revalidate=1").status_code, 200)
                        read.assert_called_once_with(home, revalidate=True)

                    r = client.get("/loops/view?lane=alpha&campaign=c1")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["version"], 2)
                    self.assertEqual(r.json()["campaign_id"], "c1")
                    self.assertTrue(r.json()["compact"])
                    r = client.get("/loops/view?lane=alpha&campaign=c1&compact=0")
                    self.assertNotIn("compact", r.json())
                    r = client.get("/loops/view?lane=alpha&campaign=c1&compact=1")
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(r.json()["compact"])
                    self.assertEqual(compact_calls[0]["campaign_id"], "c1")

                    self.assertEqual(client.get("/loops/view?lane=missing").status_code, 404)

                    r = client.put("/loops/alpha/governor", json={"max_concurrent_runs": 4, "paused": False})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["max_concurrent_runs"], 4)

                    r = client.put(
                        "/loops/lanes/alpha/role-policy",
                        json={"preset": "harden_simplify", "ttl_seconds": 86400},
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["lane"], "alpha")
                    self.assertEqual(r.json()["role_policy"]["preset"], "harden_simplify")

                    r = client.post("/loops/lanes/alpha/role-policy", json={"clear": True})
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(r.json()["role_policy"]["clear"])

                    self.assertEqual(
                        client.put("/loops/lanes/alpha/role-policy", json={"preset": "bogus"}).status_code,
                        400,
                    )

                    self.assertEqual(
                        client.post("/loops/bootstrap/preview", json={"repo_path": "/etc"}).status_code,
                        400,
                    )
                    self.assertEqual(
                        client.post("/loops/bootstrap/preview", json={"repo_path": "/code/demo"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/bootstrap", json={"repo_path": "/code/demo"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/idea", json={"lane": "alpha", "title": "My Idea"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/doctor", json={"lane": "alpha"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post(
                            "/loops/spec-decision",
                            json={"lane": "alpha", "spec_file": "x.md", "decision": "approve"},
                        ).status_code,
                        200,
                    )

                    r = client.post(
                        "/discuss",
                        json={
                            "target_key": "card:c_42",
                            "title": "Fix timeout",
                            "message": "Please inspect worker logs",
                            "context": {"card_id": "c_42"},
                        },
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(mirror_evt.wait(timeout=2.0))
                    self.assertEqual(mirror_calls[0][1], "c_42")
                    self.assertEqual(mirror_calls[0][2], "Please inspect worker logs")

                    # POST /decide approval on a proposal ask triggers instant decompose non-blockingly
                    decompose_calls: list[dict] = []
                    fake_repopt.is_proposal_approval_choice = lambda cid, cact=None: str(cid or "").startswith("approve")
                    fake_repopt.has_proposal_spec_path = lambda ctx: bool(
                        isinstance(ctx, dict)
                        and isinstance(ctx.get("metadata"), dict)
                        and ctx["metadata"].get("proposal_path")
                    )
                    fake_repopt.maybe_trigger_proposal_decompose = lambda ctx, *, hermes_home: decompose_calls.append(ctx)

                    fake_aa = SimpleNamespace(
                        AuroraAsksError=RuntimeError,
                        submit_decide=lambda **kw: {
                            "ok": True,
                            "state": "delivered",
                            "ask_id": kw.get("ask_id"),
                            "card_id": kw.get("card_id"),
                            "result": {"ok": True},
                        },
                    )
                    with mock.patch.object(api, "_aurora_asks", return_value=fake_aa):
                        r_dec = client.post(
                            "/decide",
                            json={
                                "askId": "ask-prop-1",
                                "cardId": "card-prop-1",
                                "choiceId": "approve_build",
                                "metadata": {
                                    "proposal_path": "docs/specs/active/foo.md",
                                    "lane": "alpha",
                                },
                            },
                        )
                    self.assertEqual(r_dec.status_code, 200)
                    self.assertEqual(len(decompose_calls), 1)
                    self.assertEqual(decompose_calls[0]["choice_id"], "approve_build")
        finally:
            sys.modules.pop("_test_inbox_plugin_api_loops", None)


    def test_compute_factory_share_splits_hermes_product_and_default(self):
        rb = _load_module("_test_repopt_bridge_factory_share", BRIDGE_PATH)
        try:
            res = rb._compute_factory_share(
                [
                    {"lane": "hermes", "totals": {"active_minutes": 180.0, "runs": 40}},
                    {"lane": "babybear", "totals": {"active_minutes": 240.0, "runs": 50}},
                    {"lane": "coglet", "totals": {"active_minutes": 120.0, "runs": 20}},
                    {"lane": "default", "totals": {"active_minutes": 60.0, "runs": 10}},
                ],
                window="1d",
                window_hours=24,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res["window"], "1d")
            self.assertEqual(res["hermes_pct"], 30.0)
            self.assertEqual(res["product_pct"], 60.0)
            self.assertEqual(res["default_pct"], 10.0)
            self.assertEqual(res["hermes_runs"], 40)
            self.assertEqual(res["product_runs"], 70)
            self.assertIsNone(rb._compute_factory_share([]))
        finally:
            sys.modules.pop("_test_repopt_bridge_factory_share", None)

    def test_loops_and_loop_view_memoize_json_bytes_off_event_loop(self) -> None:
        try:
            import fastapi
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi/httpx not installed in this python interpreter")

        from datetime import datetime, timezone
        api = _load_module("_test_inbox_plugin_api_json_memo", API_PATH)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                home = Path(tmpdir)
                cached_loops = {
                    "available": True,
                    "loops": [{"lane": "alpha", "path": Path("/tmp/alpha"), "at": datetime(2026, 12, 17, tzinfo=timezone.utc)}],
                }
                current_loops = [cached_loops]
                cached_view = {"version": 2, "lane": "alpha", "compact": True, "tags": {"a"}}
                current_view = [cached_view]

                fake_repopt = SimpleNamespace(
                    list_loops_and_repos=lambda h, **kw: current_loops[0],
                    read_loop_view=lambda h, lane, campaign=None, **kw: current_view[0],
                )
                fake_inbox = SimpleNamespace(home=home)
                cs = api._cache_support()

                app = fastapi.FastAPI()
                app.include_router(api.router)

                with (
                    mock.patch.object(api, "_repopt", return_value=fake_repopt),
                    mock.patch.object(api, "_inbox", return_value=fake_inbox),
                    mock.patch.object(api, "_store", return_value=SimpleNamespace()),
                    mock.patch.object(cs.json, "dumps", wraps=cs.json.dumps) as spy_dumps,
                ):
                    client = TestClient(app)
                    r1 = client.get("/loops")
                    self.assertEqual(r1.status_code, 200)
                    self.assertTrue(r1.headers["content-type"].startswith("application/json"))
                    self.assertEqual(r1.json()["loops"][0]["path"], "/tmp/alpha")
                    self.assertEqual(spy_dumps.call_count, 1)

                    # Repeated SWR hit with identical dict object reuses pre-encoded UTF-8 bytes (0 dumps).
                    r2 = client.get("/loops?revalidate=1")
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(r2.content, r1.content)
                    self.assertEqual(spy_dumps.call_count, 1)

                    # Replacing the cached dict object immediately re-encodes and updates the slot.
                    current_loops[0] = {"available": True, "loops": [{"lane": "beta"}]}
                    r3 = client.get("/loops")
                    self.assertEqual(r3.json()["loops"][0]["lane"], "beta")
                    self.assertEqual(spy_dumps.call_count, 2)

                    # /loops/view likewise memoizes by identity and handles non-JSON types (set) via fallback.
                    v1 = client.get("/loops/view?lane=alpha")
                    self.assertEqual(v1.status_code, 200)
                    self.assertEqual(v1.json()["tags"], ["a"])
                    self.assertEqual(spy_dumps.call_count, 3)

                    v2 = client.get("/loops/view?lane=alpha&refresh=1")
                    self.assertEqual(v2.content, v1.content)
                    self.assertEqual(spy_dumps.call_count, 3)

                    # Serialization ValueError (e.g. NaN) must not be mis-mapped to HTTP 400 by _run_loop_op.
                    client_no_raise = TestClient(app, raise_server_exceptions=False)
                    current_loops[0] = {"available": True, "bad": float("nan")}
                    self.assertEqual(client_no_raise.get("/loops").status_code, 500)
        finally:
            sys.modules.pop("_test_inbox_plugin_api_json_memo", None)


if __name__ == "__main__":
    unittest.main()
