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


def test_synthesize_situation_extracts_human_step_from_inline_contract_prose():
    scope = (
        "DEVICE: Test Phone, Sample App. "
        "HUMAN_STEP: Unlock and open Sample App online once (~30 seconds) to deliver the existing probe log; "
        "do not start another capture yet. "
        "Tried: all shipped telemetry and direct device reads. "
        "Only you can unlock the phone."
    )
    projected = brief.project_brief(
        None,
        {
            "action": "Sample capture step 0: probe on Test Phone",
            "interaction": "reply",
            "why_human": "Only you can unlock the phone.",
            "scope": scope,
        },
        title="Sample capture step 0: probe on Test Phone",
    )
    assert projected["situation"] == (
        "Unlock and open Sample App online once (~30 seconds) to deliver the existing probe log; "
        "do not start another capture yet."
    )
    assert projected["only_you"] == "Only you can: unlock the phone."


def test_synthesize_situation_multiline_contract_and_dedup_fallbacks():
    multiline = "DEVICE: ring\nHUMAN_STEP: Plug the charger in\nOBSERVATION: ble scan sees ring\nEVIDENCE: scan.log"
    assert brief.synthesize_situation(multiline, title="Charge device") == "Plug the charger in"
    # When title already equals HUMAN_STEP, avoid duplication and surface OBSERVATION instead.
    assert brief.synthesize_situation(multiline, title="Plug the charger in") == "ble scan sees ring"
    # Completed HUMAN_STEP falls back to OBSERVATION.
    done_step = "DEVICE: ring\nHUMAN_STEP: done (recorded at 09:05)\nOBSERVATION: 24 h normal use"
    assert brief.synthesize_situation(done_step, title="Ring check") == "24 h normal use"
    # Inline HUMAN_STEP stops before colonless 'Only you can ...'.
    colonless = "DEVICE: phone. HUMAN_STEP: Tap Allow on the prompt. Only you can tap Allow."
    assert brief.synthesize_situation(colonless, title="Approve prompt") == "Tap Allow on the prompt."
    # Prose before DEVICE: preserves existing prefix-only behavior.
    prefixed = "Service stopped after deploy.\nDEVICE: test device\nHUMAN_STEP: Tap Restart"
    assert brief.synthesize_situation(prefixed, title="Restart") == "Service stopped after deploy."
    # Bare DEVICE: without HUMAN_STEP or OBSERVATION remains empty.
    assert brief.synthesize_situation("DEVICE: test device", title="Test") == ""


def test_project_structural_ask_splits_tried_prefix_without_double_prefix():
    with_only_you = brief.project_brief(
        {
            "ask_kind": "physical_step",
            "situation": "Panel needs verification.",
            "why_human": "Tried: checked logs. Only you can: select the chat.",
        },
        {},
        title="Verify panel",
    )
    assert with_only_you["only_you"] == "Only you can: select the chat."
    assert with_only_you["tried"] == "checked logs."

    tried_only = brief.project_brief(
        {
            "ask_kind": "physical_step",
            "situation": "Panel needs verification.",
            "why_human": "Tried: passive read succeeded; unrelated chat shown.",
        },
        {},
        title="Verify panel",
    )
    assert tried_only["only_you"] == "Agent tried: passive read succeeded; unrelated chat shown."
    assert tried_only["tried"] == ""
