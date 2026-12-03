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


def test_supersession_module_retire_and_user_rows_without_legacy(plugin, monkeypatch):
    sup = plugin._load_sibling("session_outcome_supersession", "session-outcome/supersession.py")
    assert sup.retire(None, "S1", "done") == []
    assert sup.mark_declared(None, "S1", []) is None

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
        get_messages=lambda sid: aurora_rows if sid == "S1" else [],
    )
    monkeypatch.setitem(sys.modules, "hermes_cli", types.SimpleNamespace(aurora_sessions=fake_as))
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake_as)

    rows = sup.messages(None, "S1")
    assert rows == aurora_rows
    filtered = sup.user_rows(None, rows)
    assert [r["id"] for r in filtered] == [1, 4]
