"""Decide and person-wait status publication against real hermes_state_outcome without user-steps."""
import json

import pytest

import test_real_core as helpers

real = helpers.real


def test_decide_and_done_status_against_real_core(real, tmp_path):
    from hermes_state import SessionDB
    so, plugin = real
    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        plugin._llm = lambda *a: "YES"
        res = json.loads(plugin.handle({
            "kind": "decide",
            "items": [{"question": "Choose a configuration",
                       "choices": [{"label": "One", "value": "1"}, {"label": "Two", "value": "2"}]}],
        }, "chat"))
        assert res["ok"] and res["declared"]
        assert so.get_outcome("chat")["kind"] == "decision"

        db.append_message("chat", role="assistant", content=helpers.SUMMARY)
        done = json.loads(plugin.handle({"kind": "done", "summary": helpers.SUMMARY}, "chat"))
        assert done["ok"] and done["declared"]
        assert so.get_outcome("chat")["kind"] == "done"
    finally:
        db.close()
