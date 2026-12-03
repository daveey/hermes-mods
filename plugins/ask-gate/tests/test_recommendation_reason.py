"""Tests for recommendation_reason validation and deterministic recommendation synthesis in ask-gate."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def _load_core():
    spec = importlib.util.spec_from_file_location("ask_gate_core_rec_test", PLUGIN_DIR / "core.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ask_gate_core_rec_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_recommendation_reason_validation_and_whitespace_normalization():
    core = _load_core()
    valid = {
        "ask_kind": "approval",
        "title": "Approve staging deploy",
        "situation": "Staging deploy is built and ready.",
        "tried": "Smoke tests passed in container.",
        "why_human": "Production-adjacent config gate.",
        "recommendation_reason": "  Reversible in 10s via rollback tag and unblocks 2 QA cards.  ",
    }
    assert core.structural_ask_gaps(valid) == []
    norm = core.validate_structural_ask(valid)
    assert norm["recommendation_reason"] == "Reversible in 10s via rollback tag and unblocks 2 QA cards."

    too_short = dict(valid, recommendation_reason="ok")
    gaps = core.structural_ask_gaps(too_short)
    assert any("recommendation_reason" in g for g in gaps)
    with pytest.raises(ValueError, match="recommendation_reason"):
        core.validate_structural_ask(too_short)


def test_synthesize_recommendation_covers_choices_and_zero_choice_asks():
    core = _load_core()
    decision_rec = core.synthesize_recommendation(
        {
            "ask_kind": "decision",
            "recommended_choice_id": "b",
            "choices": [
                {"id": "a", "label": "Option A", "consequence": "Slow"},
                {"id": "b", "label": "Option B", "consequence": "Zero downtime and reversible"},
            ],
        }
    )
    assert decision_rec == {
        "choice_id": "b",
        "label": "Option B",
        "why": "Zero downtime and reversible",
    }

    tty_rec = core.synthesize_recommendation(
        {
            "ask_kind": "user_terminal",
            "title": "Re-authenticate CLI",
            "why_human": "Token expired; requires TouchID.",
            "unblock_effect": "Run CLI login & resume",
        }
    )
    assert tty_rec["choice_id"] is None
    assert tty_rec["label"] == "Run CLI login & resume"
    assert "TouchID" in tty_rec["why"]

    decision_boilerplate = core.synthesize_recommendation(
        {
            "ask_kind": "decision",
            "title": "Resolve deployment overlap",
            "why_human": "Hold (human_decision) requires human action.",
            "recommendation": {
                "choice_id": None,
                "label": "Resolve deployment overlap",
                "why": "Required human step to unblock waiting work.",
            },
        }
    )
    assert decision_boilerplate == {
        "choice_id": None,
        "label": "Reply with guidance",
        "why": "Needs your short direction or override to unblock waiting work.",
    }

    handson_no_echo = core.synthesize_recommendation(
        {
            "ask_kind": "physical_step",
            "title": "Grant microphone access",
            "why_human": "macOS TCC requires Settings approval.",
        }
    )
    assert handson_no_echo == {
        "choice_id": None,
        "label": "Mark step done & unblock",
        "why": "macOS TCC requires Settings approval.",
    }
