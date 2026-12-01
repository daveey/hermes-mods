"""Aurora-primary mode tests for prompt-coach: zero sqlite3.connect calls."""
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("pc_core_aurora_test", ROOT / "core.py")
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


def test_session_context_reads_aurora_with_zero_sqlite(monkeypatch):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora(
        monkeypatch,
        session_row={"id": "s1", "title": "Aurora QBR", "cwd": "/repo/app"},
        messages=[
            {"role": "user", "content": "earlier user message", "display_kind": "user"},
            {"role": "assistant", "content": "earlier assistant reply"},
            {"role": "user", "content": "notice", "display_kind": "kanban_notice"},
            {"role": "user", "content": "just sent prompt text", "display_kind": "user"},
        ],
    )
    info = core.session_context("s1", "just sent prompt text")
    assert info["title"] == "Aurora QBR"
    assert info["cwd"] == "/repo/app"
    assert info["prior_user"] == ["earlier user message"]
    assert info["last_assistant"] == "earlier assistant reply"


def test_session_context_aurora_error_does_not_fallback_to_sqlite(monkeypatch):
    core = _load_core()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    _forbid_sqlite(monkeypatch)
    _install_fake_aurora(monkeypatch, fail=True)
    info = core.session_context("s1", "some text")
    assert info == {"title": "", "cwd": "", "prior_user": [], "last_assistant": ""}
