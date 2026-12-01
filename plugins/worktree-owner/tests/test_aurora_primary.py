"""Aurora-primary mode tests for worktree-owner (__init__.py & agent_hook.py): zero sqlite3.connect calls."""
import importlib.util
import os
import sqlite3
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile"))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_HOME", raising=False)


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

        def _request(self, method, path, *, query):
            assert method == "GET" and path == "/v1/cards"
            assert query == {"include_terminal": False, "limit": 500}
            return {"cards": self.list_cards()}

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
                "runs": [{"id": "run-uuid-2", "status": "done", "outcome": "completed", "ended_at": "2026-11-30T00:00:00Z"}],
            },
        },
    )
    env_live = {"HERMES_KANBAN_TASK": "t_live", "HERMES_KANBAN_RUN_ID": "run-uuid-1"}
    out_live = ah.without_finished_identity(env_live)
    assert out_live["HERMES_KANBAN_TASK"] == "t_live"

    env_done = {"HERMES_KANBAN_TASK": "t_done", "HERMES_KANBAN_RUN_ID": "run-uuid-2"}
    out_done = ah.without_finished_identity(env_done)
    assert "HERMES_KANBAN_TASK" not in out_done and "HERMES_KANBAN_RUN_ID" not in out_done


@pytest.mark.parametrize("raw", [
    None, [], {}, {"card": {}}, {"card": {"id": "t_live"}},
    {"card": {"id": "t_other", "status": "done", "current_run_id": None}},
    {"card": {"id": "t_live", "status": "unknown", "current_run_id": None}},
    {"card": {"id": "t_live", "status": "done"}},
    {"card": {"id": "t_live", "status": "running", "current_run_id": "other"}},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None}, "runs": "bad"},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None},
     "runs": [{"id": "r1", "status": "unknown", "ended_at": 200}]},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None}, "runs": []},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None}, "runs": [None]},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None},
     "runs": [{"id": "r1", "status": "done", "ended_at": 200}]},
    {"card": {"id": "t_live", "status": "done", "current_run_id": None},
     "runs": [{"id": "r1", "status": "done", "outcome": "completed", "ended_at": None}]},
    *[{"card": {"id": "t_live", "status": "done", "current_run_id": None},
       "runs": [{"id": "r1", "status": "done", "outcome": "completed", "ended_at": value}]}
      for value in [{"unknown": True}, True, [200], "not-a-timestamp", -1,
                    0, False, float("nan"), float("inf"), -float("inf"),
                    "2026-11-30", "2026-11-30T00:00:00", "2026-02-30T00:00:00Z",
                    "9999-01-01T00:00:00Z", 10**30,
                    *[f"2026-11-30T00:00:00{offset}"
                      for offset in ["+00:60", "-00:60", "+00:99", "-00:99",
                                     "+23:60", "-23:60", "+24:00", "-24:00",
                                     "+99:00", "-99:00", "+٠٠:٠٠"]]]],
    "404", "transport", "running", "finished",
])
def test_registration_preserves_uncertain_worker_custody(monkeypatch, tmp_path, raw):
    """Record the session removal boundary; never perform destructive CP tests."""
    import subprocess
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _install_fake_aurora_kanban(monkeypatch)
    _forbid_sqlite(monkeypatch)
    ah = _load("wt_agent_registration_probe", ROOT / "agent_hook.py")
    from hermes_cli import aurora_kanban as ak
    finished = raw == "finished"
    if raw == "running":
        raw = {"card": {"id": "t_live", "status": "running", "current_run_id": "r1"}, "runs": []}
    elif finished:
        raw = {"card": {"id": "t_live", "status": "done", "current_run_id": None},
               "runs": [{"id": "r1", "status": "done", "outcome": "completed", "ended_at": 200}]}
    def detail(*a):
        if raw in ("404", "transport"):
            exc = RuntimeError("fake CP error")
            if raw == "404":
                exc.status = 404
            raise exc
        return raw
    monkeypatch.setattr(ak.AuroraKanbanClient, "get_card", detail)
    monkeypatch.setattr(ah.base, "_log", lambda *a: None)
    common = tmp_path / "common"
    gd = common / "worktrees/probe"
    gd.mkdir(parents=True)
    tree = tmp_path / "tree"
    tree.mkdir()
    monkeypatch.setattr(ah, "STATE", tmp_path / "state")
    monkeypatch.setattr(ah.base, "new_gitdirs", lambda *a: [str(gd)])
    monkeypatch.setattr(ah.base, "_wt_path", lambda *a: str(tree))
    monkeypatch.setattr(ah.base, "_born_head", lambda *a: None)
    monkeypatch.setattr(ah.base, "_common_dirs", lambda *a: [str(common)])
    monkeypatch.setattr(ah.base, "_git", lambda *a, **kw: subprocess.CompletedProcess([], 0, str(gd), ""))
    attempted = []
    monkeypatch.setattr(ah, "remove_if_merged", lambda *a: attempted.append(a) or {"action": "recorded only"})
    worker = {"HERMES_KANBAN_TASK": "t_live", "HERMES_KANBAN_RUN_ID": "r1"}
    payload = {"hook_event_name": "PostToolUse", "session_id": "s_fixture", "cwd": str(tmp_path),
               "tool_input": {"command": f"git worktree add {tree}"}}
    recs = ah.handle(payload, "claude", env=worker, detach=False)
    assert len(recs) == 1
    assert ("task_id" in recs[0]) is not finished
    ah._teardown("s_fixture", "claude", str(tmp_path), "SessionEnd")
    assert bool(attempted) is finished
    assert tree.is_dir()


