"""Tests for AuroraAsksClient.list_open_asks and recommendation enrichment for Attention Inbox."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load_aurora_asks():
    path = PANEL_ROOT / "aurora_asks.py"
    spec = importlib.util.spec_from_file_location("test_aurora_asks_inbox_mod", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["test_aurora_asks_inbox_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_list_open_asks_reads_v1_asks_and_enriches_recommendations():
    aa = _load_aurora_asks()
    client = aa.AuroraAsksClient(base_url="http://127.0.0.1:19999", api_token="tok")

    def fake_req(method, path, *, query=None, body=None):
        assert method == "GET" and path == "/v1/asks"
        return {
            "ok": True,
            "asks": [
                {
                    "id": "ask_1",
                    "session_id": "project_inbox_acme",
                    "card_id": "c_10",
                    "worker_session_id": "card_sess_c_10",
                    "ask_kind": "decision",
                    "title": "Select cache eviction policy",
                    "question": "Which eviction policy should we ship?",
                    "situation": "LRU vs LFU benchmarked.",
                    "tried": "Ran replay trace on 10k requests.",
                    "unblocks_count": 4,
                    "recommended_choice_id": "lru",
                    "recommendation_reason": "LRU uses 30% less memory with identical hit rate.",
                    "choices": [
                        {"id": "lru", "label": "Ship bounded LRU", "consequence": "Low memory, reversible", "recommended": True},
                        {"id": "lfu", "label": "Ship windowed LFU", "consequence": "Higher memory overhead"},
                    ],
                    "peek_messages": [{"role": "assistant", "content": "Benchmark complete.", "created_at": "2026-12-03T00:00:00Z"}],
                    "card": {"id": "c_10", "lane": "acme", "status": "blocked"},
                },
                {
                    "id": "card:c_20",
                    "session_id": "sess_20",
                    "card_id": "c_20",
                    "ask_kind": "user_terminal",
                    "title": "Refresh CLI SSO token",
                    "question": "Run CLI login",
                    "why_human": "Requires TouchID passkey.",
                    "unblock_effect": "Run CLI login & resume worker",
                    "choices": [],
                },
            ],
        }

    client._request = fake_req  # type: ignore[method-assign]
    asks = client.list_open_asks(profile="default", gateway="hub-1")
    assert len(asks) == 2

    first = asks[0]
    assert first["ask_id"] == "ask_1"
    assert first["worker_session_id"] == "card_sess_c_10"
    assert first["peek_session_id"] == "card_sess_c_10"
    assert first["unblocks_count"] == 4
    assert first["recommendation"]["choice_id"] == "lru"
    assert "30% less memory" in first["recommendation"]["why"]
    assert len(first["peek_messages"]) == 1

    second = asks[1]
    assert second["ask_id"] is None
    assert second["card_id"] == "c_20"
    assert second["recommendation"]["label"] == "Run CLI login & resume worker"
    assert "TouchID" in second["recommendation"]["why"]


def test_list_open_asks_falls_back_to_v1_state_on_404():
    aa = _load_aurora_asks()
    client = aa.AuroraAsksClient(base_url="http://127.0.0.1:19999", api_token="tok")

    def fake_req(method, path, *, query=None, body=None):
        if path == "/v1/asks":
            raise aa.AuroraAsksError(404, "Not found")
        assert path == "/v1/state"
        return {
            "cursor": 9,
            "sessions": [
                {
                    "identity": {"id": "s1", "title": "Repo Chat"},
                    "asks": [
                        {
                            "id": "ask_s1",
                            "session_id": "s1",
                            "question": "Approve PR #12?",
                            "state": "open",
                            "why_human": "Touches protected config.",
                            "choices": [{"id": "yes", "label": "Approve", "consequence": "Merges PR #12", "recommended": True}],
                        }
                    ],
                    "cards": [],
                }
            ],
            "open_cards": [
                {
                    "id": "c_orphan",
                    "owning_session_id": "hidden_sess",
                    "status": "blocked",
                    "block_kind": "human",
                    "red": True,
                    "title": "Grant disk permission",
                    "blocking_question": "Enable Full Disk Access",
                }
            ],
        }

    client._request = fake_req  # type: ignore[method-assign]
    asks = client.list_open_asks()
    assert [a["requestId"] for a in asks] == ["ask_s1", "card:c_orphan"]
    for a in asks:
        assert a["recommendation"]["label"]
        assert a["recommendation"]["why"]


def test_normalize_choice_binding_drops_unsupported_actions():
    aa = _load_aurora_asks()
    assert aa.normalize_choice_binding("opt_1", "answer") == ("opt_1", None)
    assert aa.normalize_choice_binding("opt_1", "decide") == ("opt_1", None)
    assert aa.normalize_choice_binding("opt_1", "release") == ("opt_1", "release")
    assert aa.normalize_choice_binding("__aurora_release__", "answer") == (None, "release")


def test_panel_recommendation_filters_boilerplate_and_never_echoes_title():
    aa = _load_aurora_asks()
    decision_panel = aa.to_panel_request(
        {
            "id": "ask_open_1",
            "card_id": "c_open_1",
            "ask_kind": "decision",
            "title": "Resolve deployment overlap",
            "question": "Resolve deployment overlap",
            "why_human": "Hold (human_decision) requires human action.",
            "choices": [],
            "recommendation": {
                "choice_id": None,
                "label": "Resolve deployment overlap",
                "why": "Required human step to unblock waiting work.",
                "action": "answer",
            },
        }
    )
    assert decision_panel["recommendation"] == {
        "choice_id": None,
        "label": "Reply with guidance",
        "why": "Needs your short direction or override to unblock waiting work.",
        "action": "open_nuance",
    }

    handson_panel = aa.to_panel_request(
        {
            "id": "ask_handson_1",
            "card_id": "c_handson_1",
            "ask_kind": "physical_step",
            "title": "Enable Screen Recording",
            "why_human": "macOS TCC requires System Settings toggle.",
            "choices": [],
        }
    )
    assert handson_panel["recommendation"] == {
        "choice_id": None,
        "label": "Mark step done & unblock",
        "why": "macOS TCC requires System Settings toggle.",
        "action": "release",
    }


def test_list_open_asks_skips_owning_session_only_holds_even_with_stale_human_block_kind():
    aa = _load_aurora_asks()
    client = aa.AuroraAsksClient(base_url="http://127.0.0.1:19999", api_token="tok")

    def fake_req(method, path, *, query=None, body=None):
        assert method == "GET"
        if path == "/v1/asks":
            raise aa.AuroraAsksError(404, "Not found")
        assert path == "/v1/state"
        return {
            "cursor": 10,
            "sessions": [],
            "open_cards": [
                {
                    "id": "c_vetter_only",
                    "owning_session_id": "project_inbox_general",
                    "status": "blocked",
                    "block_kind": "human",
                    "red": True,
                    "title": "Internal Repo Manager question",
                    "blocking_question": "Repo Manager question: internal routing",
                    "holds": [
                        {
                            "id": "h1",
                            "kind": "human_decision",
                            "state": "active",
                            "clear_authority": "owning_session",
                        }
                    ],
                },
                {
                    "id": "c_human_hold",
                    "owning_session_id": "s_human",
                    "status": "blocked",
                    "block_kind": "human",
                    "red": True,
                    "title": "Approve production deploy",
                    "blocking_question": "Approve production deploy?",
                    "holds": [
                        {
                            "id": "h2",
                            "kind": "human_decision",
                            "state": "active",
                            "clear_authority": "human",
                        }
                    ],
                },
            ],
        }

    client._request = fake_req  # type: ignore[method-assign]
    asks = client.list_open_asks()
    assert [a["requestId"] for a in asks] == ["card:c_human_hold"]


def test_extension_rationale_propagation_and_unvetted_retry_guard():
    aa = _load_aurora_asks()

    # 1. Unvetted circuit-breaker ask without extension rationale prefers 'release' and filters CB boilerplate
    unvetted = aa.to_panel_request(
        {
            "id": "ask_cb_unvetted",
            "card_id": "t_2dfefe",
            "ask_kind": "decision",
            "title": "CP-1 recovery implementation",
            "question": "Circuit breaker tripped: card reached max comments (25/25).",
            "why_human": "Circuit breaker tripped (max_comments_exceeded). Only you can extend caps/retry, release with guidance, or archive.",
            "choices": [
                {"id": "retry", "label": "Approve & extend caps (retry)", "choice_action": "retry"},
                {"id": "release", "label": "Release with guidance", "choice_action": "release"},
                {"id": "archive", "label": "Archive", "choice_action": "archive"},
            ],
        }
    )
    assert unvetted["recommendation"]["choice_id"] == "release"
    assert "Circuit breaker tripped" not in unvetted["recommendation"]["why"]

    # 2. Justified extension ask preserves what_changes and why_extend_over_alternatives
    justified = aa.to_panel_request(
        {
            "id": "ask_cb_justified",
            "card_id": "t_5134",
            "ask_kind": "decision",
            "title": "Cron Aurora cutover",
            "question": "Extend max_runs 10 -> 20?",
            "why_human": "Only a human actor can extend caps or clear a max_runs circuit-breaker hold.",
            "recommended_choice_id": "retry",
            "context": {
                "what_changes": "Next run addresses the P2 review comment on commit a0254dde.",
                "why_extend_over_alternatives": "Finishes PR #5134 in 1 pass on its existing branch instead of re-cloning.",
            },
            "choices": [
                {"id": "retry", "label": "Approve & extend caps (retry)", "choice_action": "retry", "recommended": True},
                {"id": "release", "label": "Release with guidance", "choice_action": "release"},
            ],
        }
    )
    assert justified["what_changes"] == "Next run addresses the P2 review comment on commit a0254dde."
    assert justified["why_extend_over_alternatives"].startswith("Finishes PR #5134")
    assert justified["recommendation"]["choice_id"] == "retry"
    assert justified["recommendation"]["why"].startswith("Finishes PR #5134")
    assert justified["recommendation"]["what_changes"].startswith("Next run addresses")


def test_normalize_aurora_ask_derives_ask_source_provenance():
    aa = _load_aurora_asks()

    vetter_ask = aa.normalize_attention_ask(
        {
            "id": "ask_vetter_1",
            "card_id": "t_vet1",
            "title": "Vetter escalated",
            "question": "Approve rollout?",
            "context": {"vetter_rationale": "Checked PR and tests; needs human go-ahead."},
        }
    )
    assert vetter_ask["ask_source"] == "vetter"

    system_ask = aa.normalize_attention_ask(
        {
            "id": "turn_failed:sess_1",
            "session_id": "sess_1",
            "ask_kind": "turn_failed",
            "title": "Failed turn",
            "question": "Acknowledge?",
            "context": {"materialized": True},
        }
    )
    assert system_ask["ask_source"] == "system"

    worker_ask = aa.normalize_attention_ask(
        {
            "id": "ask_worker_1",
            "card_id": "t_work1",
            "title": "Worker decision",
            "question": "Pick option A or B?",
        }
    )
    assert worker_ask["ask_source"] == "worker"



