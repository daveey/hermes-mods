"""Retired answers cannot escape through structured rather than final asks."""
import pytest

ASK = "Could you approve the Example deployment?"


def test_retired_answer_blocks_clarify_surface(gate):
    gate.ledger().add(ASK, "The step was completed.", session="origin")
    result = gate.pre_tool_call(tool_name="clarify", args={"questions": [{"question": ASK}]}, session_id="origin")
    assert result and result["action"] == "block"
    assert "retired" in result["message"].lower()


def test_unknown_retirement_source_holds_ask_but_not_read(gate, monkeypatch):
    def unavailable():
        raise OSError("private storage failure")
    monkeypatch.setattr(gate, "ledger", unavailable)
    result = gate.pre_tool_call(tool_name="clarify", args={"questions": [{"question": ASK}]}, session_id="origin")
    assert result and result["action"] == "block"
    assert "private storage failure" not in result["message"]
    assert gate.pre_tool_call(tool_name="read_file", args={"path": "report.txt"}, session_id="origin") is None


def test_retirement_is_not_global_and_operational_parking_survives(gate):
    gate.ledger().add(ASK, "The step was completed.", session="origin")
    assert gate.pre_tool_call(tool_name="clarify", args={"questions": [{"question": ASK}]}, session_id="other") is None
    assert gate.pre_tool_call(tool_name="kanban_block", args={"kind": "transient", "reason": ASK}, session_id="origin") is None
