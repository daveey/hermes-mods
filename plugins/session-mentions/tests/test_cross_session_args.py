"""Regression: `cross_session: target is required for read/send`.

Agents reach cross_session through deferred `tool_call` without loading its schema and guess the
argument name. Every logged failure (3 sessions, Oct 2026) passed the link as `session`:
    {"action": "read", "session": "@session:default/20261014_142820_ff330a"}
The handler must accept the common aliases, and a real miss must say which key to use.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("sm_plugin", Path(__file__).resolve().parent.parent / "__init__.py")
sm = importlib.util.module_from_spec(_spec)
sys.modules["sm_plugin"] = sm  # __init__.py loads as a package; `from . import relay_files` needs it
_spec.loader.exec_module(sm)  # type: ignore[union-attr]


@pytest.fixture
def relay(tmp_path, monkeypatch):
    """Fake Desktop: answer every request immediately and record what was sent."""
    monkeypatch.setattr(sm.lo, "prepare", lambda *args: None)  # this fixture exercises Desktop
    sent = []
    real_write = sm.rf.atomic_write
    for sub in ("outbox", "claimed", "results"):
        (tmp_path / sub).mkdir()
    monkeypatch.setattr(sm.rf, "root", lambda: tmp_path)
    monkeypatch.setattr(sm, "_sender_info", lambda sid: {"session_id": sid or ""})

    def write(path, data):
        real_write(path, data)
        if Path(path).parent.name == "outbox":
            sent.append(data)
            real_write(tmp_path / "results" / f"{data['id']}.json", {"ok": True, "echo": data["args"]})

    monkeypatch.setattr(sm.rf, "atomic_write", write)
    return sent


@pytest.mark.parametrize("args", [
    {"action": "read", "session": "default/20261014_002839_b1c809"},
    {"action": "read", "session": "@session:default/20261014_142820_ff330a"},
    {"action": "read", "session": "@session:default/20261014_205123_3d7c36", "limit": 30},
    {"action": "read", "session_id": "20261014_205123_3d7c36"},
    {"action": "read", "link": "@session:default@mini/abc"},
])
def test_read_accepts_target_aliases(relay, args):
    out = json.loads(sm.handle(args))
    assert out["ok"] is True, out
    alias = next(k for k in args if k not in ("action", "limit"))
    assert relay[-1]["args"]["target"] == args[alias]


def test_send_accepts_target_and_message_aliases(relay):
    out = json.loads(sm.handle({"action": "send", "session": "@session:default/x", "text": "hi"}))
    assert out["ok"] is True, out
    assert relay[-1]["args"]["target"] == "@session:default/x"
    assert relay[-1]["args"]["message"] == "hi"


def test_explicit_target_wins_over_alias(relay):
    sm.handle({"action": "read", "target": "@session:default/real", "session": "other"})
    assert relay[-1]["args"]["target"] == "@session:default/real"


def test_missing_target_error_names_the_key(relay):
    out = json.loads(sm.handle({"action": "read", "sesion": "typo"}))
    assert out["ok"] is False
    assert "target is required" in out["error"]
    assert "`target`" in out["error"] and "sesion" in out["error"]
    assert relay == []


@pytest.mark.parametrize("action", ["read", "send"])
@pytest.mark.parametrize("suffix", ["local-1234…abcd", "local-1234...abcd", r"local-1234\u2026abcd"])
def test_ellipsized_identity_is_rejected_before_transport(monkeypatch, action, suffix):
    def unexpected(*args, **kwargs):
        pytest.fail("malformed identity reached transport")
    monkeypatch.setattr(sm, "_relay", unexpected)
    out = json.loads(sm.handle({"action": action, "target": "@session:default/" + suffix, "message": "hello"}))
    assert out["ok"] is False
    assert out["reason"] == "invalid_session_target"
    assert "full" in out["error"] and "list" in out["error"]


@pytest.mark.parametrize("error", ["session not found", '404: {"detail":"Session not found"}'])
@pytest.mark.parametrize("action", ["read", "send"])
def test_missing_session_preserves_refusal_with_identity_recovery(monkeypatch, error, action):
    target = "@session:default@other/local-1234"
    calls = []
    def missing(*args):
        calls.append(args)
        return json.dumps({"ok": False, "error": error, "retry_safe": False})
    monkeypatch.setattr(sm, "_relay", missing)
    monkeypatch.setattr(sm.rf, "worker_send_refusal", lambda target: None)
    out = json.loads(sm.handle({"action": action, "target": target, "message": "hello"}))
    assert out["error"] == error
    assert out["reason"] == "session_not_found"
    assert out["target"] == target
    assert out["retry_safe"] is False
    assert "profile" in out["recovery"] and "gateway" in out["recovery"]
    assert "list" in out["recovery"] and "full" in out["recovery"]
    assert len(calls) == 1  # no fuzzy lookup or automatic resend


def test_native_not_found_preserves_typed_reason_and_safety(monkeypatch):
    response = {"ok": False, "delivered": False, "status": "refused", "retry_safe": True,
                "reason": "not_found", "transport": "local_owner",
                "error": "Local gateway owner refused the request; nothing was submitted."}
    monkeypatch.setattr(sm, "_relay", lambda *args: json.dumps(response))
    out = json.loads(sm.handle({"action": "read", "target": "@session:default/local-1234"}))
    assert all(out[k] == v for k, v in response.items())
    assert "profile" in out["recovery"]


@pytest.mark.parametrize("response", [
    {"ok": True, "messages": [{"content": "session not found"}]},
    {"ok": False, "error": "gateway unavailable"},
    {"ok": False, "error": "session not found in quoted user text", "reason": "policy_refusal"},
])
def test_other_results_are_unchanged(monkeypatch, response):
    raw = json.dumps(response)
    monkeypatch.setattr(sm, "_relay", lambda *args: raw)
    assert sm.handle({"action": "read", "target": "@session:default/id"}) == raw
