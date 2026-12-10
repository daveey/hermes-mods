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

                fake_repopt = SimpleNamespace(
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
                    run_loops_saturate=lambda h, payload: (
                        (_ for _ in ()).throw(KeyError("unknown lane: missing"))
                        if payload.get("lane") == "missing"
                        else (_ for _ in ()).throw(ValueError("invalid lane"))
                        if payload.get("lane") == "../bad"
                        else (_ for _ in ()).throw(RuntimeError("repopt saturate timed out after 45s"))
                        if payload.get("lane") == "timeout"
                        else {"ok": True, "lane": payload.get("lane"), "spawned_count": 1, "spawned_cards": [{"lane": payload.get("lane") or "alpha", "tier": "promote"}]}
                    ),
                    mirror_discuss_comment=_fake_mirror,
                )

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

                    r = client.get("/loops/view?lane=alpha&campaign=c1")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["version"], 2)
                    self.assertEqual(r.json()["campaign_id"], "c1")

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

                    r_sat_all = client.post("/loops/saturate")
                    self.assertEqual(r_sat_all.status_code, 200)
                    self.assertIsNone(r_sat_all.json()["lane"])
                    self.assertEqual(r_sat_all.json()["spawned_count"], 1)

                    r_sat_one = client.post("/loops/saturate", json={"lane": "alpha"})
                    self.assertEqual(r_sat_one.status_code, 200)
                    self.assertEqual(r_sat_one.json()["lane"], "alpha")

                    self.assertEqual(client.post("/loops/saturate", json={"lane": "../bad"}).status_code, 400)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "missing"}).status_code, 404)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "timeout"}).status_code, 503)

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

                    # POST /loops/saturate covers 200 (empty body + lane), 400 invalid payload/lane, 404 unknown lane, and 503 timeout
                    saturate_calls: list[dict] = []

                    def _fake_saturate(home_arg, payload_arg):
                        saturate_calls.append(dict(payload_arg))
                        lane_val = payload_arg.get("lane")
                        if lane_val == "bad/lane":
                            raise ValueError("invalid lane name")
                        if lane_val == "missing":
                            raise KeyError("unknown lane: missing")
                        if lane_val == "timeout":
                            raise RuntimeError("repopt saturate timed out after 45s")
                        return {"ok": True, "lane": lane_val, "spawned_count": 1, "spawned_cards": [{"lane": lane_val or "alpha"}]}

                    fake_repopt.run_loops_saturate = _fake_saturate
                    r_sat_all = client.post("/loops/saturate")
                    self.assertEqual(r_sat_all.status_code, 200)
                    self.assertEqual(r_sat_all.json()["spawned_count"], 1)
                    self.assertEqual(saturate_calls[-1], {})

                    r_sat_lane = client.post("/loops/saturate", json={"lane": "alpha"})
                    self.assertEqual(r_sat_lane.status_code, 200)
                    self.assertEqual(r_sat_lane.json()["lane"], "alpha")

                    self.assertEqual(client.post("/loops/saturate", json=["not-a-dict"]).status_code, 422)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "bad/lane"}).status_code, 400)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "missing"}).status_code, 404)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "timeout"}).status_code, 503)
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


if __name__ == "__main__":
    unittest.main()
