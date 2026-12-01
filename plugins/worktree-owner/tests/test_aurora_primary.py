"""Aurora-primary mode tests for worktree-owner (__init__.py & agent_hook.py): zero sqlite3.connect calls."""
import importlib.util
import os
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _forbid_sqlite(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("sqlite3.connect must not be called under HERMES_AURORA_PRIMARY=1")
    monkeypatch.setattr(sqlite3, "connect", _boom)


def _install_fake_aurora_kanban(monkeypatch, *, cards=None, card_details=None, fail=False):
    cards = list(cards or ())
    card_details = dict(card_details or {})

    class FakeClient:
        def __init__(self, **kw):
            pass

        def list_cards(self, **kw):
            if fail:
                raise RuntimeError("aurora unreachable")
            return list(cards)

        def get_card(self, cid):
            if fail:
                raise RuntimeError("aurora unreachable")
            return card_details.get(cid, {})

    ak = types.ModuleType("hermes_cli.aurora_kanban")
    ak.is_primary = lambda: True
    ak.is_enabled = lambda: True
    ak.AuroraKanbanClient = FakeClient

    def get_card_detail(cid, client=None):
        if fail:
            raise RuntimeError("aurora unreachable")
        raw = card_details.get(cid, {})
        return {
            "task": raw.get("card") or {},
            "runs": raw.get("runs") or [],
            "comments": raw.get("comments") or [],
            "children": raw.get("children") or [],
        }

    ak.get_card_detail = get_card_detail
    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_kanban", ak, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", ak)


def test_open_workspaces_and_live_workspace_paths_use_aurora_zero_sqlite(monkeypatch, tmp_path):
    wt = _load("wt_aurora_test", ROOT / "__init__.py")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    _forbid_sqlite(monkeypatch)
    ws_dir = tmp_path / "wt1"
    ws_dir.mkdir()
    _install_fake_aurora_kanban(
        monkeypatch,
        cards=[
            {"id": "t_open1", "status": "running", "lane": "eng", "metadata": {"workspace_path": str(ws_dir)}},
            {"id": "t_done1", "status": "done", "lane": "eng", "metadata": {"workspace_path": str(tmp_path / "old")}},
        ],
        card_details={
            "t_open1": {"card": {"id": "t_open1", "status": "running", "current_run_id": "run-9"}, "runs": [{"id": "run-9", "started_at": 100}]}
        },
    )
    found, bad = wt.open_workspaces()
    assert bad == []
    assert os.path.realpath(ws_dir) in found
    assert found[os.path.realpath(ws_dir)] == [("t_open1", "aurora:eng")]

    live = wt.live_workspace_paths()
    assert os.path.realpath(ws_dir) in live
    assert wt.live_workspace_paths(exclude="t_open1") == set()

    card = wt._workspace_card(str(ws_dir), {"task_id": "other"})
    assert card == {"task_id": "t_open1", "board_db": "aurora:eng", "run_id": "run-9"}


def test_open_workspaces_aurora_failure_fails_safe_zero_sqlite(monkeypatch):
    wt = _load("wt_aurora_fail_test", ROOT / "__init__.py")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora_kanban(monkeypatch, fail=True)
    found, bad = wt.open_workspaces()
    assert found == {} and bad
    assert wt.live_workspace_paths() == {"*"}


def test_agent_hook_without_finished_identity_uses_aurora_zero_sqlite(monkeypatch):
    ah = _load("wt_agent_hook_aurora_test", ROOT / "agent_hook.py")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora_kanban(
        monkeypatch,
        card_details={
            "t_live": {
                "card": {"id": "t_live", "status": "running", "current_run_id": "run-uuid-1"},
                "runs": [{"id": "run-uuid-1", "status": "running", "ended_at": None}],
            },
            "t_done": {
                "card": {"id": "t_done", "status": "done", "current_run_id": None},
                "runs": [{"id": "run-uuid-2", "status": "done", "ended_at": "2026-11-30T00:00:00Z"}],
            },
        },
    )
    env_live = {"HERMES_KANBAN_TASK": "t_live", "HERMES_KANBAN_RUN_ID": "run-uuid-1"}
    out_live = ah.without_finished_identity(env_live)
    assert out_live["HERMES_KANBAN_TASK"] == "t_live"

    env_done = {"HERMES_KANBAN_TASK": "t_done", "HERMES_KANBAN_RUN_ID": "run-uuid-2"}
    out_done = ah.without_finished_identity(env_done)
    assert "HERMES_KANBAN_TASK" not in out_done and "HERMES_KANBAN_RUN_ID" not in out_done