@pytest.mark.parametrize("offset", ["Z", "+00:00", "-00:00", "+00:59", "-00:59",
                                    "+23:59", "-23:59", "+05:30", "-08:00"])
def test_completion_time_valid_offset_controls(monkeypatch, offset):
    _install_fake_aurora_kanban(monkeypatch)
    ah = _load("wt_valid_offset_probe", ROOT / "agent_hook.py")
    assert ah._valid_completion_time(f"2026-11-30T00:00:00{offset}")
    assert ah._valid_completion_time(f"2026-11-30T00:00:00.123456{offset}")


def _settled():
    # Aurora control-plane vocabulary, also observed on review t_204f97c6d5b44e57.
    return {"card": {"id": "t_parent", "status": "done", "current_run_id": None},
            "runs": [{"id": "r1", "status": "done", "outcome": "completed",
                      "started_at": 100, "ended_at": 200}], "dependencies": []}


def _teardown_probe(monkeypatch, **kw):
    wt = _load("wt_teardown_probe", ROOT / "__init__.py")
    _install_fake_aurora_kanban(monkeypatch, **kw)
    _forbid_sqlite(monkeypatch)
    calls = []
    monkeypatch.setattr(wt, "_teardown_locked", lambda *a: calls.append(a) or [])
    monkeypatch.setattr(wt, "_marked_paths", lambda *a: ["/fixture/tree"])
    monkeypatch.setattr(wt, "_log", lambda *a: None)
    return wt, calls


@pytest.mark.parametrize("cards", [
    [{"id": f"t_{i}", "status": "running"} for i in range(500)],
    [None], [{"status": "running"}], [{"id": "t_bad"}],
])
def test_incomplete_inventory_is_unreadable(monkeypatch, cards):
    wt = _load("wt_inventory_probe", ROOT / "__init__.py")
    _install_fake_aurora_kanban(monkeypatch, cards=cards)
    _forbid_sqlite(monkeypatch)
    assert wt.open_workspaces()[1]
    assert wt.live_workspace_paths() == {"*"}


def test_real_wire_dependencies_keep_parent(monkeypatch):
    wt, calls = _teardown_probe(monkeypatch,
        cards=[{"id": "t_child", "status": "ready"}],
        card_details={"t_parent": _settled(), "t_child": {
            "card": {"id": "t_child", "status": "ready"},
            "dependencies": ["t_parent"]}})
    declined = []
    assert wt._teardown_aurora("t_parent", "r1", declined=declined) == []
    assert not calls
    assert any("open child" in reason for reason in declined)


@pytest.mark.parametrize("detail", [{}, {"card": {"id": "t_child"}},
                                        {"dependencies": "t_parent"}])
