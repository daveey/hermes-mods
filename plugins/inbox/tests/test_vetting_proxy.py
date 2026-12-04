"""Unit tests for /vetting/* Aurora CP passthrough routes in plugins/inbox/dashboard/plugin_api.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1]


class _FakeAuroraError(RuntimeError):
    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status


@pytest.fixture
def vetting_api(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location("_inbox_vetting_proxy_test", HERE / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    calls: list[tuple] = []
    changed_calls: list[int] = []
    state = {"configured": True, "response": None, "error": None}

    class _FakeClient:
        def _request(self, method: str, path: str, *, query=None, body=None):
            calls.append((method, path, query, body))
            if state["error"] is not None:
                raise state["error"]
            return state["response"]

    fake_aa = SimpleNamespace(
        AuroraAsksError=_FakeAuroraError,
        is_configured=lambda home=None: state["configured"],
        default_client=lambda home=None: _FakeClient(),
    )

    monkeypatch.setattr(api, "_aurora_asks", lambda: fake_aa)
    monkeypatch.setattr(api, "_inbox", lambda profile=None: SimpleNamespace(home=tmp_path))

    async def _fake_changed():
        changed_calls.append(1)

    monkeypatch.setattr(api, "_changed", _fake_changed)

    app = fastapi.FastAPI()
    app.include_router(api.router)
    return TestClient(app), calls, changed_calls, state


def test_vetting_summary_passthrough(vetting_api):
    client, calls, _, state = vetting_api
    state["response"] = {"range": "6h", "auto_resolved_per_min": 0.42, "health": "healthy"}
    r = client.get("/vetting/summary?range=6h")
    assert r.status_code == 200
    assert r.json()["auto_resolved_per_min"] == 0.42
    assert calls == [("GET", "/v1/vetting/summary", {"range": "6h"}, None)]


def test_vetting_history_passthrough_with_filters(vetting_api):
    client, calls, _, state = vetting_api
    state["response"] = {"items": [{"run_id": "r1", "card_id": "c_1"}], "completed_passes": 1}
    r = client.get("/vetting/history?filter=reapproved&card_id=c_1&limit=25&include_failed=false")
    assert r.status_code == 200
    assert r.json()["items"][0]["run_id"] == "r1"
    assert r.json()["completed_passes"] == 1
    assert calls == [(
        "GET",
        "/v1/vetting/history",
        {"limit": 25, "filter": "reapproved", "card_id": "c_1", "include_failed": "false"},
        None,
    )]


def test_vetting_feedback_agree_and_disagree_with_recall(vetting_api):
    client, calls, changed_calls, state = vetting_api
    state["response"] = {"ok": True, "run_id": "run-1", "verdict": "agree", "recall_to_inbox": False}
    r1 = client.post("/vetting/run-1/feedback", json={"verdict": "agree"})
    assert r1.status_code == 200
    assert calls[-1] == ("POST", "/v1/vetting/run-1/feedback", None, {"verdict": "agree", "actor": "human:desktop"})
    assert changed_calls == []

    state["response"] = {"ok": True, "run_id": "run-2", "verdict": "disagree", "note": "check prod", "recall_to_inbox": True}
    r2 = client.post(
        "/vetting/run-2/feedback",
        json={"verdict": "disagree", "note": "check prod", "recall_to_inbox": True},
    )
    assert r2.status_code == 200
    assert calls[-1] == (
        "POST",
        "/v1/vetting/run-2/feedback",
        None,
        {"verdict": "disagree", "actor": "human:desktop", "note": "check prod", "recall_to_inbox": True},
    )
    assert len(changed_calls) == 1  # recall_to_inbox notifies Desktop inbox


def test_vetting_proxy_never_swallows_errors(vetting_api):
    client, _, _, state = vetting_api

    # Invalid verdict -> 400
    assert client.post("/vetting/run-1/feedback", json={"verdict": "maybe"}).status_code == 400

    # Upstream 404 -> forwarded as 404
    state["error"] = _FakeAuroraError(404, "run not found")
    assert client.post("/vetting/run-missing/feedback", json={"verdict": "agree"}).status_code == 404

    # Upstream 500 -> mapped to 502
    state["error"] = _FakeAuroraError(500, "db down")
    assert client.get("/vetting/summary").status_code == 502

    # Aurora unconfigured -> 503
    state["error"] = None
    state["configured"] = False
    assert client.get("/vetting/history").status_code == 503
