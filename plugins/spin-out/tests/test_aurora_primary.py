"""Aurora-primary mode tests for spin-out: zero sqlite3.connect calls."""
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("so_core_aurora_test", ROOT / "core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _forbid_sqlite(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("sqlite3.connect must not be called under HERMES_AURORA_PRIMARY=1")
    monkeypatch.setattr(sqlite3, "connect", _boom)


def test_spin_out_aurora_sessions_and_kanban_zero_sqlite(monkeypatch, tmp_path):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)

    as_mod = types.ModuleType("hermes_cli.aurora_sessions")
    as_mod.is_aurora_primary_enabled = lambda: True
    as_mod.get_session = lambda sid, **kw: {
        "id": sid, "title": "Migration work", "cwd": "/repo", "git_branch": "main",
        "git_repo_root": "/repo", "model": "gpt-5", "profile_name": "default",
        "_lineage_ids": ["s0", sid],
    }
    as_mod.get_messages = lambda sid, **kw: {
        "session_id": sid,
        "messages": [
            {"role": "user", "content": "migrate plugins"},
            {"role": "assistant", "content": "Next steps: write follow-up tests for auth.",
             "tool_calls": [{"function": {"name": "write_file", "arguments": '{"path": "core.py"}'}}]},
        ],
    }

    updated_cards = []
    created_cards = []

    class FakeKanbanClient:
        def __init__(self, **kw):
            pass

        def get_card(self, tid):
            return {
                "card": {
                    "id": tid, "status": "ready", "lane": "eng",
                    "owning_session_id": "s1", "metadata": {"linked_sessions": []},
                }
            }

        def update_card(self, tid, payload):
            updated_cards.append((tid, payload))
            return {"ok": True}

    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: True
    ak_mod.is_enabled = lambda: True
    ak_mod.AuroraKanbanClient = FakeKanbanClient
    ak_mod._card_linked_sessions = lambda card: [card["owning_session_id"]] if card.get("owning_session_id") else []
    ak_mod._card_board_slug = lambda card: card.get("lane") or "default"

    def fake_create(**kw):
        created_cards.append(kw)
        return {"created": True, "card": {"id": "t_1111222233334444"}}

    ak_mod.create_card_from_fields = fake_create

    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_sessions", as_mod, raising=False)
    monkeypatch.setattr(pkg, "aurora_kanban", ak_mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", as_mod)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak_mod)

    # 1. session_info + _lineage_ids + plan
    info = core.session_info("s1")
    assert info["title"] == "Migration work"
    assert core.touched_files(info["messages"]) == ["core.py"]
    assert core._lineage_ids("s1", None) == ["s0", "s1"]
    ledger = tmp_path / "spun.json"
    out = core.plan(
        "s1",
        lambda msgs, mt: '{"tasks": [{"title": "Auth tests", "prompt": "Add tests", "needs_parent": false}]}',
        ledger=ledger,
    )
    assert len(out["tasks"]) == 1 and out["tasks"][0]["title"] == "Auth tests"

    # 2. kanban_cards via Aurora
    kb_res = core.kanban_cards(out["tasks"], "s1", "default", board="eng")
    assert kb_res["board"] == "eng"
    assert kb_res["cards"] == [{"title": "Auth tests", "task_id": "t_1111222233334444"}]
    assert len(created_cards) == 1

    # 3. link_spun_cards via Aurora
    msg = "Drive t_abcdef0123456789 to completion.\n\n---\nSpun out of parent session @session:default/s1 (\"Migration work\")."
    steps = []
    def adopt(tid, board, env):
        steps.append((tid, board, env))
        return {"complete": True, "next_step": "adopt child"}
    linked = core.link_spun_cards("s_child", msg, next_step=adopt, runner=lambda argv: (0, "adopted"))
    assert len(linked) == 1 and linked[0]["ok"] is True and linked[0]["task_id"] == "t_abcdef0123456789"
    assert steps == [("t_abcdef0123456789", "eng", {"HERMES_SESSION_ID": "s_child"})]
    assert not updated_cards
