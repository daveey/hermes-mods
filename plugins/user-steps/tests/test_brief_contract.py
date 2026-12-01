"""Unit tests for the shared ActionRequest v2 brief contract, hollow meta-reference
guards, prior-step hydration, Kanban mirror briefs, and non-collapsing chat prose."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load("brief_test_core", "core.py")
chat = _load("brief_test_chat", "chat.py")
km = _load("brief_test_km", "kanban_mirror.py")

OWNER = {
    "gatewayId": "test-gw",
    "profile": "default",
    "storedSessionId": "20261130_004500_rr23c1",
}


def _llm(payload: dict):
    raw = json.dumps(payload)
    return lambda _sys, _usr: raw


def _init_kanban_db(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            session_id TEXT,
            human_request TEXT,
            idempotency_key TEXT
        );
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            kind TEXT,
            payload TEXT
        );
        CREATE TABLE task_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            author TEXT,
            body TEXT
        );
        CREATE TABLE kanban_notify_subs (
            task_id TEXT,
            platform TEXT,
            chat_id TEXT,
            notifier_profile TEXT,
            created_at INTEGER
        );
        """
    )
    c.commit()
    return c


def _init_state_db(path: Path, session_id: str) -> None:
    c = sqlite3.connect(path)
    c.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            parent_session_id TEXT,
            end_reason TEXT,
            source TEXT
        );
        """
    )
    c.execute("INSERT INTO sessions VALUES (?, NULL, NULL, 'desktop')", (session_id,))
    c.commit()
    c.close()


# ---- 1. BB-1502 hollow meta-reference regressions --------------------------------------------------------

def test_bb1502_standalone_hollow_meta_reference_never_publishes_open_or_collapses(tmp_path: Path):
    """Status recap mentioning 'two answers about the 5:58 PM ring recording' without
    stating the actual questions must NOT mint an open 'Answer in your own words' card
    and must NOT collapse the chat prose into ::user-step."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    ledger = core.Ledger(tmp_path / "ledger")
    reply = (
        "BB-1502 is still blocked on your reply. "
        "It needs your two answers about the 5:58 PM ring recording (BB-1502)."
    )
    span = "It needs your two answers about the 5:58 PM ring recording (BB-1502)."
    llm = _llm({
        "steps": [{
            "text": "Answer the two questions about the 5:58 PM ring recording (BB-1502)",
            "kind": "input",
            "verbatim_span": span,
            "options": [],
        }],
        "resolved": [],
        "repeats": [],
        "elsewhere": [],
    })
    out = core.process_reply(
        reply,
        OWNER["storedSessionId"],
        user_msg="What's the status of BB-1502?",
        llm=llm,
        ledger=ledger,
        framed=True,
        action_store=store,
        action_owner=OWNER,
    )
    reqs = store.requests(OWNER)
    assert len(reqs) == 1
    req = reqs[0]
    assert req["state"] == "needs_context"
    assert req["scope"]["complete"] is False
    assert "hollow_meta_reference" in (req.get("brief_gaps") or [])
    assert "missing_questions" in (req.get("brief_gaps") or [])
    assert req["brief"]["questions"] == []
    # Prose MUST NOT be collapsed into ::user-step / Decision reference.
    assert out["text"] is None or "::user-step" not in out["text"]
    assert chat.can_collapse_reply_block(req) is False


