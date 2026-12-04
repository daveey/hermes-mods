import builtins
import importlib.util
from pathlib import Path
import sys
from unittest.mock import MagicMock


def _load_plugin_api():
    path = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("session_panel_plugin_api_fallback_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_core_readers_linked_and_done_fallback_include_running_todo_triage(monkeypatch):
    mod = _load_plugin_api()
    real_import = builtins.__import__

    def _block_ksa(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "hermes_cli" and "kanban_session_activity" in (fromlist or ()):
            raise ImportError("kanban_session_activity absent post-cutover")
        if name == "hermes_cli.kanban_session_activity":
            raise ImportError("kanban_session_activity absent post-cutover")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _block_ksa)
    monkeypatch.delitem(sys.modules, "hermes_cli.kanban_session_activity", raising=False)

    reader = object.__new__(mod.CoreReaders)
    seen = []
    reader.boards = lambda: []
    reader._aurora_primary = lambda: False
    reader._aurora_kanban_active = lambda: False
    reader._session_tasks = lambda ids, statuses: (seen.append(tuple(statuses)), [])[1]
    reader._with_run_stats = lambda tasks: tasks
    monkeypatch.setattr(reader, 'require_scope', lambda _scope: None, raising=False)
    monkeypatch.setattr(mod, "_calm", lambda x: x)
    feed = MagicMock()
    feed.with_terminal_history.side_effect = lambda tasks, history, ids: tasks
    monkeypatch.setattr(mod, "_load_feed", lambda: feed)

    reader.linked(["sess-1"])
    reader.done(["sess-1"])

    assert seen[0] == ("todo", "ready", "running", "scheduled", "review", "blocked", "triage")
    assert "running" in seen[0]
    assert "in_progress" not in seen[0]
    assert seen[1] == ("todo", "ready", "running", "scheduled", "review", "blocked", "triage", "done", "archived")
