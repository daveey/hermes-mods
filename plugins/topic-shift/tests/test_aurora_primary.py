"""Aurora-primary mode tests for topic-shift: zero sqlite3.connect calls."""
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("ts_core_aurora_test", ROOT / "core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_fake_aurora(monkeypatch, *, session_row=None, messages=None, fail=False):
    mod = types.ModuleType("hermes_cli.aurora_sessions")
    mod.is_aurora_primary_enabled = lambda: True

    def get_session(sid, **kw):
        if fail:
            raise RuntimeError("aurora down")
        return session_row

    def get_messages(sid, **kw):
        if fail:
            raise RuntimeError("aurora down")
        return {"session_id": sid, "messages": list(messages or ())}

    mod.get_session = get_session
    mod.get_messages = get_messages
    pkg = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setattr(pkg, "aurora_sessions", mod, raising=False)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", mod)


def _forbid_sqlite(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("sqlite3.connect must not be called under HERMES_AURORA_PRIMARY=1")
    monkeypatch.setattr(sqlite3, "connect", _boom)


def test_session_info_and_classify_use_aurora_with_zero_sqlite(monkeypatch):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora(
        monkeypatch,
        session_row={
            "id": "s1", "title": "Auth bug", "cwd": "/code/app",
            "git_branch": "main", "git_repo_root": "/code/app",
            "model": "gpt-5", "profile_name": "default",
        },
        messages=[
            {"role": "user", "content": "fix login timeout in auth.py"},
            {"role": "assistant", "content": "patched auth.py",
             "tool_calls": [{"function": {"name": "write_file", "arguments": '{"path": "auth.py"}'}}]},
            {"role": "user", "content": "now investigate database billing spikes please"},
        ],
    )
    info = core.session_info("s1")
    assert info["title"] == "Auth bug"
    assert core._touched_files(info["messages"]) == ["auth.py"]
    res = core.classify("s1", "now investigate database billing spikes please",
                        lambda msgs, mt: '{"p_new": 0.9, "label": "Billing spikes", "reason": "new goal"}')
    assert res["shift"] is True and res["label"] == "Billing spikes"


def test_session_info_aurora_error_does_not_fallback_to_sqlite(monkeypatch):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora(monkeypatch, fail=True)
    assert core.session_info("s1") == {}