def test_bb1502_hollow_recap_deduplicates_as_repeat_when_open_step_has_real_questions(tmp_path: Path):
    """When an open step in the same session already holds the two literal BB-1502
    questions, a later recap 'It needs your two answers about the 5:58 PM ring recording'
    is treated as a repeat and does NOT mint a second hollow tile."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    ledger = core.Ledger(tmp_path / "ledger")
    first_reply = (
        "I checked the 5:58 PM ring recording for BB-1502 and need two quick answers before filing the fix:\n"
        "1. Did the doorbell chime sound inside the kitchen at 5:58 PM?\n"
        "2. Should we keep the full 45-second clip or trim the silent tail?\n"
        "If skipped, BB-1502 stays paused until you reply."
    )
    first_llm = _llm({
        "steps": [{
            "text": "Confirm two details about the 5:58 PM ring recording (BB-1502)",
            "kind": "input",
            "verbatim_span": first_reply,
            "context": "Checking the 5:58 PM ring recording for BB-1502 before filing the fix.",
            "questions": [
                "Did the doorbell chime sound inside the kitchen at 5:58 PM?",
                "Should we keep the full 45-second clip or trim the silent tail?",
            ],
            "if_skipped": "BB-1502 stays paused until you reply.",
            "options": [],
        }],
        "resolved": [],
        "repeats": [],
        "elsewhere": [],
    })
    out1 = core.process_reply(
        first_reply,
        OWNER["storedSessionId"],
        user_msg="Check BB-1502",
        llm=first_llm,
        ledger=ledger,
        framed=True,
        action_store=store,
        action_owner=OWNER,
    )
    assert len(store.requests(OWNER)) == 1
    assert store.requests(OWNER)[0]["state"] == "open"
    assert out1["text"] is not None and "::user-step{" in out1["text"]

    # Turn 2: hollow status recap mentioning the two answers without repeating the questions.
    recap = "Quick update: BB-1502 still needs your two answers about the 5:58 PM ring recording."
    recap_llm = _llm({
        "steps": [{
            "text": "Answer the two questions about the 5:58 PM ring recording (BB-1502)",
            "kind": "input",
            "verbatim_span": recap,
            "options": [],
        }],
        "resolved": [],
        "repeats": [],
        "elsewhere": [],
    })
    out2 = core.process_reply(
        recap,
        OWNER["storedSessionId"],
        user_msg="Any update?",
        llm=recap_llm,
        ledger=ledger,
        framed=True,
        action_store=store,
        action_owner=OWNER,
    )
    # Still only the 1 original open request — no duplicate hollow card minted!
    assert len(store.requests(OWNER)) == 1
    assert out2["steps"] == []
    assert any(d["reason"] == "hollow_meta_reference_repeat" for d in out2["diagnostics"]["publication_drops"])


def test_bb1502_hollow_recap_hydrates_from_recent_prior_step(tmp_path: Path):
    """If the original step with the two literal questions was recently closed/resolved
    in the ledger and a follow-up turn writes a hollow meta-reference, hydrate the missing
    questions and context from that prior step instead of minting an empty card."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    ledger = core.Ledger(tmp_path / "ledger")
    prior_para = (
        "Before trimming the 5:58 PM ring recording (BB-1502), please confirm:\n"
        "1. Did you hear the indoor chime at 5:58 PM?\n"
        "2. Keep full 45s clip or trim the silent tail?"
    )
    with ledger.edit(OWNER["storedSessionId"]) as d:
        d["steps"].append({
            "id": "us_prior1502",
            "text": "Confirm two details for BB-1502 ring recording",
            "kind": "input",
            "status": "resolved",
            "withdrawn": True,
            "session": OWNER["storedSessionId"],
            "verbatim_span": prior_para,
            "paragraph": prior_para,
            "context": "Need confirmation before trimming the 5:58 PM ring recording for BB-1502.",
            "questions": [
                "Did you hear the indoor chime at 5:58 PM?",
                "Keep full 45s clip or trim the silent tail?",
            ],
            "options": [],
            "created": 1_800_000_000.0,
        })

    recap = "Please answer the two questions about the 5:58 PM ring recording (BB-1502)."
    recap_llm = _llm({
        "steps": [{
            "text": "Answer the two questions about the 5:58 PM ring recording (BB-1502)",
            "kind": "input",
            "verbatim_span": recap,
            "options": [],
        }],
        "resolved": [],
        "repeats": [],
        "elsewhere": [],
    })
    core.process_reply(
        recap,
        OWNER["storedSessionId"],
        user_msg="Remind me what BB-1502 needs",
        llm=recap_llm,
        ledger=ledger,
        framed=True,
        action_store=store,
        action_owner=OWNER,
    )
    reqs = store.requests(OWNER)
    assert len(reqs) == 1
    req = reqs[0]
    assert req["state"] == "open"
    assert req["brief"]["ask_kind"] == "question"
    assert req["brief"]["questions"] == [
        "Did you hear the indoor chime at 5:58 PM?",
        "Keep full 45s clip or trim the silent tail?",
    ]
    assert "BB-1502" in req["brief"]["context"]
    assert chat.can_collapse_reply_block(req) is True


