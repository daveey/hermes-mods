"""Aurora failures stay observable and never fall back to SQLite."""
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TID = "t_abcdef0123456789"
MESSAGE = f"Drive {TID}.\nSpun out of parent session @session:default/parent"


@pytest.fixture
def setup(monkeypatch):
    spec = importlib.util.spec_from_file_location("spin_out_errors", ROOT / "core.py")
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    def forbidden(*a, **kw):
        pytest.fail("Aurora path opened SQLite")
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    # A fresh package prevents a real optional module from being imported.
    pkg = types.ModuleType("hermes_cli")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    for name in ("aurora_sessions", "aurora_kanban"):
        monkeypatch.setitem(sys.modules, f"hermes_cli.{name}", None)
    def install(name, **attrs):
        mod = types.ModuleType(f"hermes_cli.{name}")
        mod.__dict__.update(attrs)
        monkeypatch.setattr(pkg, name, mod, raising=False)
        monkeypatch.setitem(sys.modules, f"hermes_cli.{name}", mod)
        return mod
    return core, install


def fail(*a, **kw):
    raise RuntimeError("service unavailable")


@pytest.mark.parametrize("failure", ["import", "constructor"])
def test_create_setup_failure_is_per_card(setup, failure):
    core, install = setup
    if failure == "constructor":
        install("aurora_kanban", is_primary=lambda: True, AuroraKanbanClient=fail)
    out = core.kanban_cards([{"title": "One"}, {"title": "Two"}], "parent", "default", board="eng")
    assert out["board"] == "eng"
    assert [r["title"] for r in out["cards"]] == ["One", "Two"]
    assert all(r.get("error") and not r.get("task_id") for r in out["cards"])
    assert failure == "import" or "service unavailable" in out["cards"][0]["error"]


def test_create_one_failure_does_not_hide_later_success(setup):
    core, install = setup
    def create(**kw):
        if kw["title"] == "One":
            fail()
        return {"card": {"id": TID}}
    install("aurora_kanban", is_primary=lambda: True,
            AuroraKanbanClient=lambda **kw: object(), create_card_from_fields=create)
    out = core.kanban_cards([{"title": "One"}, {"title": "Two"}], "parent", "default")
    assert "service unavailable" in out["cards"][0]["error"]
    assert out["cards"][1]["task_id"] == TID


@pytest.mark.parametrize("failure", ["import", "session", "messages"])
def test_session_outage_is_not_unknown_and_skips_llm(setup, failure):
    core, install = setup
    if failure != "import":
        install("aurora_sessions", is_aurora_primary_enabled=lambda: True,
                get_session=fail if failure == "session" else lambda sid: {"id": sid},
                get_messages=fail)
    info = core.session_info("parent")
    assert "Aurora session read failed" in info["error"]
    out = core.plan("parent", lambda *a: pytest.fail("LLM called during outage"))
    assert out["tasks"] == [] and out["skipped"] == []
    assert "Aurora session read failed" in out["error"]
    assert out["error"] != "unknown session"


def test_unknown_session_remains_unknown(setup):
    core, install = setup
    install("aurora_sessions", is_aurora_primary_enabled=lambda: True,
            get_session=lambda sid: None, get_messages=lambda *a, **kw: pytest.fail("missing session read messages"))
    assert core.plan("missing", lambda *a: pytest.fail("LLM called"))["error"] == "unknown session"


class Client:
    def __init__(self, **kw):
        pass

    def get_card(self, tid):
        return {"card": {"id": tid, "status": "ready", "lane": "eng", "owning_session_id": "parent"}}

    def update_card(self, *a, **kw):
        pytest.fail("metadata mutation is not a supported adoption receipt")


def install_client(install, cls=Client):
    install("aurora_kanban", is_primary=lambda: True, AuroraKanbanClient=cls,
            _card_linked_sessions=lambda card: [card["owning_session_id"]],
            _card_board_slug=lambda card: "default")


@pytest.mark.parametrize("runner_only", [False, True])
def test_no_adoption_step_fails_without_metadata_or_legacy_lookup(setup, monkeypatch, runner_only):
    core, install = setup
    install_client(install)
    monkeypatch.setattr(core, "_core_next_step", lambda *a: pytest.fail("legacy adoption resolver called"))
    rows = core.link_spun_cards("child", MESSAGE,
                               runner=(lambda argv: pytest.fail("no adoption step to run")) if runner_only else None)
    assert len(rows) == 1 and rows[0]["ok"] is False
    assert "supported Aurora adoption step" in rows[0]["output"]
    assert rows[0]["step"] == ""


@pytest.mark.parametrize("failure", ["import", "constructor", "lookup"])
def test_link_service_failure_is_reported(setup, failure):
    core, install = setup
    if failure != "import":
        class Broken(Client):
            def get_card(self, tid):
                return fail()
        install_client(install, fail if failure == "constructor" else Broken)
    rows = core.link_spun_cards("child", MESSAGE)
    assert len(rows) == 1 and not rows[0]["ok"]
    assert "Aurora" in rows[0]["output"]


@pytest.mark.parametrize("hint,rc,ok", [
    ({"complete": False, "next_step": ""}, 0, False),
    ({"complete": True, "next_step": "adopt example"}, 1, False),
    ({"complete": True, "next_step": "adopt example"}, 0, True),
])
def test_explicit_adoption_step_controls_result(setup, hint, rc, ok):
    core, install = setup
    install_client(install)
    calls = []
    def next_step(tid, board, env):
        assert (tid, board, env) == (TID, "eng", {"HERMES_SESSION_ID": "child"})
        return hint
    def runner(argv):
        calls.append(argv)
        return rc, "adoption result"
    row = core.link_spun_cards("child", MESSAGE, next_step=next_step, runner=runner)[0]
    assert row["ok"] is ok
    assert calls == ([["adopt", "example"]] if hint["complete"] else [])


def test_auto_api_reports_outage_before_using_cached_plan(setup, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    core, install = setup
    spec = importlib.util.spec_from_file_location("spin_out_error_api", ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    monkeypatch.setattr(api, "_core", lambda: core)
    state = {"down": False}
    def get_session(sid):
        if state["down"]:
            fail()
        return {"id": sid}
    install("aurora_sessions", is_aurora_primary_enabled=lambda: True,
            get_session=get_session,
            get_messages=lambda *a, **kw: {"messages": [{"role": "assistant", "content": "Next steps: add tests"}]})
    calls = []
    def llm(*a):
        calls.append(True)
        return '{"tasks": []}'
    app = FastAPI()
    app.include_router(api.create_router(llm=llm, ledger=tmp_path / "ledger.json"))
    with TestClient(app) as client:
        assert client.post("/plan", json={"session_id": "parent", "auto": True}).json()["reply_index"] == 0
        state["down"] = True
        result = client.post("/plan", json={"session_id": "parent", "auto": True}).json()
        assert "Aurora session read failed" in result["error"]
        assert not result.get("cached")
        assert len(calls) == 1
        state["down"] = False
        assert client.post("/plan", json={"session_id": "parent", "auto": True}).json()["cached"] is True
