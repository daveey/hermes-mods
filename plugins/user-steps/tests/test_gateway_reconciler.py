"""Regression tests for split-process (always-on dashboard vs gateway run) decision delivery."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ensure_plugins_module(monkeypatch):
    try:
        from hermes_cli import plugins
        return plugins
    except ImportError:
        pkg = types.ModuleType("hermes_cli")
        plugins = types.ModuleType("hermes_cli.plugins")
        plugins._published_gateway_message_injector = None
        pkg.plugins = plugins
        monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
        monkeypatch.setitem(sys.modules, "hermes_cli.plugins", plugins)
        return plugins


def _sample_request(owner: dict):
    return {
        "schemaVersion": 2,
        "owner": dict(owner),
        "requestId": str(uuid.uuid4()),
        "revision": 1,
        "kind": "choice",
        "title": "How should CAOS_CAOSD_GRANT_POLICY be set?",
        "scope": {"markdown": "Select grant policy for dedicated runner pool.", "complete": True, "sourceRefs": []},
        "limits": [{"key": "host", "value": "caosd-prod"}],
        "exclusions": ["production secrets"],
        "outcomes": {"revise": "Revise policy"},
        "choices": [
            {"id": "strict", "label": "Allowlisted images only", "effect": "answer", "recommended": True},
            {"id": "revise", "label": "Revise plan", "effect": "revise"},
        ],
        "aliases": [],
        "state": "open",
    }


def test_gateway_owner_unavailable_is_owner_wait_and_never_burns_attempts_or_dispatch_clock(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_gw_wait_core", "core.py")
    gw = _load("_us_gw_wait_delivery", "gateway_delivery.py")

    st = core.ActionStore(tmp_path / "user-steps" / "actions.sqlite3")
    owner = {"gatewayId": "install:testgw", "profile": "default", "storedSessionId": "local-abc123"}
    created = st.create(owner, _sample_request(owner))
    decided = st.decide(owner, {
        "requestId": created["requestId"],
        "expectedRevision": created["revision"],
        "choiceId": "strict",
        "revisionText": "Allowlisted images only",
        "idempotencyKey": "idem-1",
    })
    oid = decided["operation"]["operationId"]

    class DashboardWithoutGatewayInjector:
        def deliver(self, op):
            raise gw.GatewayDeliveryError("gateway_owner_unavailable")

        def readback(self, op, receipt):
            return False

    # Even across repeated dashboard ticks with max_attempts=2, attempts stay 0,
    # uncertainAttempts stays empty, and dispatchStartedAt is not stamped.
    for _ in range(4):
        res = st.dispatch(owner, oid, DashboardWithoutGatewayInjector(), max_attempts=2, min_retry_interval=15.0)
        op = res["operation"]
        assert op["attempts"] == 0
        assert op["ownerWaits"] >= 1
        assert op.get("uncertainAttempts") == []
        assert "dispatchStartedAt" not in op
        assert op["error"] == core.OWNER_WAIT_ERROR
        assert op["dispatchState"] == "failed"


def test_gateway_reconciler_not_starved_by_dashboard_hint_and_drains_with_default_interval(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_gw_rec_core", "core.py")
    gw = _load("_us_gw_rec_delivery", "gateway_delivery.py")
    reconciler = _load("_us_gw_rec_mod", "gateway_reconciler.py")

    plugins = _ensure_plugins_module(monkeypatch)
    monkeypatch.setattr(plugins, "_published_gateway_message_injector", None)

    # Cold home + no gateway injector: zero files created, zero work done.
    assert reconciler.reconcile_once(core_mod=core) == 0
    assert not (tmp_path / "user-steps" / "actions.sqlite3").exists()

    # Seed state.db with a local-* session and a non-local desktop session.
    state_db = tmp_path / "state.db"
    with sqlite3.connect(state_db) as conn:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, end_reason TEXT, source TEXT)")
        conn.execute("INSERT INTO sessions VALUES ('local-878d08', NULL, 'startup_orphan_reap', 'local')")
        conn.execute("INSERT INTO sessions VALUES ('20261202_desktop', NULL, NULL, 'desktop')")

    monkeypatch.setattr(core, "_state_db", lambda: state_db)
    monkeypatch.setattr(core, "server_owner", lambda sid: {
        "gatewayId": "install:hub",
        "profile": "default",
        "storedSessionId": sid,
    })

    st = core.ActionStore()
    local_owner = core.server_owner("local-878d08")
    desk_owner = core.server_owner("20261202_desktop")

    req_local = st.create(local_owner, _sample_request(local_owner))
    dec_local = st.decide(local_owner, {
        "requestId": req_local["requestId"],
        "expectedRevision": req_local["revision"],
        "choiceId": "strict",
        "revisionText": "Allowlisted images only",
        "idempotencyKey": "idem-local",
    })
    oid_local = dec_local["operation"]["operationId"]

    req_desk = st.create(desk_owner, _sample_request(desk_owner))
    dec_desk = st.decide(desk_owner, {
        "requestId": req_desk["requestId"],
        "expectedRevision": req_desk["revision"],
        "choiceId": "strict",
        "revisionText": "Allowlisted images only",
        "idempotencyKey": "idem-desk",
    })
    oid_desk = dec_desk["operation"]["operationId"]

    # Simulate always_on_dashboard immediate hint_delivery() running FIRST and failing on gateway_owner_unavailable.
    class DashboardWithoutGatewayInjector:
        def deliver(self, op):
            raise gw.GatewayDeliveryError("gateway_owner_unavailable")

        def readback(self, op, receipt):
            return False

    st.reconcile(local_owner, DashboardWithoutGatewayInjector(), max_attempts=240, min_retry_interval=15.0)
    assert st.operation(local_owner, oid_local)["operation"]["dispatchState"] == "failed"

    delivered_ops = []

    class FakeCardsMod:
        class DecisionDelivery:
            def deliver(self, op):
                delivered_ops.append(op["operationId"])
                return {"destination": "owning_runtime", "terminalCancelled": False, "ok": True}

            def readback(self, op, receipt):
                return receipt.get("ok") is True

    class FakeMirrorMod:
        class Mirror:
            def __init__(self, c, s):
                pass

        class Delivery:
            def __init__(self, mirror, inner):
                self._inner = inner

            def deliver(self, op):
                return self._inner.deliver(op)

            def readback(self, op, receipt):
                return self._inner.readback(op, receipt)

    class FakeGatewayMod:
        @staticmethod
        def owns_session(sid):
            return False

    # Still inert while _published_gateway_message_injector is None
    assert reconciler.reconcile_once(
        core_mod=core,
        cards_mod=FakeCardsMod,
        mirror_mod=FakeMirrorMod,
        gateway_mod=FakeGatewayMod,
    ) == 0
    assert delivered_ops == []

    # Publish gateway host -> with DEFAULT min_retry_interval=None (15s), immediately drains local-878d08
    # without being starved by the prior dashboard gateway_owner_unavailable pass!
    monkeypatch.setattr(plugins, "_published_gateway_message_injector", (object(), lambda **kw: True))
    count = reconciler.reconcile_once(
        core_mod=core,
        cards_mod=FakeCardsMod,
        mirror_mod=FakeMirrorMod,
        gateway_mod=FakeGatewayMod,
    )
    assert count == 1
    assert delivered_ops == [oid_local]
    assert st.operation(local_owner, oid_local)["operation"]["dispatchState"] == "delivered"
    assert st.operation(desk_owner, oid_desk)["operation"]["dispatchState"] == "pending"


def test_gateway_reconciler_lifecycle_isolated_module_ownership_and_unload(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_gw_life_core", "core.py")
    reconciler = _load("_us_gw_life_mod", "gateway_reconciler.py")

    unloads_1, unloads_2 = [], []
    h1 = reconciler.start(types.SimpleNamespace(on_unload=unloads_1.append), core_mod=core, interval=0.05, allow_in_tests=True)
    h2 = reconciler.start(types.SimpleNamespace(on_unload=unloads_2.append), core_mod=core, interval=0.05, allow_in_tests=True)
    assert h1 is not None and h2 is not None
    assert h1["owned_modules"] is not h2["owned_modules"]
    assert "_user_steps_gw_kanban_mirror" not in sys.modules

    closed = []
    h1["owned_modules"]["kanban_mirror"] = types.SimpleNamespace(close_pool=lambda: closed.append("h1"))
    h2["owned_modules"]["kanban_mirror"] = types.SimpleNamespace(close_pool=lambda: closed.append("h2"))

    # Unloading h1 closes only h1's private mirror, leaving h2 alive.
    unloads_1[0]()
    assert not h1["thread"].is_alive()
    assert h2["thread"].is_alive()
    assert closed == ["h1"]

    unloads_2[0]()
    assert not h2["thread"].is_alive()
    assert closed == ["h1", "h2"]
