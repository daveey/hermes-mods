"""Regression tests for Aurora-only session inputs and reply-only brief projection."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PANEL_ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_project_brief_reply_only_without_choices_allows_free_text():
    brief = _load("_sp_test_brief_reply", "brief.py")
    projected = brief.project_brief(
        None,
        {
            "action": "Ask Eve S2 build + P1 prep needs re-scope against current Path A / Aurora state.",
            "interaction": "reply",
            "why_human": "Only you can: review and unblock or rescope this card.",
            "scope": "Ask Eve S2 build + P1 prep needs re-scope against current Path A / Aurora state.",
        },
        title="Ask Eve S2 build + P1 prep",
    )
    assert projected["allow_free_text"] is True
    assert projected["free_text_choice_id"] == "answer-text"
    assert projected["ask_kind"] == "question"


def test_inputs_read_uses_aurora_session_outcomes_when_state_db_conn_is_none(tmp_path):
    inputs = _load("_sp_test_inputs_aurora", "inputs.py")

    class FakeReader:
        home_context = None

        def state_db(self):
            return tmp_path / "state.db"

        def conn(self, _path):
            return None

        def _aurora_session_outcomes(self, ids):
            return {"sess-1": {"kind": "decision", "items": [{"card_id": "t_1"}]}} if "sess-1" in ids else {}

        def user_step_requests(self, _session, _lineage):
            return []

    out = inputs.read(FakeReader(), "sess-1", ["sess-1"])
    assert out["outcome_json"] == {"kind": "decision", "items": [{"card_id": "t_1"}]}
    assert "user-steps requests unavailable" not in out["input_errors"]
    assert "session outcome unavailable" not in out["input_errors"]


def test_panel_stamps_and_files_stamp_track_aurora_outcomes(tmp_path, monkeypatch):
    import types

    api = _load("_sp_test_plugin_api_aurora", "dashboard/plugin_api.py")
    readers = api.CoreReaders.__new__(api.CoreReaders)
    readers.home_context = None
    outcomes = {"sess-1": {"kind": "decision", "status": {"revision": 10}}}

    monkeypatch.setattr(readers, "state_db", lambda: tmp_path / "state.db")
    monkeypatch.setattr(readers, "conn", lambda _path: None)
    monkeypatch.setattr(readers, "_aurora_session_outcomes", lambda ids: {s: outcomes[s] for s in ids if s in outcomes})
    monkeypatch.setitem(
        sys.modules,
        "hermes_cli.aurora_sessions",
        types.SimpleNamespace(is_aurora_primary_enabled=lambda: True),
    )

    assert readers.panel_files_stamp() is None
    before_one = readers.panel_stamp("sess-1")
    before_many = readers.panel_stamps(["sess-1"])["sess-1"]
    assert before_one == before_many
    assert before_one[0] is not None

    outcomes["sess-1"] = {"kind": "waiting", "status": {"revision": 11}}
    after_one = readers.panel_stamp("sess-1")
    after_many = readers.panel_stamps(["sess-1"])["sess-1"]
    assert after_one == after_many
    assert after_one != before_one