# ---- 2. Concrete multi-question input ask ---------------------------------------------------------------

def test_concrete_multi_question_input_populates_full_brief_deterministically(tmp_path: Path):
    """Even when the extractor returns only the legacy fields (no extra brief keys),
    deterministic parsing extracts ask_kind='question', context, literal questions[],
    and if_skipped."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    reply = (
        "The webhook replay worker is blocked on missing customer details.\n"
        "1. Which environment should receive the replay?\n"
        "2. What cutoff timestamp should we stop at?\n"
        "If skipped, the replay job stays paused."
    )
    step = {
        "id": "us_qmulti",
        "text": "Provide replay environment and cutoff timestamp",
        "kind": "input",
        "status": "open",
        "session": OWNER["storedSessionId"],
        "verbatim_span": reply,
        "paragraph": reply,
        "options": [],
    }
    req = store.migrate_step(OWNER, step)
    assert req["state"] == "open"
    brief = req["brief"]
    assert brief["version"] == 1
    assert brief["ask_kind"] == "question"
    assert "webhook replay worker is blocked" in brief["context"]
    assert brief["questions"] == [
        "Which environment should receive the replay?",
        "What cutoff timestamp should we stop at?",
    ]
    assert "stays paused" in brief["if_skipped"]
    assert chat.can_collapse_reply_block(req) is True


def test_simple_direct_question_remains_open_and_valid(tmp_path: Path):
    """Preserve valid simple questions like 'What port should I use?'."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    step = {
        "id": "us_port",
        "text": "What port should I use?",
        "kind": "input",
        "status": "open",
        "session": OWNER["storedSessionId"],
        "verbatim_span": "What port should I use?",
        "paragraph": "What port should I use?",
        "options": [],
    }
    req = store.migrate_step(OWNER, step)
    assert req["state"] == "open"
    assert req["brief"]["ask_kind"] == "question"
    assert req["brief"]["questions"] == ["What port should I use?"]
    assert not req.get("brief_gaps")
    assert chat.can_collapse_reply_block(req) is True


# ---- 3. Decision (choose) asks: rich options, consequences, recommendation, and bare choice guard -------

