"""Retired ::user-step directive suppression without any user-steps package dependency."""
import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def directive(ids, s="current", t="Please choose."):
    esc = t.replace('"', "'").replace("{", "(").replace("}", ")")
    return f'::user-step{{id="{",".join(ids)}" s="{s}" t="{esc}"}}'


@pytest.fixture
def adapter():
    return load("exact_adapter_test", HERE / "user_step_lifecycle.py")


def blocked(result, reason):
    assert result["action"] == "block"
    assert result["reason"] == reason
    assert result["retry_message"] == result["message"]
    assert "not execution authorization" in result["message"]


@pytest.mark.parametrize("attempt", [0, 99])
def test_final_hook_reconciles_exact_directive_before_delivery(gate, monkeypatch, attempt):
    monkeypatch.setattr(gate, "_gate_eligible", lambda *a: True)
    draft = directive(["us_abcdef"], "foreign", "Choose a setting.")
    result = gate.pre_final_gate(session_id="current", final_response=draft, attempt=attempt, hold_budget=0)
    assert result and "replace" in result
    assert "::user-step" not in result["replace"]
    assert "authorization" in result["replace"]


@pytest.mark.parametrize("fault", ["history", "verdict"])
def test_exact_suppression_survives_unrelated_failures(gate, monkeypatch, fault):
    monkeypatch.setattr(gate, "_gate_eligible", lambda *a: True)

    def fail(*a, **k):
        raise ValueError("unrelated corrupt storage")

    monkeypatch.setattr(gate, "_user_msgs" if fault == "history" else "record_verdict", fail)
    draft = directive(["us_abcdef"], "current")
    held = gate.pre_final_gate(session_id="current", final_response=draft)
    assert held and held.get("hold") and "replace" not in held
    result = gate.pre_final_gate(session_id="current", final_response=draft, attempt=2)
    assert result and "replace" in result and "::user-step" not in result["replace"]


def test_valid_directive_is_retired_and_plain_prose_unmanaged(adapter):
    blocked(adapter.preflight({"session_id": "current", "draft": directive(["us_abcdef"])}), "user_step_retired")
    for draft in ["Please choose one.", '[[user-step id="us_abcdef" s="current"]]']:
        assert adapter.preflight({"session_id": "current", "draft": draft}) is None


@pytest.mark.parametrize("bad", ["us_ABCDEF", "us_abcde", "us_" + "a" * 33, " us_abcdef", "us_abcdef,", "../us_abcdef"])
def test_invalid_ids_are_not_normalized(adapter, bad):
    blocked(adapter.preflight({"session_id": "current", "draft": directive([bad])}), "user_step_unavailable")


def test_malformed_directive_is_held(adapter):
    blocked(adapter.preflight({"session_id": "current", "draft": '::user-step{id="us_abcdef"'}), "user_step_unavailable")


@pytest.mark.parametrize("bound", ["draft", "ids"])
def test_work_is_bounded(adapter, bound):
    draft = (directive(["us_abcdef"], "current", "x" * (256 * 1024)) if bound == "draft"
             else directive([f"us_{i:06x}" for i in range(129)], "current"))
    blocked(adapter.preflight({"session_id": "current", "draft": draft}), "user_step_unavailable")


def test_embedded_directive_text_is_not_another_identity(adapter):
    draft = directive(["us_abcdef"], "current", directive(["us_123456"], "current"))
    blocked(adapter.preflight({"session_id": "current", "draft": draft}), "user_step_retired")
