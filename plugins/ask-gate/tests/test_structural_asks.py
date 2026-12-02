"""Tests for structural v1 ask validation and regex bypass in ask-gate."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def _load_pkg():
    spec = importlib.util.spec_from_file_location("ask_gate_test_struct_pkg", PLUGIN_DIR / "__init__.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ask_gate_test_struct_pkg"] = mod
    spec.loader.exec_module(mod)
    return mod


def _valid_structural_ask() -> dict:
    return {
        "card_id": "t_12345678",
        "ask_kind": "decision",
        "title": "Decide how to finish testing the Mac app fix (PR 1697)",
        "situation": "The Mac app idle-screen fix is merged and 3 of 4 checks passed; the final check needs a restart.",
        "tried": "Checked whether the test app was running and verified read-only state without restarting.",
        "why_human": "Allow a brief Desktop restart, or accept 3 of 4 checks.",
        "recommended_choice_id": "ship",
        "unblock_effect": "Runs one supervised test pass.",
        "archive_effect": "Closes card at 3 of 4 checks.",
        "choices": [
            {
                "id": "ship",
                "label": "Run supervised test",
                "value": "ship",
                "consequence": "Restarts Desktop once (~10 min, reversible)",
                "cost_estimate": "~10 min",
                "recommended": True,
                "choice_action": "release",
            },
            {
                "id": "drop",
                "label": "Accept 3 of 4 checks",
                "value": "drop",
                "consequence": "Closes card with documented gap ($0)",
                "cost_estimate": "$0",
                "recommended": False,
                "choice_action": "archive",
            },
        ],
        "context": {"pr_url": "https://github.com/Softmax-Universe/daveey-hermes/pull/1697"},
    }


def test_kanban_ask_human_and_structured_human_request_bypass_prose_regexes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("ASK_GATE_NO_PREWARM", "1")
    ag = _load_pkg()
    # Poison the LLM judge so we prove structural asks never need an LLM call or Checked:/Situation:/A) prose!
    monkeypatch.setattr(ag, "LLM", lambda *a, **kw: pytest.fail("must not call LLM judge for valid structural ask"))

    payload = _valid_structural_ask()
    # Notice: NO 'Situation:', NO 'Options:', NO 'A)', NO '(recommended)' label suffix, NO 'Tried:' prefix, NO 'Unblock ='!
    assert ag.unblock_card_quality.hit(payload) is None
    assert ag.ask_context.hit(payload) is None
    assert ag.replan.request_hit(payload) is None
    assert ag.merge_ask.hit(payload) is None

    # 1. Direct kanban_ask_human tool call passes cleanly.
    res_tool = ag.pre_tool_call("kanban_ask_human", payload, session_id="sess-struct-1")
    assert res_tool is None

    # 2. Structured human_request on kanban_block passes cleanly without legacy prose/evidence regexes.
    res_block = ag.pre_tool_call(
        "kanban_block",
        {"task_id": "t_12345678", "reason": "Blocked on human decision", "human_request": payload},
        session_id="sess-struct-1",
    )
    assert res_block is None


def test_structural_ask_rejects_missing_required_fields_and_invalid_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("ASK_GATE_NO_PREWARM", "1")
    ag = _load_pkg()

    # Empty situation / tried / why_human rejected structurally.
    bad_empty = {"ask_kind": "decision", "situation": "  ", "tried": "", "why_human": ""}
    res = ag.pre_tool_call("kanban_ask_human", bad_empty, session_id="sess-struct-2")
    assert res is not None and res["action"] == "block"
    assert "situation must be a non-empty string" in res["message"]
    assert "tried must be a non-empty string" in res["message"]
    assert "why_human must be a non-empty string" in res["message"]
    assert "Situation:" not in res["message"]

    # Fewer than 2 choices on decision ask rejected.
    one_choice = {**_valid_structural_ask(), "choices": [_valid_structural_ask()["choices"][0]]}
    res_one = ag.pre_tool_call("kanban_ask_human", one_choice, session_id="sess-struct-2")
    assert res_one is not None and "at least 2 options" in res_one["message"]

    # Choice missing consequence or != 1 recommended=True rejected.
    no_rec = {
        **_valid_structural_ask(),
        "recommended_choice_id": None,
        "choices": [
            {"id": "a", "label": "Opt A", "consequence": "", "recommended": False},
            {"id": "b", "label": "Opt B", "consequence": "Does B", "recommended": False},
        ],
    }
    res_norec = ag.pre_tool_call("kanban_ask_human", no_rec, session_id="sess-struct-2")
    assert res_norec is not None
    assert "choices[0] must have a non-empty consequence" in res_norec["message"]
    assert "recommended=True or recommended_choice_id" in res_norec["message"]

    # Mismatched recommended_choice_id rejected.
    bad_rec_id = {**_valid_structural_ask(), "recommended_choice_id": "nonexistent_id"}
    res_bad_rec = ag.pre_tool_call("kanban_ask_human", bad_rec_id, session_id="sess-struct-2")
    assert res_bad_rec is not None
    assert "recommended_choice_id 'nonexistent_id' does not match any choice id" in res_bad_rec["message"]

    # Choice-less 'decision' ask rejected even when choices key is omitted.
    decision_without_choices = {k: v for k, v in _valid_structural_ask().items() if k != "choices"}
    res_no_choices = ag.pre_tool_call("kanban_ask_human", decision_without_choices, session_id="sess-struct-2")
    assert res_no_choices is not None
    assert "choices must contain at least 2 options" in res_no_choices["message"]

    # Missing title or ask_kind on kanban_ask_human rejected.
    no_title_or_kind = {k: v for k, v in _valid_structural_ask().items() if k not in ("title", "ask_kind")}
    res_missing_meta = ag.pre_tool_call("kanban_ask_human", no_title_or_kind, session_id="sess-struct-2")
    assert res_missing_meta is not None
    assert "title must be a non-empty string" in res_missing_meta["message"]
    assert "ask_kind must be a non-empty string" in res_missing_meta["message"]

    # Choice missing id (even with label present) rejected.
    missing_choice_id = {
        **_valid_structural_ask(),
        "choices": [
            {"label": "Run supervised test", "consequence": "Restarts Desktop once", "recommended": True},
            {"id": "drop", "label": "Accept gap", "consequence": "Closes card", "recommended": False},
        ],
    }
    res_missing_id = ag.pre_tool_call("kanban_ask_human", missing_choice_id, session_id="sess-struct-2")
    assert res_missing_id is not None
    assert "choices[0] must have a non-empty id" in res_missing_id["message"]


def test_recommended_choice_id_without_per_choice_recommended_bool_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("ASK_GATE_NO_PREWARM", "1")
    ag = _load_pkg()
    monkeypatch.setattr(ag, "LLM", lambda *a, **kw: pytest.fail("must not call LLM judge"))

    payload = _valid_structural_ask()
    payload["recommended_choice_id"] = "ship"
    payload["choices"] = [
        {k: v for k, v in c.items() if k != "recommended"}
        for c in payload["choices"]
    ]
    assert ag.pre_tool_call("kanban_ask_human", payload, session_id="sess-struct-3") is None
