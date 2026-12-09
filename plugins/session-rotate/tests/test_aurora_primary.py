"""Aurora-primary mode tests for session-rotate: zero sqlite3.connect calls, owning_session_id rebind vs shared preservation."""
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


def test_session_rotate_aurora_transfers_owned_cards_and_preserves_shared_owner(monkeypatch, tmp_path: Path):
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
                "content": "Canary healthy; waiting on t_abcdef0123456789 and t_1111222233334444.",
                "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "/workspace/service/deploy.py"}'}}],
            },
        ],
    }

    cards_store = {
        # Card 1: directly owned by parent chat s1 -> owning_session_id MUST rebind to s_cont
        "t_abcdef0123456789": {
            "id": "t_abcdef0123456789",
            "title": "Run canary checks",
            "status": "running",
            "lane": "eng",
            "owning_session_id": "s1",
            "metadata": {"linked_sessions": [], "workspace_path": "/workspace/service"},
        },
        # Card 2: owned by project_inbox_eng, with s1 only in linked_sessions -> MUST preserve owning_session_id!
        "t_1111222233334444": {
            "id": "t_1111222233334444",
            "title": "Shared inbox upkeep",
            "status": "ready",
            "lane": "eng",
            "owning_session_id": "project_inbox_eng",
            "metadata": {"linked_sessions": ["s1"]},
        },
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
            if "owning_session_id" in payload:
                cards_store[tid]["owning_session_id"] = payload["owning_session_id"]
            meta = payload.get("metadata") or {}
            if "linked_sessions" in meta:
                cards_store[tid]["metadata"]["linked_sessions"] = list(meta["linked_sessions"])
            return {"ok": True, "card": cards_store[tid]}

    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: True  # type: ignore[attr-defined]
    ak_mod.is_enabled = lambda: True  # type: ignore[attr-defined]
    ak_mod.AuroraKanbanClient = FakeKanbanClient  # type: ignore[attr-defined]
    ak_mod._cached_open_cards = lambda _cli: [dict(c) for c in cards_store.values()]  # type: ignore[attr-defined]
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
    assert {c["task_id"] for c in staged["open_cards"]} == {"t_abcdef0123456789", "t_1111222233334444"}

    # Synthetic 64-hex local IDs are refused cleanly
    syn_id = "local-" + ("a" * 64)
    refused = core.link_rotated_cards(syn_id, staged["message"], home=tmp_path)
    assert all(not r["ok"] for r in refused)
    assert updates == []

    # Real continuation session: rebinds owning_session_id on owned card, preserves project_inbox_eng on shared card
    linked = core.link_rotated_cards("s_cont", staged["message"], home=tmp_path)
    by_id = {r["task_id"]: r for r in linked}
    assert by_id["t_abcdef0123456789"]["ok"] is True and by_id["t_abcdef0123456789"]["mode"] == "owner"
    assert cards_store["t_abcdef0123456789"]["owning_session_id"] == "s_cont"
    assert cards_store["t_abcdef0123456789"]["metadata"]["workspace_path"] == "/workspace/service"

    assert by_id["t_1111222233334444"]["ok"] is True and by_id["t_1111222233334444"]["mode"] == "subscriber"
    assert cards_store["t_1111222233334444"]["owning_session_id"] == "project_inbox_eng"
    assert "s_cont" in cards_store["t_1111222233334444"]["metadata"]["linked_sessions"]


def test_aurora_cp_env_fallback_when_cli_modules_imported_without_env(monkeypatch, tmp_path: Path):
    """When hermes_cli.aurora_sessions/aurora_kanban are importable in a process that has not sourced
    aurora-cp.env into os.environ, session-rotate must fall through to <home>/aurora-cp.env via aurora_cp.py."""
    core = _load_core()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    monkeypatch.delenv("HERMES_AURORA_SESSIONS", raising=False)
    monkeypatch.delenv("HERMES_AURORA_KANBAN", raising=False)
    (tmp_path / "config.yaml").write_text("compression:\n  threshold: 0.2\n", encoding="utf-8")
    (tmp_path / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\n"
        "HERMES_AURORA_SESSIONS=1\n"
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:18780\n"
        "HERMES_AURORA_CP_TOKEN=test-token\n",
        encoding="utf-8",
    )

    as_mod = types.ModuleType("hermes_cli.aurora_sessions")
    as_mod.is_aurora_primary_enabled = lambda: False  # type: ignore[attr-defined]
    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: False  # type: ignore[attr-defined]
    ak_mod.is_enabled = lambda: False  # type: ignore[attr-defined]

    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_sessions", as_mod, raising=False)
    monkeypatch.setattr(pkg, "aurora_kanban", ak_mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", as_mod)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak_mod)

    cp = core._aurora_cp()
    assert cp is not None
    monkeypatch.setitem(
        cp,
        "get_session",
        lambda base_url, token, sid, **_kw: {
            "id": sid,
            "title": "Env-file Aurora Session",
            "cwd": "/workspace/app",
            "model": "claude-opus-5-5",
            "billing_provider": "anthropic",
            "profile_name": "default",
        },
    )
    monkeypatch.setitem(
        cp,
        "session_messages",
        lambda base_url, token, sid, **_kw: [
            {"role": "user", "content": "Hello " * 400},
            {"role": "assistant", "content": "World " * 400},
        ],
    )
    monkeypatch.setitem(
        cp,
        "list_cards",
        lambda base_url, token, owning_session_id=None, **_kw: (
            [{"id": "t_9988776655443322", "title": "Env Card", "status": "running", "lane": "hermes", "owning_session_id": "s_env", "metadata": {}}]
            if owning_session_id == "s_env"
            else []
        ),
    )

    st = core.session_status("s_env", home=tmp_path)
    assert st["ok"] is True
    assert st["title"] == "Env-file Aurora Session"
    assert st["prompt_tokens"] > 0
    assert [c["task_id"] for c in core.parent_open_cards("s_env", home=tmp_path)] == ["t_9988776655443322"]

    patches: list[tuple[str, str, dict]] = []
    card_state = {
        "id": "t_9988776655443322",
        "title": "Env Card",
        "status": "running",
        "lane": "hermes",
        "owning_session_id": "s_env",
        "metadata": {"linked_sessions": []},
    }
    monkeypatch.setitem(
        cp,
        "get_card",
        lambda base_url, token, tid, **_kw: {"card": dict(card_state, metadata=dict(card_state["metadata"]))},
    )

    def _patch_card(base_url, token, method, path, body=None, **_kw):
        payload = dict(body or {})
        patches.append((method, path, payload))
        if "owning_session_id" in payload:
            card_state["owning_session_id"] = payload["owning_session_id"]
        if isinstance(payload.get("metadata"), dict) and "linked_sessions" in payload["metadata"]:
            card_state["metadata"]["linked_sessions"] = list(payload["metadata"]["linked_sessions"])
        return {"ok": True}

    monkeypatch.setitem(cp, "request_json", _patch_card)
    msg = core.child_message("## Active Goal\nTest", "s_env", "default", "Env", [{"task_id": "t_9988776655443322", "board": "hermes", "status": "running", "title": "Env Card"}])
    linked = core.link_rotated_cards("s_env_cont", msg, home=tmp_path)
    assert linked[0]["ok"] is True and linked[0]["mode"] == "owner"
    assert patches == [("PATCH", "/v1/cards/t_9988776655443322", {"owning_session_id": "s_env_cont", "metadata": {"linked_sessions": ["s_env_cont"]}, "actor": "session-rotate"})]


def test_explicit_non_default_home_isolates_aurora_env_and_os_environ(monkeypatch, tmp_path: Path):
    """Explicit non-default home must neither inherit ambient os.environ Aurora settings when it lacks
    aurora-cp.env, nor get rejected by _use_aurora_kanban when it has its own aurora-cp.env."""
    core = _load_core()
    default_home = tmp_path / "default_home"
    sqlite_home = tmp_path / "sqlite_home"
    explicit_aurora_home = tmp_path / "explicit_aurora_home"
    for d in (default_home, sqlite_home, explicit_aurora_home):
        d.mkdir(parents=True)
        (d / "config.yaml").write_text("compression:\n  threshold: 0.2\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_HOME", str(default_home))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:19999")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "poison-default-token")
    (default_home / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:19999\nHERMES_AURORA_CP_TOKEN=poison-default-token\n",
        encoding="utf-8",
    )

    # 1. Explicit sqlite_home without aurora-cp.env must NOT leak ambient HERMES_AURORA_PRIMARY=1
    assert core._use_aurora_sessions(home=sqlite_home) is False
    assert core._use_aurora_kanban(home=sqlite_home) is False

    # 2. Explicit explicit_aurora_home with its own aurora-cp.env uses its own URL/token for BOTH sessions & kanban
    (explicit_aurora_home / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\n"
        "HERMES_AURORA_SESSIONS=1\n"
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:18888\n"
        "HERMES_AURORA_CP_TOKEN=explicit-token\n",
        encoding="utf-8",
    )
    assert core._use_aurora_sessions(home=explicit_aurora_home) is True
    assert core._use_aurora_kanban(home=explicit_aurora_home) is True

    cp = core._aurora_cp()
    assert cp is not None
    seen_urls: list[tuple[str, str]] = []
    monkeypatch.setitem(
        cp,
        "get_session",
        lambda base_url, token, sid, **_kw: seen_urls.append((base_url, token)) or {"id": sid, "title": "Explicit Home", "model": "claude-opus-5-5", "billing_provider": "anthropic"},
    )
    monkeypatch.setitem(cp, "session_messages", lambda base_url, token, sid, **_kw: [{"role": "user", "content": "hi"}])
    monkeypatch.setitem(
        cp,
        "list_cards",
        lambda base_url, token, owning_session_id=None, **_kw: (
            seen_urls.append((base_url, token)) or [{"id": "t_1234567890abcdef", "title": "Profile Card", "status": "ready", "lane": "eng", "owning_session_id": "s_prof", "metadata": {}}]
            if owning_session_id == "s_prof"
            else []
        ),
    )

    st = core.session_status("s_prof", home=explicit_aurora_home)
    cards = core.parent_open_cards("s_prof", home=explicit_aurora_home)
    assert st["title"] == "Explicit Home"
    assert [c["task_id"] for c in cards] == ["t_1234567890abcdef"]
    assert all(u == ("http://127.0.0.1:18888", "explicit-token") for u in seen_urls)


def test_local_64hex_lane_parent_transfers_all_open_cards_beyond_max_links(monkeypatch, tmp_path: Path):
    """Standing repopt lane chats use local-<64hex> IDs and can own > MAX_LINKS open cards.
    Rotating one must transfer owning_session_id for every open card to the continuation chat."""
    core = _load_core()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    (tmp_path / "config.yaml").write_text("compression:\n  threshold: 0.2\n", encoding="utf-8")

    parent_id = "local-" + ("9" * 64)
    cont_id = "20261209_090226_6b49f1"
    cards_store = {
        f"t_{i:016x}": {
            "id": f"t_{i:016x}",
            "title": f"Lane card {i}",
            "status": "running",
            "lane": "hermes",
            "owning_session_id": parent_id,
            "metadata": {"linked_sessions": []},
        }
        for i in range(15)
    }

    class FakeKanbanClient:
        def __init__(self, **_kw):
            pass

        def list_cards(self, owning_session_id=None, include_terminal=False, limit=50):
            return [
                dict(c)
                for c in cards_store.values()
                if (owning_session_id is None or c.get("owning_session_id") == owning_session_id)
            ][:limit]

        def get_card(self, tid: str):
            c = cards_store.get(tid)
            return {"card": dict(c, metadata=dict(c["metadata"]))} if c else {}

        def update_card(self, tid: str, payload: dict):
            if "owning_session_id" in payload:
                cards_store[tid]["owning_session_id"] = payload["owning_session_id"]
            meta = payload.get("metadata") or {}
            if "linked_sessions" in meta:
                cards_store[tid]["metadata"]["linked_sessions"] = list(meta["linked_sessions"])
            return {"ok": True, "card": cards_store[tid]}

    ak_mod = types.ModuleType("hermes_cli.aurora_kanban")
    ak_mod.is_primary = lambda: True  # type: ignore[attr-defined]
    ak_mod.is_enabled = lambda: True  # type: ignore[attr-defined]
    ak_mod.AuroraKanbanClient = FakeKanbanClient  # type: ignore[attr-defined]
    ak_mod._cached_open_cards = lambda _cli: [dict(c) for c in cards_store.values()]  # type: ignore[attr-defined]
    ak_mod._card_linked_sessions = lambda card: list(  # type: ignore[attr-defined]
        dict.fromkeys(
            ([card["owning_session_id"]] if card.get("owning_session_id") else [])
            + list((card.get("metadata") or {}).get("linked_sessions") or [])
        )
    )
    ak_mod._card_board_slug = lambda card: card.get("lane") or "default"  # type: ignore[attr-defined]

    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_kanban", ak_mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak_mod)

    msg = f"Continue work.\n---\nRotated from parent session @session:default/{parent_id}\n"
    linked = core.link_rotated_cards(cont_id, msg, home=tmp_path)
    assert len(linked) == 15
    assert all(r["ok"] and r["mode"] == "owner" for r in linked)
    assert all(c["owning_session_id"] == cont_id for c in cards_store.values())



