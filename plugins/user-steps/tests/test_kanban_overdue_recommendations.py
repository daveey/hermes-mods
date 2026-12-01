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
        ("t_phys", "BB-212 drop-in part 5b", "Body", "triage", None, None, "default", "sess-1"),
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
    assert any(c["value"] == "replan" for c in snap["ask"]["choices"])
    assert "needs_david_physically" in snap["overdue"]["reason"] or "David" in snap["ask"]["scope"]


def test_scope_stopped_recommends_replan_not_release(tmp_path, monkeypatch):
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
    assert rec["value"] == "replan"
    assert snap["ask"]["choices"][0]["label"].startswith("A: Replan")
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


def test_two_consecutive_non_converging_stops_recommend_replan_not_release(tmp_path, monkeypatch):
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
    assert rec["value"] == "replan", f"repeated non-converging stops must recommend Replan, got {rec}"
    assert snap["ask"]["choices"][0]["value"] == "replan"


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


def test_replan_choice_delivers_replan_event_and_receipt(tmp_path, monkeypatch):
    from contextlib import contextmanager

    _install_fake_core(monkeypatch, held_ids={"t_scope2"})
    mod = _load_overdue()
    db = _make_db(tmp_path)
    now = int(time.time())
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_scope2", "Looping card", "Body", "triage", None, None, "default", "sess-1"),
    )
    db.execute(
        "INSERT INTO task_events(task_id, kind, payload, run_id, created_at) VALUES (?,?,?,?,?)",
        ("t_scope2", "spend_budget_triaged", json.dumps({"cause": "scope_stopped", "reason": "blocked on design"}), 1, now - 7200),
    )
    db.commit()

    row = dict(db.execute("SELECT * FROM tasks WHERE id='t_scope2'").fetchone())
    mirror_base = _fake_mirror()
    snap = mod.snapshot(mirror_base, db, row, "t_scope2", OWNER, now=now)
    assert snap is not None
    replan_idx = next(i for i, c in enumerate(snap["ask"]["choices"]) if c["value"] == "replan")
    assert replan_idx == 0 and snap["ask"]["choices"][0]["recommended"] is True

    class FakeActionError(Exception):
        def __init__(self, msg, code=409):
            super().__init__(msg)
            self.code = code

    def _receipt(conn, binding, op):
        r = conn.execute(
            "SELECT payload FROM task_events WHERE task_id=? AND kind='user_steps_answer' ORDER BY id DESC LIMIT 1",
            (binding["task"],),
        ).fetchone()
        return json.loads(r[0])["user_steps_projection"] if r else None

    mirror = types.SimpleNamespace(
        core=types.SimpleNamespace(ActionError=FakeActionError),
        _receipt=_receipt,
        _snapshot=lambda conn, task, owner, presentation=False: snap,
    )

    @contextmanager
    def write_txn(conn):
        yield
        conn.commit()

    api = types.SimpleNamespace(
        write_txn=write_txn,
        add_comment=lambda conn, tid, author, body: conn.execute(
            "INSERT INTO task_comments(task_id, author, body, created_at) VALUES (?,?,?,?)",
            (tid, author, body, int(time.time())),
        ),
    )

    binding = {
        "board": "default",
        "task": "t_scope2",
        "snapshot": mod._encoded(snap),
        "request": json.dumps({"choices": [{"id": f"card-{i}"} for i in range(len(snap["ask"]["choices"]))]}),
    }
    op = {
        "operationId": "op-replan-1",
        "owner": OWNER,
        "intent": {"kind": "decide"},
        "decision": {"choiceId": f"card-{replan_idx}"},
    }
    rec = mod.deliver(mirror, api, db, binding, op)
    assert rec["value"] == "replan"
    assert rec["outcome"] == "replan_requested"
    ev = db.execute("SELECT 1 FROM task_events WHERE task_id='t_scope2' AND kind='replan_requested'").fetchone()
    assert ev is not None