def test_decision_ask_rich_options_consequences_and_recommendation(tmp_path: Path):
    """Rich extractor options ({label, consequence, recommended}) + recommend_reason
    populate both choices[].explain/recommended and brief.options/recommendation."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    ledger = core.Ledger(tmp_path / "ledger")
    reply = (
        "The staging database migration needs a rollout mode. Which rollout mode should I use?\n"
        "A) Blue-green cutover: Zero downtime, costs ~$4 extra for 1h, fully reversible.\n"
        "B) In-place migrate: 2-minute write lock, $0 extra cost, harder to roll back.\n"
        "Recommend: A - zero downtime with cheap rollback."
    )
    llm = _llm({
        "steps": [{
            "text": "Choose staging database migration mode",
            "kind": "choose",
            "verbatim_span": reply,
            "context": "The staging database migration needs a rollout mode before tonight's deploy.",
            "tried": "Verified the schema diff is backwards-compatible on read replicas.",
            "why_you": "Picking downtime vs $4 extra cloud spend requires your call.",
            "options": [
                {
                    "label": "Blue-green cutover",
                    "consequence": "Zero downtime, costs ~$4 extra for 1h, fully reversible.",
                    "recommended": True,
                },
                {
                    "label": "In-place migrate",
                    "consequence": "2-minute write lock, $0 extra cost, harder to roll back.",
                    "recommended": False,
                },
            ],
            "recommend_reason": "Zero downtime with cheap rollback.",
            "if_skipped": "Migration waits until you choose.",
        }],
        "resolved": [],
        "repeats": [],
        "elsewhere": [],
    })
    core.process_reply(
        reply,
        OWNER["storedSessionId"],
        user_msg="Run the staging migration",
        llm=llm,
        ledger=ledger,
        framed=True,
        action_store=store,
        action_owner=OWNER,
    )
    reqs = store.requests(OWNER)
    assert len(reqs) == 1
    req = reqs[0]
    assert req["state"] == "open"
    brief = req["brief"]
    assert brief["version"] == 1
    assert brief["ask_kind"] == "decision"
    assert "rollout mode" in brief["context"]
    assert "read replicas" in brief["tried"]
    assert "cloud spend" in brief["why_you"]
    assert len(brief["options"]) == 2
    assert brief["options"][0]["letter"] == "A"
    assert brief["options"][0]["label"] == "Blue-green cutover"
    assert "Zero downtime" in brief["options"][0]["consequence"]
    assert brief["options"][0]["recommended"] is True
    assert brief["options"][1]["letter"] == "B"
    assert "write lock" in brief["options"][1]["consequence"]
    assert brief["options"][1]["recommended"] is False
    assert brief["recommendation"] == {
        "choice_id": brief["options"][0]["choice_id"],
        "letter": "A",
        "reason": "Zero downtime with cheap rollback.",
    }
    assert "Migration waits" in brief["if_skipped"]
    assert chat.can_collapse_reply_block(req) is True


def test_decision_ask_plain_string_options_parses_consequences_and_recommendation(tmp_path: Path):
    """Backwards compatibility: plain string options:['...'] still parses per-option
    consequences and recommendation from markdown prose."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    para = (
        "Production alerts are noisy on the legacy bucket.\n"
        "- A) Archive bucket (recommended): Stops alert noise, keeps 30-day restore window.\n"
        "- B) Keep active: Alerts continue daily at $12/mo.\n"
        "Recommend: A - stops noise safely with a 30-day restore window."
    )
    step = {
        "id": "us_plain_choose",
        "text": "Decide what to do with the legacy bucket",
        "kind": "choose",
        "status": "open",
        "session": OWNER["storedSessionId"],
        "verbatim_span": para,
        "paragraph": para,
        "options": ["Archive bucket", "Keep active"],
    }
    req = store.migrate_step(OWNER, step)
    assert req["state"] == "open"
    brief = req["brief"]
    assert brief["ask_kind"] == "decision"
    assert brief["options"][0]["consequence"].startswith("Stops alert noise")
    assert brief["options"][0]["recommended"] is True
    assert brief["options"][1]["consequence"].startswith("Alerts continue")
    assert brief["recommendation"]["letter"] == "A"
    assert "30-day restore window" in brief["recommendation"]["reason"]


def test_bare_choice_without_context_or_consequences_flags_needs_context(tmp_path: Path):
    """A choice ask with >=2 options where none have consequences and there is no
    context must be marked needs_context with brief_gaps and never collapsed."""
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    step = {
        "id": "us_bare_choice",
        "text": "Pick one",
        "kind": "choose",
        "status": "open",
        "session": OWNER["storedSessionId"],
        "verbatim_span": "Alpha or Beta",
        "paragraph": "Alpha or Beta",
        "options": ["Alpha", "Beta"],
    }
    req = store.migrate_step(OWNER, step)
    assert req["state"] == "needs_context"
    assert req["scope"]["complete"] is False
    gaps = req.get("brief_gaps") or []
    assert "missing_option_consequences" in gaps
    assert "missing_context" in gaps
    assert chat.can_collapse_reply_block(req) is False


# ---- 4. Kanban-mirrored card asks populate brief --------------------------------------------------------

