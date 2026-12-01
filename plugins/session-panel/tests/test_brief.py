"""Shared brief parsing uses synthetic, public-safe requests only."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("test_session_panel_brief", Path(__file__).parents[1] / "brief.py")
brief = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(brief)


def test_scope_options_and_recommendation():
    parsed = brief.parse_brief({"scope": (
        "Situation: The service is stopped and needs a decision.\nOptions:\n"
        "B) Wait: no restart today\nD) Restart — takes one minute\n"
        "Recommend: D because it restores the service."),
        "why_human": "Tried: checked the logs. Only you can: approve the restart."})
    assert parsed["situation"] == "The service is stopped and needs a decision."
    assert parsed["options"] == [
        {"letter": "B", "name": "Wait", "detail": "No restart today"},
        {"letter": "D", "name": "Restart", "detail": "Takes one minute"}]
    assert parsed["recommend_letter"] == "D"
    assert parsed["reason"] == "it restores the service."
    assert parsed["only_you"] == "Only you can: approve the restart."
    assert parsed["tried"] == "checked the logs."


def test_choice_labels_keep_their_own_letters_not_positions():
    parsed = brief.parse_brief({"choices": [
        {"label": "D: Restart (recommended)", "value": "restart"},
        {"label": "B: Wait", "value": "wait"}]})
    assert parsed["options"] == [
        {"letter": "D", "name": "Restart", "detail": ""},
        {"letter": "B", "name": "Wait", "detail": ""}]
    assert parsed["recommend_letter"] == "D"


def test_unlettered_choices_use_user_steps_positional_badges():
    parsed = brief.parse_brief({"choices": [{"label": "Wait", "value": "wait"}]})
    assert parsed["options"] == [{"letter": "A", "name": "Wait", "detail": ""}]
    assert parsed["recommend_letter"] == ""


@pytest.mark.parametrize("recommend,letter,reason", [
    ("Option B — lower cost", "B", "lower cost"),
    ("A, B both work", "", "A, B both work"),
    ("A and B both work", "", "A and B both work"),
    ("I recommend B", "", "I recommend B"),
    ("Roll back because it is safe", "", "Roll back because it is safe"),
])
def test_recommendation_only_accepts_a_single_leading_letter(recommend, letter, reason):
    parsed = brief.parse_brief({"scope": "Recommend: " + recommend})
    assert (parsed["recommend_letter"], parsed["reason"]) == (letter, reason)


@pytest.mark.parametrize("why,line,tried", [
    ("Only you can: sign in.", "Only you can: sign in.", ""),
    ("Tried: checked twice.", "Agent tried: checked twice.", ""),
    ("Needs your password; only you can sign in.", "Why you: Needs your password; only you can sign in.", ""),
    ("", "", ""),
])
def test_why_split(why, line, tried):
    parsed = brief.parse_brief({"why_human": why})
    assert parsed["only_you"] == line
    assert parsed["tried"] == tried


def test_sections_compatibility_and_contract_stops():
    scope = ("## Situation\r\nThe service stopped after a failed update.\r\n"
             "- Options:\n- A) Apply plan B: restart\n1. stop\n2. start\n- B) Wait\n"
             "- Recommend: A - restores the service quickly.\nDEVICE: test device")
    parts = brief.sections(scope)
    assert parts["recommend"] == "A - restores the service quickly."
    assert brief.options(parts["options"]) == ["A) Apply plan B: restart 1. stop 2. start", "B) Wait"]


def test_empty_and_wrong_type_inputs():
    for value in (None, "", [], {}):
        parsed = brief.parse_brief(value)
        assert parsed["situation"] == ""
        assert parsed["options"] == []
        assert parsed["only_you"] == ""


def test_structured_brief_projection_and_free_text_stripping():
    req = {
        "requestId": "req-1",
        "revision": 2,
        "state": "open",
        "kind": "choice",
        "title": "Pick deploy target",
        "owner": {"gatewayId": "hub", "profile": "default", "storedSessionId": "s1"},
        "scope": {"complete": True, "markdown": "Old raw scope text"},
        "choices": [
            {"id": "answer-0", "label": "Canary first", "effect": "answer"},
            {"id": "answer-1", "label": "Full fleet", "effect": "answer"},
            {"id": "answer-text", "label": "Answer in your own words", "effect": "answer"},
        ],
        "brief": {
            "version": 1,
            "ask_kind": "decision",
            "context": "Staging passed 100% of checks; ready to choose rollout blast radius.",
            "tried": "Checked staging logs and latency p95 (<20ms).",
            "why_you": "Only you can approve production rollout risk.",
            "options": [
                {
                    "choice_id": "answer-0",
                    "letter": "A",
                    "label": "Canary first",
                    "consequence": "10% traffic for 15m; instant rollback.",
                    "recommended": True,
                },
                {
                    "choice_id": "answer-1",
                    "letter": "B",
                    "label": "Full fleet",
                    "consequence": "100% traffic immediately; faster but wider blast radius.",
                    "recommended": False,
                },
            ],
            "recommendation": {
                "choice_id": "answer-0",
                "letter": "A",
                "reason": "Reversible with minimal blast radius.",
            },
            "if_skipped": "Deploy remains paused on staging.",
        },
    }
    proj = brief.project_brief(req, {}, title=req["title"])
    assert proj["ask_kind"] == "decision"
    assert proj["situation"] == "Staging passed 100% of checks; ready to choose rollout blast radius."
    assert proj["why_you"] == "Only you can approve production rollout risk."
    assert proj["tried"] == "Checked staging logs and latency p95 (<20ms)."
    assert proj["if_skipped"] == "Deploy remains paused on staging."
    assert proj["allow_free_text"] is True
    assert proj["free_text_choice_id"] == "answer-text"
    assert proj["free_text_label"] == "Answer in your own words"
    # Synthetic answer-text choice must NOT appear in options.
    assert [o["choice_id"] for o in proj["options"]] == ["answer-0", "answer-1"]
    assert proj["options"][0]["consequence"] == "10% traffic for 15m; instant rollback."
    assert proj["options"][0]["detail"] == "10% traffic for 15m; instant rollback."
    assert proj["options"][0]["recommended"] is True
    assert proj["options"][0]["reason"] == "Reversible with minimal blast radius."


def test_input_only_ask_strips_answer_text_extracts_questions_and_inline_context():
    import importlib.util as _ilu
    model_spec = _ilu.spec_from_file_location("test_session_panel_model_brief", Path(__file__).parents[1] / "model.py")
    panel_model = _ilu.module_from_spec(model_spec)
    model_spec.loader.exec_module(panel_model)

    req = {
        "requestId": "us_da1b4dd8c8",
        "revision": 1,
        "state": "open",
        "kind": "input",
        "title": "Confirm naming for the new report",
        "owner": {"gatewayId": "hub", "profile": "default", "storedSessionId": "s1"},
        "scope": {
            "complete": True,
            "markdown": (
                "Confirm naming for the new report\n\n"
                "We built the weekly digest pipeline and need two naming choices before publishing.\n"
                "1. What title should appear at the top of the report?\n"
                "2. Which Slack channel should receive the Monday summary?\n"
            ),
        },
        "choices": [{"id": "answer-text", "label": "Answer in your own words", "effect": "answer"}],
    }
    row = panel_model.ask({}, req)
    assert row["ask_kind"] == "question"
    assert row["options"] == []  # Never fake [A] Answer in your own words | Choose A
    assert row["allow_free_text"] is True
    assert row["free_text_choice_id"] == "answer-text"
    assert row["situation"] == "We built the weekly digest pipeline and need two naming choices before publishing."
    assert row["questions"] == [
        "What title should appear at the top of the report?",
        "Which Slack channel should receive the Monday summary?",
    ]
    assert row["situation"] not in row["details"]
    withdraw = next((a for a in row["actions"] if a["kind"] == "withdraw"), None)
    assert withdraw == {
        "kind": "withdraw",
        "label": "Not needed",
        "request_id": "us_da1b4dd8c8",
        "revision": 1,
        "owner": req["owner"],
    }


def test_kanban_aliased_ask_omits_withdraw_and_exposes_brief_gaps():
    import importlib.util as _ilu
    model_spec = _ilu.spec_from_file_location("test_session_panel_model_brief2", Path(__file__).parents[1] / "model.py")
    panel_model = _ilu.module_from_spec(model_spec)
    model_spec.loader.exec_module(panel_model)

    req = {
        "requestId": "req-k",
        "revision": 1,
        "state": "open",
        "kind": "choice",
        "title": "Card ask",
        "owner": {"gatewayId": "hub", "profile": "default", "storedSessionId": "s1"},
        "scope": {"complete": True, "markdown": "Plain context without Situation header."},
        "aliases": [{"type": "kanban", "id": "t_123", "gatewayId": "hub", "profile": "default", "board": "default"}],
        "brief_gaps": ["missing_consequences"],
        "choices": [{"id": "c0", "label": "Ship it", "effect": "answer"}, {"id": "c1", "label": "Hold", "effect": "answer"}],
    }
    row = panel_model.ask({}, req)
    assert row["situation"] == "Plain context without Situation header."
    assert row["details"] == []  # Not duplicated verbatim into details
    assert row["brief_gaps"] == ["missing_consequences"]
    assert not any(a["kind"] == "withdraw" for a in row["actions"])
