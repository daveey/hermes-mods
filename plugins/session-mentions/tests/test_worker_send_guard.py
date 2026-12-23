"""A Kanban worker must not inject a turn into a human chat.

Two entry paths queue a cross_session send: the tool (handle) and POST /enqueue.
Both refuse a worker → desktop/cli target before any outbox file is written, allow a
worker → worker session, and still allow a non-worker to message a human chat.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sm_guard_plugin", _ROOT / "__init__.py")
sm = importlib.util.module_from_spec(_spec)
sys.modules["sm_guard_plugin"] = sm
_spec.loader.exec_module(sm)  # type: ignore[union-attr]

DESKTOP = "@session:default@macbook/20261027_133954_1b6eae"
CLI = "@session:default/cli-chat"
WORKER = "@session:default@hub/20261028_035724_f6cfc3"


@pytest.fixture(autouse=True)
def _no_live_subscriptions(monkeypatch):
    """Keep route identity independent of the executing host; refusal is read-only."""
    monkeypatch.setattr(sm.rf, "_this_gateway", lambda: "")
    sm.rf._SOURCE_CACHE.clear()
    sm.rf._SOURCE_BREAKER_UNTIL[0] = 0.0


@pytest.fixture
def relay(tmp_path, monkeypatch):
    monkeypatch.setattr(sm.lo, "prepare", lambda *args: None)  # this fixture exercises Desktop
    sent = []
    real_write = sm.rf.atomic_write
    for sub in ("outbox", "claimed", "results"):
        (tmp_path / sub).mkdir()
    monkeypatch.setattr(sm.rf, "root", lambda: tmp_path)
    monkeypatch.setattr(sm, "_sender_info", lambda sid: {"session_id": sid or ""})

    def write(path, data):
        real_write(path, data)
        if Path(path).parent.name == "outbox":
            sent.append(data)
            real_write(tmp_path / "results" / f"{data['id']}.json", {"ok": True, "echo": data["args"]})

    monkeypatch.setattr(sm.rf, "atomic_write", write)
    return sent


def _sources(mapping):
    def lookup(target):
        sid = sm.rf.session_id_of(target)
        return mapping.get(sid, mapping.get(target))
    return lookup


@pytest.mark.parametrize("source", ["desktop", "cli", None])
@pytest.mark.parametrize("legacy", [None, "", "  "])
def test_aurora_worker_refused_before_local_owner_or_outbox(monkeypatch, source, legacy):
    # Empty/blank legacy identity must not mask the canonical Aurora card.
    if legacy is not None:
        monkeypatch.setenv("HERMES_KANBAN_TASK", legacy)
    monkeypatch.setenv("HERMES_CONTROL_PLANE_CARD_ID", "t_aurora_fixture")
    monkeypatch.setattr(sm.rf, "session_source", lambda _t: source)
    monkeypatch.setattr(sm.lo, "prepare", lambda *a: pytest.fail("worker reached owner discovery"))
    monkeypatch.setattr(sm.rf, "root", lambda: pytest.fail("worker reached relay storage"))
    out = json.loads(sm.handle({"action": "send", "target": CLI, "message": "not admitted"}))
    assert out["ok"] is False
    assert "cannot send into a human chat" in out["error"]
    assert "t_aurora_fixture" in out["error"]


@pytest.mark.parametrize("legacy", [None, "", "  "])
def test_aurora_worker_sender_identity_is_propagated(monkeypatch, legacy):
    if legacy is not None:
        monkeypatch.setenv("HERMES_KANBAN_TASK", legacy)
    monkeypatch.setenv("HERMES_CONTROL_PLANE_CARD_ID", "t_aurora_fixture")
    assert sm._sender_info(None)["kanban_task"] == "t_aurora_fixture"


def test_nonempty_legacy_identity_retains_precedence(monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", " t_legacy ")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_CARD_ID", " t_aurora ")
    assert sm.rf.worker_task_from_env() == "t_legacy"


def test_tool_worker_to_user_chat_is_refused(relay, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_fixture")
    monkeypatch.setattr(sm.rf, "session_source", _sources({"20261027_133954_1b6eae": "desktop", "cli-chat": "cli"}))
    for target, source in ((DESKTOP, "desktop"), (CLI, "cli")):
        out = json.loads(sm.handle({"action": "send", "target": target, "message": "run this check"}))
        assert out["ok"] is False, out
        err = out["error"]
        assert "HERMES_KANBAN_TASK=t_fixture" in err
        assert f"source={source}" in err
        assert "hermes-hub create-task" in err
        assert "kanban_create" in err
        assert "kanban_block" in err and "blocker_id" in err
        assert "hermes-desktop-gateway-unavailable" in err
    assert relay == []


@pytest.mark.parametrize("identity", ["HERMES_KANBAN_TASK", "HERMES_CONTROL_PLANE_CARD_ID"])
def test_tool_worker_to_worker_session_is_allowed(relay, monkeypatch, identity):
    monkeypatch.setenv(identity, "t_fixture")
    monkeypatch.setattr(sm.rf, "session_source", _sources({"20261028_035724_f6cfc3": "kanban"}))
    out = json.loads(sm.handle({"action": "send", "target": WORKER, "message": "handoff"}))
    assert out["ok"] is True, out
    assert relay[-1]["args"]["target"] == WORKER
    assert relay[-1]["args"]["message"] == "handoff"


def test_tool_nonworker_to_user_chat_is_allowed(relay, monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.setattr(sm.rf, "session_source", _sources({"20261027_133954_1b6eae": "desktop"}))
    out = json.loads(sm.handle({"action": "send", "target": DESKTOP, "message": "from a chat"}))
    assert out["ok"] is True, out
    assert relay[-1]["args"]["message"] == "from a chat"


def test_tool_worker_unknown_target_fails_closed(relay, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_fixture")
    monkeypatch.setattr(sm.rf, "session_source", lambda _t: None)
    out = json.loads(sm.handle({"action": "send", "target": DESKTOP, "message": "maybe a chat"}))
    assert out["ok"] is False
    assert "could not be confirmed" in out["error"]
    assert relay == []


def _sessions(path: Path, rows: dict) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT)")
    con.executemany("INSERT INTO sessions (id, source) VALUES (?, ?)", list(rows.items()))
    con.commit()
    con.close()


def _replica(path: Path, gw: str, sid: str, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE replica (gw TEXT, coll TEXT, key TEXT, data TEXT)")
    con.execute(
        "INSERT INTO replica (gw, coll, key, data) VALUES (?, 'sessions', ?, ?)",
        (gw, f"default/{sid}", json.dumps({"source": source, "id": sid})),
    )
    con.commit()
    con.close()


def test_session_source_ignores_local_db_and_replica(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    _sessions(home / 'state.db', {'local-worker': 'kanban'})
    hub = tmp_path / 'hub.db'
    _replica(hub, 'macbook', 'remote-desk', 'desktop')
    monkeypatch.setattr(sm.rf, '_hermes_home', lambda: home)
    monkeypatch.setattr(sm.rf, 'replica_db', lambda: hub)
    _cp_sources(monkeypatch, {'local-worker': 'desktop', 'remote-desk': 'kanban'})
    assert sm.rf.session_source('@session:default/local-worker') == 'desktop'
    assert sm.rf.session_source('@session:default@macbook/remote-desk') == 'kanban'
    assert sm.rf.session_source('@session:default@macbook/missing') is None


def _cp_sources(monkeypatch, sources):
    import types
    try:
        import hermes_cli as pkg
    except ImportError:
        pkg = types.ModuleType('hermes_cli')
    sessions = types.ModuleType('hermes_cli.aurora_sessions')
    sessions.get_session = lambda sid, **kw: {'id': sid, 'source': sources[sid]} if sid in sources else None
    monkeypatch.setattr(pkg, 'aurora_sessions', sessions, raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli', pkg)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', sessions)


def _api(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import types
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    home = tmp_path / "hermes"
    home.mkdir()
    _sessions(home / "state.db", {"desk": "desktop", "worker-sess": "kanban", "cli-chat": "cli"})
    # Patch the real module when core is importable: a one-attribute stub in sys.modules made the
    # dashboard's first `hermes_cli.kanban_db` import fail mid-way, caching a half-built
    # kanban_db_connect (no `_kb`) that broke test_worker_send_subscribe later in the same run.
    try:
        import hermes_constants
    except ImportError:
        monkeypatch.setitem(sys.modules, "hermes_constants", types.SimpleNamespace(get_hermes_home=lambda: home))
    else:
        monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: home)
    monkeypatch.delitem(sys.modules, "_session_mentions_relay_files", raising=False)
    spec = importlib.util.spec_from_file_location("sm_guard_api", _ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)  # type: ignore[union-attr]
    _cp_sources(monkeypatch, {"desk": "desktop", "worker-sess": "kanban", "cli-chat": "cli"})
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), home


def _post(client, rid, target, *, task=""):
    sender = {"kanban_task": task} if task else {}
    return client.post("/enqueue", json={
        "request": {
            "id": rid,
            "action": "send",
            "args": {"target": target, "message": "check"},
            "sender": sender,
        }
    })


def test_rest_worker_to_user_chat_is_refused(tmp_path, monkeypatch):
    client, home = _api(tmp_path, monkeypatch)
    for rid, target, source in (("w-desk", "@session:default/desk", "desktop"), ("w-cli", "@session:default/cli-chat", "cli")):
        res = _post(client, rid, target, task="t_fixture")
        body = res.json()
        assert body["ok"] is False, body
        assert f"source={source}" in body["error"]
        assert "kanban_block" in body["error"] and "blocker_id" in body["error"]
        assert "hermes-hub create-task" in body["error"]
    assert not list((home / "session_mentions" / "outbox").glob("*.json"))


def test_rest_worker_to_worker_session_is_allowed(tmp_path, monkeypatch):
    client, home = _api(tmp_path, monkeypatch)
    body = _post(client, "w-ok", "@session:default/worker-sess", task="t_fixture").json()
    assert body["ok"] is True, body
    assert (home / "session_mentions" / "outbox" / "w-ok.json").is_file()


def test_rest_nonworker_to_user_chat_is_allowed(tmp_path, monkeypatch):
    client, home = _api(tmp_path, monkeypatch)
    body = _post(client, "human", "@session:default/desk").json()
    assert body["ok"] is True, body
    assert (home / "session_mentions" / "outbox" / "human.json").is_file()


def test_session_source_is_bounded_when_control_plane_stalls(monkeypatch):
    """A CP restart must not hold POST /enqueue for the CP client's whole retry budget."""
    import threading
    import time
    import types

    release = threading.Event()

    def slow_get(sid, **kw):
        release.wait(10)
        return {"id": sid, "source": "kanban"}

    sessions = types.ModuleType("hermes_cli.aurora_sessions")
    sessions.get_session = slow_get
    pkg = types.ModuleType("hermes_cli")
    pkg.aurora_sessions = sessions
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", sessions)
    monkeypatch.setattr(sm.rf, "SESSION_SOURCE_TIMEOUT_S", 0.2)
    sm.rf._SOURCE_CACHE.clear()
    started = time.monotonic()
    try:
        assert sm.rf.session_source("@session:default/stalled") is None
        assert time.monotonic() - started < 2
        # Unconfirmed source still fails closed for a worker.
        assert "could not be confirmed" in sm.rf.worker_send_refusal(
            "@session:default/stalled", kanban_task="t_fixture")
    finally:
        release.set()