def test_unknown_dependencies_keep_parent(monkeypatch, detail):
    wt, calls = _teardown_probe(monkeypatch,
        cards=[{"id": "t_child", "status": "ready"}],
        card_details={"t_parent": _settled(), "t_child": detail})
    declined = []
    wt._teardown_aurora("t_parent", "r1", declined=declined)
    assert not calls
    assert any("dependencies" in reason for reason in declined)


def test_settled_snapshot_never_authorizes_unreserved_removal(monkeypatch):
    wt, calls = _teardown_probe(monkeypatch, card_details={"t_parent": _settled()})
    declined = []
    wt._teardown_aurora("t_parent", "r1", declined=declined)
    assert not calls
    assert any("reservation" in reason for reason in declined)


@pytest.mark.parametrize("status,outcome", [("running", None), ("failed", "failed"),
    ("done", "continued"), ("interrupted", "interrupted"), ("completed", "completed")])
def test_noncanonical_runs_never_remove(monkeypatch, status, outcome):
    detail = _settled()
    detail["runs"][0].update(status=status, outcome=outcome)
    wt, calls = _teardown_probe(monkeypatch, card_details={"t_parent": detail})
    wt._teardown_aurora("t_parent", "r1")
    assert not calls


@pytest.mark.parametrize("payload", [None, {}, {"cards": None}, {"cards": {}},
    {"cards": [{"id": "t_x", "status": "ready", "metadata": "bad"}]},
    {"cards": [{"id": "t_x", "status": "ready", "workspace_path": 42}]}])
def test_malformed_raw_page_is_not_empty_board(monkeypatch, payload):
    wt = _load("wt_raw_probe", ROOT / "__init__.py")
    _install_fake_aurora_kanban(monkeypatch)
    from hermes_cli import aurora_kanban as ak
    monkeypatch.setattr(ak.AuroraKanbanClient, "_request", lambda *a, **k: payload)
    assert wt.open_workspaces()[1]
    assert wt.live_workspace_paths() == {"*"}


@pytest.mark.parametrize("profile", [False, True])
def test_home_gate_and_explicit_sqlite_pin(monkeypatch, tmp_path, profile):
    if not profile:
        monkeypatch.delenv("HERMES_HOME")
    wt = _load("wt_home_probe", ROOT / "__init__.py")
    assert wt.KANBAN_ROOT == wt._default_kanban_root()
    assert wt._is_default_or_aurora_board(str(wt.KANBAN_ROOT / "kanban.db"))
    assert wt._is_default_or_aurora_board(str(wt.KANBAN_ROOT / "kanban/boards/test/kanban.db"))
    assert not wt._is_default_or_aurora_board(str(tmp_path / "other/kanban.db"))


@pytest.mark.parametrize("change", ["reopen", "reassign", "new_run", "new_child"])
def test_concurrent_writer_cannot_reach_removal_boundary(monkeypatch, change):
    settled = _settled()
    wt, calls = _teardown_probe(monkeypatch, card_details={"t_parent": settled})
    from hermes_cli import aurora_kanban as ak
    def page(*a, **kw):
        if change == "reopen":
            settled["card"]["status"] = "ready"
        elif change == "reassign":
            settled["card"]["workspace_path"] = "/fixture/new-workspace"
        elif change == "new_run":
            settled["card"]["current_run_id"] = "r2"
        else:
            # A child linked after the inventory snapshot need not appear in
            # that snapshot. No second GET can exclude a later writer either.
            settled["new_child_detail"] = {
                "card": {"id": "t_new_child", "status": "ready"},
                "dependencies": ["t_parent"],
            }
        return {"cards": []}
    monkeypatch.setattr(ak.AuroraKanbanClient, "_request", page)
    declined = []
    wt._teardown_aurora("t_parent", "r1", declined=declined)
    assert not calls
    assert any("reservation" in reason for reason in declined)


@pytest.mark.parametrize("size", [21, 500])
def test_teardown_bounded_or_truncated_inventory_keeps(monkeypatch, size):
    wt, calls = _teardown_probe(monkeypatch,
        cards=[{"id": f"t_{i}", "status": "ready"} for i in range(size)],
        card_details={"t_parent": _settled()})
    declined = []
    wt._teardown_aurora("t_parent", "r1", declined=declined)
    assert not calls and declined
    assert "bounded" in declined[0] or "truncated" in declined[0]