def test_kanban_mirror_card_ask_populates_full_brief(tmp_path: Path, monkeypatch):
    """Kanban-mirrored card asks with Tried/Situation/Options/Recommend populate brief
    with context, tried, why_you, per-option consequences, and recommendation."""
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")

    state_db = tmp_path / "state.db"
    _init_state_db(state_db, OWNER["storedSessionId"])
    kanban_db = tmp_path / "kanban.db"
    c = _init_kanban_db(kanban_db)
    hr = {
        "action": "Choose whether to upgrade the worker pool disk now.",
        "interaction": "reply",
        "why_human": "Tried: pruned old docker layers (freed 8 GB). Only you can approve the $18/mo EBS resize.",
        "scope": (
            "Situation: Worker root volume is at 92% and builds will fail within 24 hours.\n"
            "Options:\n"
            "A) Resize to 400 GB (recommended): Adds $18/mo, zero downtime, unblocks builds immediately.\n"
            "B) Leave at 200 GB: $0 cost, builds will fail once disk hits 100%.\n"
            "Recommend: A - avoids build outage for $18/mo with zero downtime."
        ),
        "choices": [
            {"label": "A: Resize to 400 GB (recommended)", "value": "resize"},
            {"label": "B: Leave at 200 GB", "value": "leave"},
        ],
    }
    c.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,NULL)",
        (
            "t_disk_001",
            "Resize worker pool disk",
            "blocked",
            OWNER["storedSessionId"],
            json.dumps(hr),
        ),
    )
    c.execute("INSERT INTO task_events(id,task_id,kind) VALUES (1,'t_disk_001','blocked')")
    c.commit()
    c.close()

    from contextlib import contextmanager
    from types import SimpleNamespace

    def _connect(path):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _write_txn(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    api = SimpleNamespace(
        connect=_connect,
        write_txn=_write_txn,
        add_comment=lambda conn, tid, author, body: None,
        unblock_task=lambda conn, tid, **kw: True,
        archive_task=lambda conn, tid, **kw: True,
    )

    store = core.ActionStore(tmp_path / "actions.sqlite3")
    mirror = km.Mirror(
        core,
        store,
        boards=[("default", kanban_db)],
        backend=api,
        session_exists=lambda sid: sid == OWNER["storedSessionId"],
        tip=lambda sid: sid,
    )
    mirror.remote.gateway = lambda: "fixture-sync"
    mirror.reconcile(OWNER)

    views = mirror.views([OWNER])
    assert len(views) == 1
    req = views[0]
    brief = req["brief"]
    assert brief["version"] == 1
    assert brief["ask_kind"] == "decision"
    assert "92%" in brief["context"]
    assert "pruned old docker layers" in brief["tried"]
    assert "$18/mo EBS resize" in brief["why_you"]
    assert len(brief["options"]) == 2
    assert brief["options"][0]["choice_id"] == "card-0"
    assert brief["options"][0]["letter"] == "A"
    assert "Adds $18/mo" in brief["options"][0]["consequence"]
    assert brief["options"][0]["recommended"] is True
    assert brief["options"][1]["choice_id"] == "card-1"
    assert brief["options"][1]["letter"] == "B"
    assert "$0 cost" in brief["options"][1]["consequence"]
    assert brief["options"][1]["recommended"] is False
    assert brief["recommendation"] == {
        "choice_id": "card-0",
        "letter": "A",
        "reason": "avoids build outage for $18/mo with zero downtime.",
    }
    assert chat.can_collapse_reply_block(req) is True


# ---- 5. Schema validation, historical read fallback, and frame() guard ----------------------------------

def test_validate_action_rejects_malformed_brief_and_frame_respects_brief_guard(tmp_path: Path):
    base = {
        "schemaVersion": 2,
        "owner": OWNER.copy(),
        "requestId": str(uuid.uuid4()),
        "revision": 1,
        "kind": "input",
        "title": "What port should I use?",
        "scope": {"markdown": "What port should I use?", "complete": True, "sourceRefs": []},
        "limits": [],
        "exclusions": [],
        "outcomes": {"answer": "Record answer"},
        "choices": [{"id": "answer-text", "label": "Answer in your own words", "effect": "answer"}],
        "aliases": [],
        "state": "open",
        "brief": {"version": 99, "ask_kind": "question", "context": "", "questions": [], "options": []},
    }
    with pytest.raises(core.ActionError, match="brief.version"):
        core.validate_action(base)

    # frame() must NOT collapse a reply block when its linked request fails brief_allows_collapse.
    hollow_req = {
        **base,
        "state": "needs_context",
        "scope": {"markdown": "Answer the two questions about BB-1502", "complete": False, "sourceRefs": []},
        "brief": {"version": 1, "ask_kind": "question", "context": "", "questions": [], "options": []},
    }
    reply = "Answer the two questions about BB-1502."
    framed = core.frame(
        reply,
        [{"id": "us_hollow", "verbatim_span": reply, "request": hollow_req}],
        OWNER["storedSessionId"],
    )
    assert framed == reply
    assert "::user-step" not in framed

    # Historical revision rows stored without 'brief' still get 'brief' synthesized on store.view()/views().
    store = core.ActionStore(tmp_path / "actions.sqlite3")
    clean = {k: v for k, v in base.items() if k != "brief"}
    created = store.create(OWNER, clean)
    legacy_body = {k: v for k, v in created.items() if k != "brief"}
    with store._tx() as c:
        c.execute(
            "UPDATE revisions SET body=? WHERE namespace=? AND id=? AND revision=?",
            (json.dumps(legacy_body), store._ns(OWNER), created["requestId"], 1),
        )
    view = store.view(OWNER, created["requestId"])
    assert view["brief"]["version"] == 1
    assert view["brief"]["questions"] == ["What port should I use?"]


def test_card_pointer_meta_ref_and_mismatched_fallback_choices():
    # Hollow ask pointing to card/comments with fallback Unblock/Archive choices -> blocking gaps!
    hollow_md = (
        "1) Read the Situation and Options on this card (or comments 21321 and 21454).\n"
        "2) Reply A, B or C (C recommended) in this chat, or comment it on the card.\n"
        "3) Unblock the card."
    )
    fallback_choices = [
        {"id": "card-0", "label": "Unblock", "effect": "answer"},
        {"id": "card-1", "label": "Archive", "effect": "answer"},
    ]
    bc = core._brief_contract
    brief = bc.build_brief(kind="choice", title="BB CI reuse", scope_markdown=hollow_md, choices=fallback_choices)
    gaps, blocking = bc.validate_brief(brief, "choice", hollow_md, choices=fallback_choices, text="BB CI reuse")
    assert "hollow_meta_reference" in blocking
    assert "mismatched_fallback_choices" in blocking

    # Same action line WITH inline Situation/Options/Recommend and real choices -> passes cleanly!
    full_md = (
        hollow_md
        + "\n\nSituation: PR #1033 landed, but releases #137-#139 fell back and failed on AudioBridgeHandoffTests.\n"
        + "Options:\n"
        + "A) Close card with Setup landed: leaves reuse open; reversible.\n"
        + "B) Expand scope to workflow redesign: requires CI changes; medium cost.\n"
        + "C) Split out AudioBridgeHandoffTests fix first: unblocks red releases; small scope.\n"
        + "Recommend: C - unblocks releases first."
    )
    real_choices = [
        {"id": "card-0", "label": "A: Close card with Setup landed", "effect": "answer"},
        {"id": "card-1", "label": "B: Expand scope to workflow redesign", "effect": "answer"},
        {"id": "card-2", "label": "C: Split out AudioBridgeHandoffTests fix first (recommended)", "effect": "answer"},
    ]
    full_brief = bc.build_brief(kind="choice", title="BB CI reuse", scope_markdown=full_md, choices=real_choices)
    _, full_blocking = bc.validate_brief(full_brief, "choice", full_md, choices=real_choices, text="BB CI reuse")
    assert full_blocking == []