def test_session_source_confirmed_answer_is_cached(monkeypatch):
    calls = []
    _cp_sources(monkeypatch, {"sess-a": "kanban"})
    import hermes_cli.aurora_sessions as sessions
    real = sessions.get_session
    sessions.get_session = lambda sid, **kw: (calls.append(sid), real(sid, **kw))[1]
    sm.rf._SOURCE_CACHE.clear()
    assert sm.rf.session_source("@session:default/sess-a") == "kanban"
    assert sm.rf.session_source("@session:default/sess-a") == "kanban"
    assert calls == ["sess-a"]


def test_rest_enqueue_pays_the_source_lookup_once(tmp_path, monkeypatch):
    """POST /enqueue ran the bounded CP lookup in the route and again in rf.enqueue: an unconfirmed
    (stalled CP) answer is never cached, so each worker send paid up to 2 x SESSION_SOURCE_TIMEOUT_S."""
    client, home = _api(tmp_path, monkeypatch)
    calls = []
    import sys as _sys
    sessions = _sys.modules["hermes_cli.aurora_sessions"]
    sessions.get_session = lambda sid, **kw: (calls.append(sid), None)[1]  # CP cannot confirm
    sm.rf._SOURCE_CACHE.clear()
    body = _post(client, "w-unconfirmed", "@session:default/worker-sess", task="t_fixture").json()
    assert body["ok"] is False and "could not be confirmed" in body["error"]
    assert len(calls) == 1, calls
    # Non-worker send and a confirmed worker send still enqueue (and the latter looks up once).
    calls.clear()
    sessions.get_session = lambda sid, **kw: (calls.append(sid), {"id": sid, "source": "kanban"})[1]
    sm.rf._SOURCE_CACHE.clear()
    assert _post(client, "w-ok2", "@session:default/worker-sess", task="t_fixture").json()["ok"] is True
    assert len(calls) == 1, calls


