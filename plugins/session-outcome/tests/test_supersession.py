"""Supersession helper and Aurora message-filtering tests without legacy user-steps ledgers."""
import json
import sys
import types

import pytest
import test_session_outcome as helpers

home, fake, plugin = helpers.home, helpers.fake, helpers.plugin


def test_decide_then_wait_or_done_succeeds_with_empty_superseded(plugin, home):
    decide = json.loads(plugin.handle({
        "kind": "decide",
        "items": [{"question": "Restart this gateway?",
                   "choices": [{"label": "Restart", "value": "yes"}, {"label": "Wait", "value": "no"}]}],
    }, "S1"))
    assert decide["ok"] and decide["declared"]
    assert not (home / "user-steps").exists()

    for args in (
        {"kind": "wait", "on": [{"kind": "time", "id": "later", "eta": 1893456000}]},
        {"kind": "done", "summary": "Investigation complete; nothing remains."},
    ):
        got = json.loads(plugin.handle(args, "S1"))
        assert got["ok"], got
        assert got["superseded_decisions"] == []


def test_supersession_module_messages_and_user_rows_without_legacy(plugin, monkeypatch):
    sup = plugin._load_sibling("session_outcome_supersession", "session-outcome/supersession.py")
    assert not hasattr(sup, "retire")
    assert not hasattr(sup, "mark_declared")

    aurora_rows = [
        {"id": 1, "role": "user", "content": "Please investigate", "display_kind": None, "tool_calls": None},
        {"id": 2, "role": "user", "content": "[default] @default Kanban t_abc: running",
         "display_kind": None, "tool_calls": None},
        {"id": 3, "role": "user", "content": "Canonical user decision. Proceed.",
         "display_kind": None, "tool_calls": None},
        {"id": 4, "role": "user", "content": "do it", "display_kind": None, "tool_calls": None},
    ]
    fake_as = types.SimpleNamespace(
        is_aurora_primary_enabled=lambda: True,
        get_messages=lambda sid: {"session_id": sid, "messages": aurora_rows} if sid == "S1" else None,
    )
    monkeypatch.setitem(sys.modules, "hermes_cli", types.SimpleNamespace(aurora_sessions=fake_as))
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake_as)

    rows = sup.messages(None, "S1")
    assert rows == aurora_rows
    assert sup.messages(None, "MISSING") == []
    filtered = sup.user_rows(None, rows)
    assert [r["id"] for r in filtered] == [1, 4]

    # Backward compatibility if get_messages returns a list directly.
    fake_as.get_messages = lambda sid: aurora_rows if sid == "S1" else []
    assert sup.messages(None, "S1") == aurora_rows


def test_aurora_primary_person_waits_root_lineage_and_last_request(plugin, tmp_path, monkeypatch):
    import sqlite3
    aurora_home = tmp_path / "aurora_home"
    aurora_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(aurora_home))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("must not open SQLite when Aurora primary"))
    pw = plugin._load_sibling("session_outcome_person_waits", "session-outcome/person_waits.py")
    sessions = {
        "ROOT": {"id": "ROOT", "parent_session_id": None, "end_reason": "compressed"},
        "TIP": {"id": "TIP", "parent_session_id": "ROOT", "end_reason": None},
        "FORK_CHILD": {"id": "FORK_CHILD", "parent_session_id": "UNCOMPRESSED", "end_reason": None},
        "UNCOMPRESSED": {"id": "UNCOMPRESSED", "parent_session_id": None, "end_reason": "user_exit"},
    }
    messages_by_sid = {
        "ROOT": {
            "session_id": "ROOT",
            "messages": [
                {"id": 1, "role": "user", "content": "Move the panel.", "display_kind": None, "active": 1},
                {"id": 2, "role": "assistant", "content": "The layout is deployed and checked.", "active": 1},
            ],
        },
        "TIP": {
            "session_id": "TIP",
            "messages": [
                {"id": 3, "role": "user", "content": "Later unrelated notice", "display_kind": "kanban_notice", "active": 1},
            ],
        },
    }
    fake_as = types.SimpleNamespace(
        is_aurora_primary_enabled=lambda: True,
        get_session=lambda sid: sessions.get(sid),
        get_messages=lambda sid, **kw: messages_by_sid.get(sid),
    )
    monkeypatch.setitem(sys.modules, "hermes_cli", types.SimpleNamespace(aurora_sessions=fake_as))
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake_as)

    assert not (aurora_home / "state.db").exists()
    assert pw.root("TIP") == "ROOT"
    assert pw.root("FORK_CHILD") == "FORK_CHILD"
    assert plugin._lineage("TIP") == ["TIP", "ROOT"]
    assert plugin._lineage("FORK_CHILD") == ["FORK_CHILD"]
    assert plugin._last_request("TIP", reply="The layout is deployed and checked.") == "Move the panel."

    # Aurora errors propagate in person_waits.root (never silent empty).
    fake_as.get_session = lambda sid: (_ for _ in ()).throw(RuntimeError("aurora down"))
    with pytest.raises(RuntimeError, match="aurora down"):
        pw.root("TIP")

    # Unexpected non-ImportError errors from is_aurora_primary_enabled propagate instead of falling back to state.db.
    fake_as.is_aurora_primary_enabled = lambda: (_ for _ in ()).throw(RuntimeError("aurora check boom"))
    with pytest.raises(RuntimeError, match="aurora check boom"):
        plugin._lineage("TIP")
