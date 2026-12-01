"""Aurora-primary mode tests for follow-through: zero sqlite3.connect calls."""
import importlib.util
import sqlite3
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("ft_core_aurora_test", ROOT / "core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _forbid_sqlite(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("sqlite3.connect must not be called under HERMES_AURORA_PRIMARY=1")
    monkeypatch.setattr(sqlite3, "connect", _boom)


def test_open_followups_reads_aurora_with_zero_sqlite(monkeypatch):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    now = int(time.time())

    as_mod = types.ModuleType("hermes_cli.aurora_sessions")
    as_mod.is_aurora_primary_enabled = lambda: True
    as_mod.get_session = lambda sid, **kw: {
        "id": sid, "session_key": "chat:key1", "parent_session_id": None, "_lineage_ids": [sid],
    }
    as_mod.get_messages = lambda sid, **kw: {"session_id": sid, "messages": [{"id": 1, "role": "user", "content": "hi"}]}
    as_mod.list_admissions = lambda sid, **kw: []

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class SessionClient:
        def get(self, path, *, params, timeout):
            assert 0 < timeout <= core.AURORA_SCAN_SECONDS
            sid = path.split("/")[3]
            if path.endswith("/messages"):
                return Response(as_mod.get_messages(sid, **params))
            if path.endswith("/admissions"):
                return Response({"admissions": as_mod.list_admissions(sid, **params)})
            return Response({"session": as_mod.get_session(sid), "lineage_ids": [sid]})

    as_mod._get_client = lambda: SessionClient()

    card_undelivered = {
        "id": "t_aaaabbbbccccdddd",
        "title": "Mint invite link",
        "status": "done",
        "lane": "default",
        "owning_session_id": "s1",
        "body": "Mint the link. Do NOT send it yourself; the parent session will send it.",
        "result": "Invite link minted but NOT sent.",
        "created_at": now - 600,
        "completed_at": now - 60,
        "metadata": {},
    }
    card_resolved = {
        "id": "t_1111222233334444",
        "title": "Already sent",
        "status": "done",
        "lane": "default",
        "owning_session_id": "s1",
        "body": "Do NOT send it yourself.",
        "result": "Minted but NOT sent.",
        "created_at": now - 600,
        "completed_at": now - 50,
        "metadata": {},
    }

    class FakeKanbanClient:
        def __init__(self, **kw):
            pass

        def list_cards(self, **kw):
            return [card_undelivered, card_resolved]

        def get_card(self, tid):
            if tid == card_undelivered["id"]:
                return {"card": card_undelivered, "runs": [{"id": "r1", "outcome": "completed", "summary": "Minted but NOT sent."}], "comments": []}
            return {"card": card_resolved, "runs": [], "comments": [{"body": "follow-through: SENT via whatsapp"}]}

    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: True
    ak_mod.is_enabled = lambda: True
    ak_mod.AuroraKanbanClient = FakeKanbanClient
    ak_mod._card_linked_sessions = lambda c: [c["owning_session_id"]] if c.get("owning_session_id") else []
    ak_mod._parse_iso_epoch_s = lambda v: int(v) if isinstance(v, (int, float)) else None

    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_sessions", as_mod, raising=False)
    monkeypatch.setattr(pkg, "aurora_kanban", ak_mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", as_mod)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak_mod)

    home = core._hermes_home()
    items = core.open_followups(home, home / "state.db", "s1", now=now)
    assert len(items) == 1
    it = items[0]
    assert it["task_id"] == "t_aaaabbbbccccdddd"
    assert it["undelivered"] is True
    assert it["missed_notice"] is True
    assert it["db"] == "aurora:default"
    assert it["authority"]

    # Queued admission suppresses missed_notice
    as_mod.list_admissions = lambda sid, **kw: [
        {"seq": 42, "payload_json": '{"local_automation_v1": {"kanban_cards": [{"task_id": "t_aaaabbbbccccdddd", "kinds": ["completed"]}]}}'}
    ]
    items2 = core.open_followups(home, home / "state.db", "s1", now=now)
    assert len(items2) == 1 and items2[0]["missed_notice"] is False and items2[0]["queued_admission"] == 42
