"""Unit tests (RED -> GREEN) proving overdue-triage prompts never blindly recommend Release
on needs_david_physically, scope_stopped, provider_safety_refusal, or >=2 non-converging stops."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_overdue():
    spec = importlib.util.spec_from_file_location("test_kanban_overdue_mod", ROOT / "kanban_overdue.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_db(tmp_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(tmp_path / "kanban.db")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, "
        "block_kind TEXT, human_request TEXT, assignee TEXT, session_id TEXT)"
    )
    db.execute(
        "CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, "
        "kind TEXT, payload TEXT, run_id INTEGER, created_at INTEGER)"
    )
    db.execute(
        "CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, "
        "author TEXT, body TEXT, created_at INTEGER)"
    )
    db.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    db.commit()
    return db


def _fake_attention():
    ns = types.SimpleNamespace()
    ns.PARK_ACK = "triage_park_acknowledged"
    ns.PARK_QUIET_S = 86400
    ns.LIFECYCLE_KINDS = (
        "decision_retained",
        "spend_budget_triaged",
        "scope_stopped",
        "blocked",
        "gave_up",
        "safety_refused",
    )
    ns.ATTENTION_KINDS = ns.LIFECYCLE_KINDS + (ns.PARK_ACK,)
    ns.quiet_until = lambda *a, **kw: None
    ns.landing = lambda kind, payload: kind if kind in ns.LIFECYCLE_KINDS else None
    ns.annotate = lambda c, rows: [
        dict(r, triage_entered_at=int(time.time()) - 7200) for r in rows
    ]
    ns.overdue = lambda row, now=None: True
    return ns


def _install_fake_core(monkeypatch, *, restricted_ids=(), held_ids=()):
    att = _fake_attention()
    refusal = types.ModuleType("hermes_cli.kanban_refusal_receipt")
    refusal.restricted = lambda c, tid: tid in restricted_ids
    release = types.ModuleType("hermes_cli.kanban_release")
    release.held = lambda c, tid: tid if tid in held_ids else None
    release.default_runs = lambda: 10
    triage = types.ModuleType("hermes_cli.kanban_triage_attention")
    for k, v in att.__dict__.items():
        setattr(triage, k, v)
    pkg = types.ModuleType("hermes_cli")
    pkg.__path__ = []
    pkg.kanban_triage_attention = triage
    pkg.kanban_refusal_receipt = refusal
    pkg.kanban_release = release
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_triage_attention", triage)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_refusal_receipt", refusal)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_release", release)


def _fake_mirror():
    return types.SimpleNamespace(
        _ask_session=lambda c, row, task, owner: owner["storedSessionId"],
        session_exists=lambda sid: True,
        tip=lambda sid: sid,
        remote=types.SimpleNamespace(gateway=lambda: "hub"),
    )


OWNER = {"gatewayId": "hub", "profile": "default", "storedSessionId": "sess-1"}


def _recommended_choice(ask: dict) -> dict:
    recs = [c for c in ask["choices"] if c.get("recommended") is True]
    assert len(recs) == 1, f"expected exactly 1 recommended choice, got {ask['choices']}"
    return recs[0]


def test_needs_david_physically_never_recommends_release(tmp_path, monkeypatch):
    _install_fake_core(monkeypatch, held_ids={"t_phys"})
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_phys", "Example task", "Body", "triage", None, None, "default", "sess-1"),
    )
    db.execute(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        (
            "t_phys",
            "decision_retained",
            json.dumps({
                "disposition": {
                    "reason": "scope_stopped",
                    "stop_on": "needs_david_physically",
                    "summary": "[stop_on=needs_david_physically] Requires David to plug in iPhone and tap Trust",
                },
                "episode_uid": "ep-1",
            }),
            1,
            now - 7200,
        ),
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_phys'").fetchone())
    snap = mod.snapshot(_fake_mirror(), db, row, "t_phys", OWNER, now=now)
    assert snap is not None
    rec = _recommended_choice(snap["ask"])
    assert rec["value"] != "release", f"needs_david_physically must NOT recommend Release: {snap['ask']}"
    assert rec["value"] == "keep_parked"
    assert snap["ask"]["choices"][0]["value"] == "keep_parked"
    assert all(c["value"] != "replan" for c in snap["ask"]["choices"])
    assert "needs_david_physically" in snap["overdue"]["reason"] or "David" in snap["ask"]["scope"]


def test_scope_stopped_keeps_parked_pending_supported_replan(tmp_path, monkeypatch):
    _install_fake_core(monkeypatch, held_ids={"t_scope"})
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_scope", "Refactor sync engine", "Body", "triage", None, None, "default", "sess-1"),
    )
    db.execute(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        (
            "t_scope",
            "spend_budget_triaged",
            json.dumps({"cause": "scope_stopped", "reason": "approach needs redesign"}),
            1,
            now - 7200,
        ),
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_scope'").fetchone())
    snap = mod.snapshot(_fake_mirror(), db, row, "t_scope", OWNER, now=now)
    assert snap is not None
    rec = _recommended_choice(snap["ask"])
    assert rec["value"] == "keep_parked"
    assert all(c["value"] != "replan" for c in snap["ask"]["choices"])
    assert "replan" in snap["ask"]["scope"].lower()
    assert all(not (c["value"] == "release" and c.get("recommended")) for c in snap["ask"]["choices"])


def test_provider_safety_refusal_never_recommends_release(tmp_path, monkeypatch):
    _install_fake_core(monkeypatch, restricted_ids=set(), held_ids={"t_safe"})
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_safe", "Safety refused card", "Body", "triage", None, None, "default", "sess-1"),
    )
    db.execute(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        (
            "t_safe",
            "spend_budget_triaged",
            json.dumps({"cause": "provider_safety_refusal", "reason": "provider refused request"}),
            1,
            now - 7200,
        ),
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_safe'").fetchone())
    snap = mod.snapshot(_fake_mirror(), db, row, "t_safe", OWNER, now=now)
    assert snap is not None
    assert all(c["value"] != "release" for c in snap["ask"]["choices"])
    rec = _recommended_choice(snap["ask"])
    assert rec["value"] == "keep_parked"


def test_two_consecutive_non_converging_stops_keep_parked_not_release(tmp_path, monkeypatch):
    _install_fake_core(monkeypatch, held_ids={"t_loop"})
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_loop", "Flaky loop card", "Body", "triage", None, None, "default", "sess-1"),
    )
    db.executemany(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        [
            ("t_loop", "spend_budget_triaged", json.dumps({"reason": "budget reached run 1"}), 1, now - 14400),
            ("t_loop", "spend_budget_triaged", json.dumps({"reason": "budget reached run 2"}), 2, now - 7200),
        ],
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_loop'").fetchone())
    snap = mod.snapshot(_fake_mirror(), db, row, "t_loop", OWNER, now=now)
    assert snap is not None
    rec = _recommended_choice(snap["ask"])
    assert rec["value"] == "keep_parked"
    assert all(c["value"] != "replan" for c in snap["ask"]["choices"])


def test_genuine_first_time_ordinary_park_still_recommends_release(tmp_path, monkeypatch):
    _install_fake_core(monkeypatch, held_ids=set())
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_ok", "Normal lane gate card", "Body", "triage", "lane_gate", None, "default", "sess-1"),
    )
    db.execute(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        ("t_ok", "blocked", json.dumps({"status": "triage", "reason": "lane admission pending"}), 1, now - 7200),
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_ok'").fetchone())
    snap = mod.snapshot(_fake_mirror(), db, row, "t_ok", OWNER, now=now)
    assert snap is not None
    rec = _recommended_choice(snap["ask"])
    assert rec["value"] == "release"
    assert snap["ask"]["choices"][0]["label"] == "A: Release (recommended)"


@pytest.mark.parametrize("failure", ["healthy", "create", "link", "import"])
def test_stale_replan_binding_is_rejected_before_effects(tmp_path, monkeypatch, failure):
    """Even a frozen pre-upgrade Replan choice cannot create an orphan or receipt."""
    _install_fake_core(monkeypatch)
    mod = _load_overdue()
    db = _make_db(tmp_path)
    db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
               ("t_stale", "Example task", "Body", "triage", None, None, "default", "sess-1"))
    db.commit()
    calls = []
    kb = types.ModuleType("hermes_cli.kanban_db")
    kb.get_task = lambda *a: types.SimpleNamespace(title="Example task", assignee="default", session_id="sess-1")

    def create(conn, **kwargs):
        calls.append("create")
        if failure == "create":
            raise RuntimeError("injected create failure")
        conn.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                     ("t_orphan", "Replan", "Body", "ready", None, None, "default", "sess-1"))
        return "t_orphan"

    def link(conn, parent, child):
        calls.append("link")
        if failure == "link":
            raise RuntimeError("injected link failure")
        conn.execute("INSERT INTO task_links VALUES (?,?)", (parent, child))

    kb.create_task, kb.link_tasks = create, link
    if failure != "import":
        monkeypatch.setitem(sys.modules, "hermes_cli.kanban_db", kb)
        monkeypatch.setattr(sys.modules["hermes_cli"], "kanban_db", kb, raising=False)
    else:
        monkeypatch.delitem(sys.modules, "hermes_cli.kanban_db", raising=False)

    class ActionError(Exception):
        def __init__(self, message, code=409):
            super().__init__(message)
            self.code = code

    snap = dict(title="Example task", overdue={"route": "release", "reason": "scope stopped"},
                ask={"choices": [{"value": "replan"}]})
    binding = dict(board="default", task="t_stale", snapshot=mod._encoded(snap),
                   request=json.dumps({"choices": [{"id": "card-0"}]}))
    op = dict(operationId="stale-replan", owner=OWNER, intent={}, decision={"choiceId": "card-0"})
    from contextlib import contextmanager

    @contextmanager
    def write_txn(conn):
        with conn:
            yield

    api = types.SimpleNamespace(write_txn=write_txn, add_comment=lambda conn, *args: None)
    mirror = types.SimpleNamespace(core=types.SimpleNamespace(ActionError=ActionError),
                                   _receipt=lambda *a: None, _snapshot=lambda *a, **kw: snap)
    before = list(db.iterdump())
    with pytest.raises(ActionError) as err:
        mod.deliver(mirror, api, db, binding, op)
    assert err.value.code == 409
    assert calls == []
    assert list(db.iterdump()) == before  # no child, link, status, comment, event or receipt
