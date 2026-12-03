"""Historical Board data cannot confer current ownership or settlement."""
from pathlib import Path
import sqlite3

import pytest

from test_closeout import core, plugin


def test_legacy_origin_and_board_files_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_kanban_root", lambda: tmp_path)
    files = [
        tmp_path / "kanban" / "origin-ledger.db",
        tmp_path / "kanban" / "sync-shadow" / "default.db",
        tmp_path / "hub.db",
    ]
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"historical data")
    real_open = core.ro_connect

    def guarded_open(path, *args, **kwargs):
        assert Path(path) not in files
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(core, "ro_connect", guarded_open)
    monkeypatch.setattr(plugin, "board_paths", lambda: [])
    assert plugin.remote_cards() == []
    key = "gateway/profile/default/t_legacy"
    cards = plugin.read_cards([key])
    assert not cards and not cards.readable and key in cards.absence_veto
    assert core.settled_sig([key], cards) is None
    assert all(path.read_bytes() == b"historical data" for path in files)


def test_local_status_is_not_nonrunning_authority(tmp_path, monkeypatch):
    kb = pytest.importorskip("hermes_cli.kanban_db")
    from hermes_cli.kanban_db_connect import connect_closing

    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with connect_closing(board="default") as conn:
        task_id = kb.create_task(conn, title="Untyped park", session_id="chat", initial_status="blocked")
        assert kb.get_task(conn, task_id).status == "blocked"
    key = f"default/{task_id}"
    for light in (False, True):
        card = plugin.read_cards([key], light=light)[key]
        assert not core.is_settled(card)
        assert not core.needs_human(card)
        assert card.get("outcome") is None
    deny = lambda *a: pytest.fail("An unobserved park cannot authorize automation")
    assert plugin.owner_wake_tick(wake=deny, supervise=deny) == []


def test_aurora_refuses_fallback_watchdog_mutations(tmp_path, monkeypatch):
    pytest.importorskip("hermes_cli.aurora_kanban")

    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    assert plugin.board_paths() == []
    assert plugin._unseen_counts() is None
    with pytest.raises(RuntimeError, match="verified home placement"):
        plugin.file_card("Watchdog", "State", "chat-closeout:unseen:chat:sig")
    assert plugin.resolve_card("chat-closeout:unseen:chat:sig", {}) is False
    assert not list(tmp_path.iterdir())


def test_current_core_registers_supported_hooks(monkeypatch):
    from types import SimpleNamespace

    pytest.importorskip("hermes_cli.plugins")
    hooks = []
    monkeypatch.setattr(plugin, "start_thread", lambda: None)
    plugin.register(SimpleNamespace(register_hook=lambda name, _: hooks.append(name)))
    from hermes_cli.plugins import VALID_HOOKS
    expected = ["post_llm_call", "pre_llm_call"]
    if "pre_final_gate" in VALID_HOOKS:
        expected.append("pre_final_gate")
    assert hooks == expected


def test_aurora_lineage_never_falls_back_to_sqlite(tmp_path, monkeypatch):
    pytest.importorskip("persistence_assembly")
    path = tmp_path / "state.db"
    path.write_bytes(b"historical SQLite data")
    monkeypatch.setattr(plugin, "_kanban_root", lambda: tmp_path)
    monkeypatch.setenv("HERMES_AURORA_SESSIONS", "1")
    assert plugin.state_dbs() == []
    assert plugin._session_gone("20260101_010101_aabbcc") is False
    assert path.read_bytes() == b"historical SQLite data"