def test_enqueue_without_route_check_still_refuses_worker_to_human(tmp_path, monkeypatch):
    """Direct callers (courier forwarding) keep the in-enqueue guard; only send_checked=True skips it."""
    _cp_sources(monkeypatch, {"desk": "desktop"})
    sm.rf._SOURCE_CACHE.clear()
    for sub in ("outbox", "claimed", "results"):
        (tmp_path / sub).mkdir()
    req = {"id": "fwd-h", "action": "send", "sender": {"kanban_task": "t_fixture"},
           "args": {"target": "@session:default/desk", "message": "x"}}
    assert sm.rf.enqueue(req, tmp_path) is False
    assert sm.rf.enqueue(req, tmp_path, send_checked=True) is True


def test_stalled_cp_pays_the_timeout_once_not_per_send(monkeypatch):
    """After one lookup times out the breaker fails later sends closed at once, so a CP stall cannot
    queue N x SESSION_SOURCE_TIMEOUT_S of POST /enqueue behind the 4-thread API executor."""
    import threading
    import time
    import types
    release = threading.Event()
    calls = []

    def slow_get(sid, **kw):
        calls.append(sid)
        release.wait(10)
        return {"id": sid, "source": "kanban"}

    sessions = types.ModuleType("hermes_cli.aurora_sessions")
    sessions.get_session = slow_get
    pkg = types.ModuleType("hermes_cli")
    pkg.aurora_sessions = sessions
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", sessions)
    monkeypatch.setattr(sm.rf, "SESSION_SOURCE_TIMEOUT_S", 0.2)
    sm.rf._SOURCE_CACHE.clear()
    sm.rf._SOURCE_BREAKER_UNTIL[0] = 0.0
    try:
        assert sm.rf.session_source("@session:default/a") is None
        started = time.monotonic()
        for sid in "bcde":
            assert "could not be confirmed" in sm.rf.worker_send_refusal(
                f"@session:default/{sid}", kanban_task="t_fixture")
        assert time.monotonic() - started < 0.15
        assert calls == ["a"]
        # Breaker closes again: a recovered CP is consulted and its answer cached.
        sm.rf._SOURCE_BREAKER_UNTIL[0] = 0.0
        release.set()
        assert sm.rf.session_source("@session:default/f") == "kanban"
    finally:
        release.set()
        sm.rf._SOURCE_BREAKER_UNTIL[0] = 0.0
