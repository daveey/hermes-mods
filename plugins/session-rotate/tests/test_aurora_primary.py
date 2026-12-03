"""Aurora-primary mode tests for session-rotate: zero sqlite3.connect calls."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("sr_core_aurora_test", ROOT / "core.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_session_rotate_aurora_sessions_and_kanban_zero_sqlite(monkeypatch, tmp_path: Path):
    core = _load_core()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    (tmp_path / "config.yaml").write_text("compression:\n  threshold: 0.2\n", encoding="utf-8")

    def _boom(*_a, **_kw):
        raise AssertionError("sqlite3.connect must not be called under HERMES_AURORA_PRIMARY=1")

    monkeypatch.setattr(sqlite3, "connect", _boom)

    as_mod = types.ModuleType("hermes_cli.aurora_sessions")
    as_mod.is_aurora_primary_enabled = lambda: True  # type: ignore[attr-defined]
    as_mod.get_session = lambda sid, **_kw: {  # type: ignore[attr-defined]
        "id": sid,
        "title": "Aurora rollout",
        "cwd": "/workspace/service",
        "git_branch": "main",
        "git_repo_root": "/workspace/service",
        "model": "claude-opus-5-5",
        "billing_provider": "anthropic",
        "profile_name": "default",
        "_lineage_ids": ["s0", sid],
    }
    as_mod.get_messages = lambda sid, **_kw: {  # type: ignore[attr-defined]
        "session_id": sid,
        "messages": [
            {"role": "user", "content": "Verify rollout health"},
            {
                "role": "assistant",
                "content": "Canary healthy; waiting on t_abcdef0123456789 before full rollout.",
                "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "/workspace/service/deploy.py"}'}}],
            },
        ],
    }

    cards_store = {
        "t_abcdef0123456789": {
            "id": "t_abcdef0123456789",
            "title": "Run canary checks",
            "status": "running",
            "lane": "eng",
            "owning_session_id": "s1",
            "metadata": {"linked_sessions": []},
        }
    }
    updates: list[tuple[str, dict]] = []

    class FakeKanbanClient:
        def __init__(self, **_kw):
            pass

        def list_cards(self, owning_session_id=None, include_terminal=False, limit=50):
            return [
                dict(c)
                for c in cards_store.values()
                if (owning_session_id is None or c.get("owning_session_id") == owning_session_id)
            ]

        def get_card(self, tid: str):
            c = cards_store.get(tid)
            return {"card": dict(c, metadata=dict(c["metadata"]))} if c else {}

        def update_card(self, tid: str, payload: dict):
            updates.append((tid, payload))
            meta = payload.get("metadata") or {}
            if "linked_sessions" in meta:
                cards_store[tid]["metadata"]["linked_sessions"] = list(meta["linked_sessions"])
            return {"ok": True, "card": cards_store[tid]}

    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: True  # type: ignore[attr-defined]
    ak_mod.is_enabled = lambda: True  # type: ignore[attr-defined]
    ak_mod.AuroraKanbanClient = FakeKanbanClient  # type: ignore[attr-defined]
    ak_mod._card_linked_sessions = lambda card: list(  # type: ignore[attr-defined]
        dict.fromkeys(
            ([card["owning_session_id"]] if card.get("owning_session_id") else [])
            + list((card.get("metadata") or {}).get("linked_sessions") or [])
        )
    )
    ak_mod._card_board_slug = lambda card: card.get("lane") or "default"  # type: ignore[attr-defined]

    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_sessions", as_mod, raising=False)
    monkeypatch.setattr(pkg, "aurora_kanban", ak_mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", as_mod)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak_mod)

    staged = core.stage_handoff(
        "s1",
        home=tmp_path,
        llm=lambda _m, _mt: "## Active Goal\nRollout\n\n## Immediate Next Step\nWatch t_abcdef0123456789.",
        prompt_tokens=165_000,
        context_length=1_000_000,
    )
    assert staged["ok"] is True
    assert [c["task_id"] for c in staged["open_cards"]] == ["t_abcdef0123456789"]
    assert "@session:default/s1" in staged["message"]

    linked = core.link_rotated_cards("s_cont", staged["message"], home=tmp_path)
    assert len(linked) == 1 and linked[0]["ok"] is True and linked[0]["task_id"] == "t_abcdef0123456789"
    assert "s_cont" in cards_store["t_abcdef0123456789"]["metadata"]["linked_sessions"]
    assert len(updates) == 1
