"""Tests for Attention Inbox backend features: in-place riffing, keep_in_inbox,
guaranteed recommendations, active pr social sessions, and /decide + /peek routes.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

HERE = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


store_mod = _load("_inbox_store_attention_test", HERE / "store.py")
api_mod = _load("_inbox_api_attention_test", HERE / "dashboard" / "plugin_api.py")

SOCIAL_REPLY_SPEC = """
name: x-reply-draft
label: X reply draft
recommended_action: post
fields:
  reply_id: {required: true}
  author: {}
  text: {required: true, preview: true, max: 280}
  option_1_angle: {max: 60}
  grounding: {max: 500}
  recommendation_why: {max: 500}
actions:
  - {id: post, label: Post option 1, style: primary, kind: prompt, prompt: "Post {{text}}"}
  - {id: alternatives, label: Three new options, kind: prompt, keep_in_inbox: true, prompt: "Give 3 new angles on {{text}}"}
  - {id: skip, label: Skip, kind: resolve}
"""


class FakeSessionDB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                source TEXT,
                model TEXT,
                cwd TEXT,
                title TEXT,
                hidden INTEGER DEFAULT 0,
                archived INTEGER DEFAULT 0,
                last_read_at REAL,
                ended_at REAL,
                parent_session_id TEXT,
                message_count INTEGER,
                updated_at REAL DEFAULT 100.0
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                role TEXT,
                content TEXT,
                active INTEGER DEFAULT 1,
                timestamp REAL DEFAULT 100.0
            );
            """
        )
        conn.commit()
        conn.close()

    def _conn(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def create_session(self, sid: str, source: str, model: str = "", cwd: str = ""):
        with self._conn() as c:
            c.execute(
                "INSERT INTO sessions(id, source, model, cwd, hidden, archived, updated_at) VALUES (?,?,?,?,0,0,100.0)",
                (sid, source, model, cwd),
            )

    def append_message(self, sid: str, role: str, content: str):
        with self._conn() as c:
            c.execute("INSERT INTO messages(session_id, role, content, active) VALUES (?,?,?,1)", (sid, role, content))

    def set_session_title(self, sid: str, title: str):
        with self._conn() as c:
            c.execute("UPDATE sessions SET title=? WHERE id=?", (title, sid))

    def set_session_hidden(self, sid: str, hidden: bool):
        with self._conn() as c:
            c.execute("UPDATE sessions SET hidden=? WHERE id=?", (int(hidden), sid))

    def set_session_read(self, sid: str, read: bool = True):
        with self._conn() as c:
            c.execute("UPDATE sessions SET last_read_at=? WHERE id=?", (9999999999.0 if read else 0.0, sid))

    def set_session_archived(self, sid: str, archived: bool):
        with self._conn() as c:
            c.execute("UPDATE sessions SET archived=? WHERE id=?", (int(archived), sid))

    def get_session(self, sid: str):
        with self._conn() as c:
            r = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            return dict(r) if r else None

    def get_messages(self, sid: str):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM messages WHERE session_id=? ORDER BY id ASC", (sid,))]

    def list_sessions_rich(self, *, limit=50, include_archived=False, **kwargs):
        with self._conn() as c:
            q = "SELECT * FROM sessions" + ("" if include_archived else " WHERE archived=0") + " ORDER BY updated_at DESC LIMIT ?"
            return [dict(r) for r in c.execute(q, (limit,))]


@pytest.fixture
def inbox_env(tmp_path, monkeypatch, no_inbox_watcher_leaks):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # This API module is shared across tests; its feeds and threads must not be.
    monkeypatch.setattr(api_mod, "WATCH", api_mod._Watch())
    monkeypatch.setattr(api_mod, "WATCHES", {})
    types_dir = tmp_path / "inbox" / "types"
    types_dir.mkdir(parents=True)
    (types_dir / "x-reply-draft.yaml").write_text(SOCIAL_REPLY_SPEC)

    # Create a `pr` project in projects.db for social_sessions discovery
    pr_dir = tmp_path / "workspace" / "pr"
    pr_dir.mkdir(parents=True)
    pconn = sqlite3.connect(tmp_path / "projects.db")
    pconn.executescript(
        """
        CREATE TABLE projects (id TEXT PRIMARY KEY, slug TEXT, primary_path TEXT, archived INTEGER DEFAULT 0);
        CREATE TABLE project_folders (project_id TEXT, path TEXT, is_primary INTEGER DEFAULT 1, added_at REAL DEFAULT 1);
        """
    )
    pconn.execute("INSERT INTO projects VALUES ('p1', 'pr', ?, 0)", (str(pr_dir),))
    pconn.execute("INSERT INTO project_folders VALUES ('p1', ?, 1, 1.0)", (str(pr_dir),))
    pconn.commit()
    pconn.close()

    fake_db = FakeSessionDB(tmp_path / "state.db")
    monkeypatch.setattr(store_mod.Inbox, "_sessions", lambda self: fake_db)
    monkeypatch.setattr(store_mod.Inbox, "_reader", lambda self, **kw: fake_db)
    yield tmp_path, fake_db, pr_dir
    for watcher in api_mod.WATCHES.values():
        watcher.stop.set()
    for watcher in api_mod.WATCHES.values():
        if watcher.thread is not None:
            watcher.thread.join(timeout=2)
            assert not watcher.thread.is_alive()


def test_riff_and_keep_in_inbox_preserve_open_hidden_state(inbox_env, monkeypatch):
    tmp_path, fake_db, _ = inbox_env
    ib = store_mod.Inbox(tmp_path, db_factory=lambda: fake_db, read_factory=lambda: fake_db)
    ib.types.define("x-reply-draft", SOCIAL_REPLY_SPEC)
    posted = ib.post(
        "Reply to @alice",
        "Context body",
        poster="pr",
        key="x-reply:101",
        type="x-reply-draft",
        fields={
            "reply_id": "101",
            "author": "@alice",
            "text": "Initial draft reply",
            "option_1_angle": "Direct benchmark",
            "grounding": "Grounded in benchmark notes.",
        },
    )
    sid = posted["session_id"]

    # 1. Guaranteed recommendation synthesized from angle + grounding
    listed = ib.list()
    assert len(listed) == 1
    pub = store_mod.public_item(listed[0])
    assert pub["recommended"]["id"] == "post"
    assert "Direct benchmark" in pub["recommended"]["why"]

    # 2. keep_in_inbox=True prompt action keeps state='open' and hidden=1
    res_keep = ib.act(sid, "alternatives")
    assert res_keep is not None
    assert res_keep["state"] == "open"
    assert res_keep["keep_in_inbox"] is True
    assert res_keep["riff_count"] == 1
    assert fake_db.get_session(sid)["hidden"] == 1
    assert len(ib.list()) == 1

    # 3. Explicit Inbox.riff increments riff_count, keeps state='open', and protects on_user_turn from auto-accepting!
    res_riff = ib.riff(sid, "Make it shorter and punchier")
    assert res_riff is not None
    assert res_riff["state"] == "open"
    assert res_riff["riff_count"] == 2
    assert "Make it shorter and punchier" in res_riff["prompt"]
    fake_db.append_message(sid, "user", res_riff["prompt"])
    assert ib.on_user_turn(sid) is False  # protected from un-hiding during in-place riff!
    fake_db.append_message(sid, "assistant", "Updated shorter option: Push feeds cut idle CPU to 1%.")

    refreshed = store_mod.public_item(ib.list()[0])
    assert refreshed["riff_count"] == 2
    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    app = FastAPI()
    app.include_router(api_mod.router)
    peek = TestClient(app).get("/peek", params={"session": sid})
    assert peek.status_code == 200
    assert any("Push feeds cut idle CPU" in row["content"] for row in peek.json()["messages"])

    # 4. Riff #2 ALSO stays protected (multi-round riffing), while a subsequent manual user reply un-hides & accepts!
    res_riff2 = ib.riff(sid, "Add concrete latency numbers")
    assert res_riff2 is not None
    assert res_riff2["riff_count"] == 3
    assert ib.on_user_turn(sid, user_message=res_riff2["prompt"]) is False
    assert fake_db.get_session(sid)["hidden"] == 1
    assert len(ib.list()) == 1

    # Manual user reply immediately after Riff #2 is NOT swallowed by a 60s window — it accepts the card cleanly!
    fake_db.append_message(sid, "user", "Actually run a full thread rewrite in chat")
    assert ib.on_user_turn(sid, user_message="Actually run a full thread rewrite in chat") is True
    assert fake_db.get_session(sid)["hidden"] == 0
    assert ib.list() == []


def test_social_sessions_discovers_active_pr_tweet_chats_and_rest_routes(inbox_env, monkeypatch):
    tmp_path, fake_db, pr_dir = inbox_env
    # Active tweet drafting chat in pr folder
    fake_db.create_session("chat-tweet-1", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("chat-tweet-1", "Draft a tweet thread about agent handoffs")
    fake_db.append_message("chat-tweet-1", "user", "Draft a 3-post thread")
    fake_db.append_message("chat-tweet-1", "assistant", "1/3 Handoffs beat compaction...")

    # Coding chat inside pr folder must NOT match is_social!
    fake_db.create_session("chat-code-1", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("chat-code-1", "Fix X parser unit tests")

    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    app = FastAPI()
    app.include_router(api_mod.router)
    client = TestClient(app)

    r = client.get("/items")
    assert r.status_code == 200
    body = r.json()
    assert [s["session_id"] for s in body["social_sessions"]] == ["chat-tweet-1"]
    assert body["social_sessions"][0]["recommended"]["label"]

    # Peek endpoint returns session messages
    peek = client.get("/peek", params={"session": "chat-tweet-1"})
    assert peek.status_code == 200
    assert any("Handoffs beat compaction" in m["content"] for m in peek.json()["messages"])

    # Riff endpoint works on active social session too
    riff_resp = client.post("/items/chat-tweet-1/riff", json={"input": "Tighten post 2"})
    assert riff_resp.status_code == 200
    assert riff_resp.json()["keep_in_inbox"] is True

    # /decide and /card-action forward profile-scoped home to aurora_asks
    captured_homes: list[tuple[str, Path]] = []
    prof_home = tmp_path / "profiles" / "social"
    (prof_home / "inbox").mkdir(parents=True)

    class StubAuroraAsks:
        class AuroraAsksError(Exception):
            status = 502

        @staticmethod
        def normalize_decide_ids(ask_id, card_id):
            return ask_id, card_id

        @staticmethod
        def decide(**kwargs):
            captured_homes.append(("decide", Path(kwargs["home"])))
            return {"answered": True}

        @staticmethod
        def card_action(**kwargs):
            captured_homes.append(("card_action", Path(kwargs["home"])))
            return {"released": True}

    monkeypatch.setattr(api_mod, "_aurora_asks", lambda: StubAuroraAsks)
    r_dec = client.post("/decide?profile=social", json={"askId": "ask-prof-1", "choiceId": "approve", "session": "s1"})
    assert r_dec.status_code == 200
    r_act = client.post("/card-action?profile=social", json={"cardId": "c-prof-1", "action": "release"})
    assert r_act.status_code == 200
    assert captured_homes == [("decide", prof_home), ("card_action", prof_home)]

    # Verify zero N+1 per-session get_messages calls across ib.list() / social_sessions() AND asks_ok flag on Aurora failure
    get_msgs_calls: list[str] = []
    orig_get_msgs = fake_db.get_messages
    monkeypatch.setattr(fake_db, "get_messages", lambda sid: (get_msgs_calls.append(sid), orig_get_msgs(sid))[1])
    ib = store_mod.Inbox(tmp_path, db_factory=lambda: fake_db, read_factory=lambda: fake_db)
    ib.types.define("x-reply-draft", SOCIAL_REPLY_SPEC)
    ib.post("Draft 1", "Body", poster="pr", key="x-reply:900", type="x-reply-draft", fields={"reply_id": "900", "text": "Hello"})
    items_res = client.get("/items")
    assert items_res.status_code == 200
    assert items_res.json()["asks_ok"] is True
    assert get_msgs_calls == [], f"Expected 0 per-session get_messages calls on /items refresh, got {get_msgs_calls}"

    class FailingAsks:
        @staticmethod
        def is_configured(home=None):
            return True

        @staticmethod
        def list_open_asks(**kwargs):
            raise RuntimeError("aurora down")

    monkeypatch.setenv("HERMES_INBOX_ENABLE_AURORA_IN_TESTS", "1")
    monkeypatch.setattr(api_mod, "_aurora_asks", lambda: FailingAsks)
    degraded = client.get("/items")
    assert degraded.status_code == 200
    assert degraded.json()["asks"] == []
    assert degraded.json()["asks_ok"] is False


def test_social_sessions_excludes_cron_automation_subagents_and_stale_idle(inbox_env):
    tmp_path, fake_db, pr_dir = inbox_env
    # Interactive non-cron tweet session stays visible
    fake_db.create_session("chat-tweet-real", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("chat-tweet-real", "Draft tweet thread on loyalty attractors")
    fake_db.append_message("chat-tweet-real", "user", "Draft a thread")

    # Cron polling & automation jobs inside pr/ must NOT pollute social_sessions
    fake_db.create_session("cron-bsky", "cron", cwd=str(pr_dir))
    fake_db.set_session_title("cron-bsky", "bsky-reply-discovery · Nov 29 17:09")
    fake_db.append_message("cron-bsky", "assistant", "Done")

    fake_db.create_session("cron-titled", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("cron-titled", "x-daily-post-and-engage · Dec 02 09:00")
    fake_db.append_message("cron-titled", "assistant", "Done")

    # Child subagent session & stale idle session (>14d old) excluded
    fake_db.create_session("sub-tweet", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("sub-tweet", "Draft tweet reply")
    fake_db.append_message("sub-tweet", "user", "hi")

    fake_db.create_session("stale-tweet", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("stale-tweet", "Draft tweet from last month")
    fake_db.append_message("stale-tweet", "user", "old")

    # 0-message empty session excluded unless unread/drafting
    fake_db.create_session("empty-tweet", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("empty-tweet", "Draft tweet idea")

    with fake_db._conn() as c:
        c.execute("UPDATE sessions SET parent_session_id='chat-tweet-real' WHERE id='sub-tweet'")
        c.execute("UPDATE sessions SET updated_at=1500000000.0, last_read_at=1500000000.0 WHERE id='stale-tweet'")
        c.execute("UPDATE sessions SET message_count=0, last_read_at=100.0 WHERE id='empty-tweet'")

    ib = store_mod.Inbox(tmp_path, db_factory=lambda: fake_db, read_factory=lambda: fake_db)
    got = [s["session_id"] for s in ib.social_sessions()]
    assert got == ["chat-tweet-real"]


def test_weekly_drafts_exposes_full_body_on_demand_in_peek(inbox_env, monkeypatch):
    tmp_path, fake_db, _ = inbox_env
    types_dir = tmp_path / "inbox" / "types"
    types_dir.mkdir(parents=True, exist_ok=True)
    (types_dir / "x-weekly-drafts.yaml").write_text(
        """
name: x-weekly-drafts
label: X weekly drafts
fields:
  week: {required: true}
actions:
  - {id: approve_all, label: Approve all, kind: task, style: primary, prompt: "Approve {{week}}"}
  - {id: skip_all, label: Skip week, kind: task, prompt: "Skip {{week}}"}
  - {id: edit, label: Edit / kill…, kind: prompt, input: {placeholder: "changes"}, prompt: "Edit {{week}}: {{input}}"}
""".strip()
    )

    body_lines = [
        "All [ ] drafts, text-only, slots PST.",
        "",
    ]
    for i in range(1, 8):
        body_lines.append(f"{i}. Q-{36 + i} · Day {i} 9am · alignment (original)")
        body_lines.append(f"Draft body {i}: " + ("x" * 220))
        body_lines.append("")
    body_lines.append("8. Q-T6 · Thread · Sun Dec 13 3pm · alignment (original)")
    body_lines.append("1/ First thread part about local relationships between agents.")
    body_lines.append("2/ Second thread part about organic alignment at scale.")
    body_lines.append("3/ Third thread part testing coordination beyond formation.")
    full_body = "\n".join(body_lines)
    assert len(full_body) > 2000

    ib = store_mod.Inbox(tmp_path, db_factory=lambda: fake_db, read_factory=lambda: fake_db)
    posted = ib.post(
        "X drafts for week of Dec 7",
        full_body,
        poster="x-post",
        key="x-weekly-drafts:2026-W50",
        type="x-weekly-drafts",
        fields={"week": "2026-W50"},
        ask={
            "interaction": "publish_as_david",
            "why_human": "Drafts are published in David's name; he reviews the weekly batch.",
            "action": "Approve, skip, or request changes on each draft.",
        },
    )
    sid = posted["session_id"]

    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    monkeypatch.setattr(store_mod, "Inbox", lambda *a, **kw: ib)
    app = FastAPI()
    app.include_router(api_mod.router)
    client = TestClient(app)

    res = client.get("/items")
    assert res.status_code == 200
    items = [it for it in res.json()["items"] if it["session_id"] == sid]
    assert len(items) == 1
    assert "body" not in items[0]

    peek = client.get("/peek", params={"session": sid})
    assert peek.status_code == 200
    peek_text = "\n".join(m["content"] for m in peek.json()["messages"])
    assert "Q-37" in peek_text
    assert "Q-T6" in peek_text
    assert "Third thread part testing coordination beyond formation." in peek_text

    # Non-weekly cards must NOT have raw assistant body injected into GET /items
    other = ib.post(
        "Reply to @bob",
        "Some body context",
        poster="pr",
        key="x-reply:999",
        type="x-reply-draft",
        fields={"reply_id": "999", "author": "@bob", "text": "Short reply"},
    )
    res2 = client.get("/items")
    other_items = [it for it in res2.json()["items"] if it["session_id"] == other["session_id"]]
    assert len(other_items) == 1
    assert "body" not in other_items[0]


def test_inline_discussion_session_lazy_seed_resume_and_cli_decide(inbox_env, monkeypatch, capsys):
    tmp_path, fake_db, pr_dir = inbox_env
    worker_dir = tmp_path / "worker-repo"
    worker_dir.mkdir(parents=True)
    fake_db.create_session("worker-sess-42", "kanban", cwd=str(worker_dir))
    fake_db.append_message("worker-sess-42", "assistant", "Checked PR #56: retirement test still missing.")

    ib = store_mod.Inbox(tmp_path, db_factory=lambda: fake_db, read_factory=lambda: fake_db)
    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    monkeypatch.setattr(store_mod, "Inbox", lambda *a, **kw: ib)
    app = FastAPI()
    app.include_router(api_mod.router)
    client = TestClient(app)

    # 1. Before any message is sent, GET /discuss returns found=False and creates zero sessions
    pre = client.get("/discuss", params={"target_key": "card:t_7df9443f66f94ab9"})
    assert pre.status_code == 200
    assert pre.json() == {
        "ok": True,
        "found": False,
        "target_key": "card:t_7df9443f66f94ab9",
        "session_id": None,
        "running": False,
        "messages": [],
    }

    # 2. POST /discuss lazily creates a hidden session inheriting worker cwd, pre-seeded with context + CLI commands
    created = client.post(
        "/discuss",
        json={
            "target_key": "card:t_7df9443f66f94ab9",
            "title": "MBP enrollment-only recording rollout after daemon PR44",
            "context": {
                "kind": "ask",
                "category": "decisions",
                "archetype": "Decision",
                "origin": "default · t_7df9443f66f94ab9",
                "card_id": "t_7df9443f66f94ab9",
                "ask_id": "ask_mbp_1",
                "session_id": "sess-owner-1",
                "worker_session_id": "worker-sess-42",
                "recommended": {
                    "id": "park",
                    "choice_id": "park",
                    "action": "defer",
                    "label": "Park rollout; require executable safe route",
                    "why": "Keep deployment NO-GO until natural retirement is reviewed.",
                },
                "choices": [
                    {
                        "id": "park",
                        "choice_id": "park",
                        "action": "defer",
                        "label": "Park rollout; require executable safe route",
                        "consequence": "Keeps deployment NO-GO.",
                        "recommended": True,
                    },
                    {
                        "id": "archive",
                        "choice_id": "archive",
                        "action": "archive",
                        "label": "Archive this rollout",
                        "consequence": "Stops rollout.",
                    },
                ],
                "situation": "Pass 4 of MBP rollout; PR #56 has no natural-idle retirement proof.",
                "tried": "Inspected live rollout and prior vetter runs.",
                "if_skipped": "Card remains parked waiting on your input.",
                "vetter": {
                    "passes": 1,
                    "escalationCategory": "loop_escalation",
                    "vettedBy": "vetter:dca4abc4",
                    "whyNotDecided": "Requires human scope call between parking vs archiving.",
                },
            },
        },
    )
    assert created.status_code == 200
    body = created.json()
    assert body["ok"] is True
    assert body["created"] is True
    assert body["cwd"] == str(worker_dir)
    assert body["messages"] == []  # Seed brief is hidden from UI message list
    disc_sid = body["session_id"]

    sess_row = fake_db.get_session(disc_sid)
    assert sess_row is not None
    assert sess_row["hidden"] == 1
    assert sess_row["archived"] == 0
    raw_msgs = fake_db.get_messages(disc_sid)
    assert len(raw_msgs) == 1
    seed_content = raw_msgs[0]["content"]
    assert seed_content.startswith(store_mod.DISCUSS_SEED_PREFIX)
    assert "Checked PR #56: retirement test still missing." in seed_content
    assert "hermes inbox decide --session sess-owner-1 --ask-id ask_mbp_1 --card-id t_7df9443f66f94ab9" in seed_content
    assert "hermes inbox card-action --card-id t_7df9443f66f94ab9" in seed_content

    # 3. User + assistant turns persist, on_user_turn leaves session hidden, and GET /items + GET /discuss return it
    assert ib.on_user_turn(disc_sid, user_message="What does PR #56 actually change?") is False
    assert fake_db.get_session(disc_sid)["hidden"] == 1
    fake_db.append_message(disc_sid, "user", "What does PR #56 actually change?")
    fake_db.append_message(disc_sid, "assistant", "PR #56 adds enrollment guards, but omits natural-idle retirement.")

    resumed = client.post("/discuss", json={"target_key": "card:t_7df9443f66f94ab9", "title": "Ignored on resume"})
    assert resumed.status_code == 200
    assert resumed.json()["created"] is False
    assert resumed.json()["session_id"] == disc_sid
    assert [m["role"] for m in resumed.json()["messages"]] == ["user", "assistant"]

    fetched = client.get("/discuss", params={"target_key": "card:t_7df9443f66f94ab9"})
    assert fetched.status_code == 200
    assert fetched.json()["found"] is True
    assert fetched.json()["session_id"] == disc_sid
    assert [m["content"] for m in fetched.json()["messages"]] == [
        "What does PR #56 actually change?",
        "PR #56 adds enrollment guards, but omits natural-idle retirement.",
    ]

    items_resp = client.get("/items")
    assert items_resp.status_code == 200
    assert items_resp.json()["discussions"]["card:t_7df9443f66f94ab9"] == disc_sid

    # Discussion sessions inside pr_dir must never leak into social_sessions()
    fake_db.create_session("pr-disc-1", "desktop", cwd=str(pr_dir))
    fake_db.set_session_title("pr-disc-1", "Discuss · Reply to @alice on X")
    assert all(s["session_id"] != disc_sid for s in ib.social_sessions())

    # 4. CLI `hermes inbox decide` and `hermes inbox card-action` execute via aurora_asks and touch sidecar
    init_mod = _load("_inbox_init_cli_test", HERE / "__init__.py")
    monkeypatch.setattr(init_mod, "store_module", lambda: store_mod)
    cli_calls = []

    class FakeAA:
        @staticmethod
        def decide(**kwargs):
            cli_calls.append(("decide", kwargs))
            return {"status": "answered"}

        @staticmethod
        def card_action(**kwargs):
            cli_calls.append(("card_action", kwargs))
            return {"status": "released"}

    import argparse
    parser = argparse.ArgumentParser()
    init_mod._setup_cli(parser)
    monkeypatch.setattr(init_mod, "_aurora_asks_module", lambda: FakeAA)

    rc1 = init_mod._run_cli(
        parser.parse_args([
            "decide",
            "--session", "sess-owner-1",
            "--ask-id", "ask_mbp_1",
            "--card-id", "t_7df9443f66f94ab9",
            "--choice-id", "park",
            "--choice-action", "defer",
            "--answer", "Park rollout until retirement route lands",
        ])
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["ok"] is True
    assert cli_calls[0][0] == "decide"
    assert cli_calls[0][1]["actor"] == "human:inbox-discuss"
    assert cli_calls[0][1]["choice_id"] == "park"

    rc2 = init_mod._run_cli(
        parser.parse_args([
            "card-action",
            "--card-id", "t_7df9443f66f94ab9",
            "--action", "release",
            "--note", "Verified manually",
        ])
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["ok"] is True
    assert cli_calls[1][0] == "card_action"
    assert cli_calls[1][1]["action"] == "release"

    # 5. Prompt-based Inbox action uses `discuss-dispatch` + `/discuss/ack-action` and >40-message window stats
    inbox_seed = store_mod.build_discussion_seed(
        "Reply to @alice",
        target_key="inbox:tw-1",
        context={
            "kind": "inbox",
            "inbox_session_id": "tw-1",
            "actions": [
                {"id": "post", "label": "Post option 1", "kind": "prompt"},
                {"id": "skip", "label": "Skip", "kind": "resolve"},
            ],
        },
    )
    assert "hermes inbox discuss-dispatch --target-key inbox:tw-1 --action post" in inbox_seed
    assert "hermes inbox act tw-1 skip" in inbox_seed

    rc3 = init_mod._run_cli(
        parser.parse_args([
            "discuss-dispatch",
            "--target-key", "card:t_7df9443f66f94ab9",
            "--action", "__riff__",
            "--input", "Make it 30% shorter",
        ])
    )
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out.strip())
    nonce = out3["nonce"]
    with_pending = client.get("/discuss", params={"target_key": "card:t_7df9443f66f94ab9"}).json()
    assert with_pending["pending_action"]["nonce"] == nonce
    assert with_pending["pending_action"]["action"] == "__riff__"
    assert with_pending["pending_action"]["input"] == "Make it 30% shorter"

    ack = client.post("/discuss/ack-action", json={"target_key": "card:t_7df9443f66f94ab9", "nonce": nonce})
    assert ack.status_code == 200
    assert ack.json()["cleared"] is True
    after_ack = client.get("/discuss", params={"target_key": "card:t_7df9443f66f94ab9"}).json()
    assert after_ack["pending_action"] is None

    # Sliding >40-message history still reports full assistant_count and last_assistant_id
    for turn_i in range(25):
        fake_db.append_message(disc_sid, "user", f"Q {turn_i}")
        fake_db.append_message(disc_sid, "assistant", f"A {turn_i}")
    capped = client.get("/discuss", params={"target_key": "card:t_7df9443f66f94ab9", "limit": 40}).json()
    assert len(capped["messages"]) == 40
    assert capped["assistant_count"] == 26
    assert capped["last_assistant_id"] is not None


def test_normalize_attention_ask_and_get_items_canonical_fields(inbox_env, monkeypatch):
    """Canonical Python ask normalization strips working-session footers & boilerplate, splits Tried:, and guarantees recommendations."""
    raw_open_decision = {
        "card_id": "t_clean_1",
        "ask_kind": "decision",
        "lane": "acme-api",
        "title": "Restore safe dashboard promotion blocked by fleet_sanity 404",
        "question": "Owning-session repo coordination required, decide PR5101 supersession.",
        "why_human": "Hold (human_decision) requires human action.",
        "choices": [],
        "recommendation": {
            "choice_id": None,
            "label": "Restore safe dashboard promotion blocked by fleet_sanity 404",
            "why": "Required human step to unblock waiting work.",
            "action": "answer",
        },
        "scope": {
            "markdown": "Owning-session repo coordination required, decide **PR5101** supersession.\n\n**Working session**\n`card_sess_t_clean_1`",
        },
        "peek_messages": [
            {"role": "assistant", "content": "Verified PR #5107 restored lanes; PR #5101 still needs coordination."}
        ],
    }
    norm1 = api_mod.normalize_attention_ask(raw_open_decision)
    assert norm1["attention_normalized"] is True
    assert norm1["category"] == "decisions"
    assert norm1["archetype_label"] == "Card Hold"
    assert norm1["origin"] == "acme-api · t_clean_1"
    assert "**Working session**" not in norm1["situation"]
    assert "**PR5101**" not in norm1["situation"]
    assert "Verified PR #5107 restored lanes" in norm1["tried"]
    assert norm1["recommendation"]["action"] == "open_nuance"
    assert norm1["recommendation"]["label"] == "Reply with guidance"
    assert "requires human action" not in norm1["recommendation"]["why"].lower()

    raw_handson = {
        "ask_id": "ask-auth-1",
        "card_id": "c_auth_1",
        "session_id": "sess-auth-1",
        "ask_kind": "physical_step",
        "hold_kind": "auth_revoked",
        "lane": "acme-cli",
        "unblocks_count": 3,
        "title": "Re-authenticate Acme CLI",
        "why_human": "Tried: Checked cached OAuth token; received HTTP 401.\nInteractive browser SSO login is required.",
        "context": {
            "command": "acme auth login",
            "steps": [
                "1. Run acme auth login in Terminal.",
                "2. Approve the browser prompt and click Done.",
            ],
        },
    }
    norm2 = api_mod.normalize_attention_ask(raw_handson)
    assert norm2["category"] == "handson"
    assert norm2["archetype_label"] == "Auth / Credential"
    assert norm2["impact"] == "Unblocks 3 cards"
    assert norm2["command"] == "acme auth login"
    assert norm2["tried"] == "Checked cached OAuth token; received HTTP 401."
    assert norm2["step_list"] == [
        "Run acme auth login in Terminal.",
        "Approve the browser prompt and click Done.",
    ]
    assert norm2["recommendation"]["action"] == "release"
    assert norm2["recommendation"]["label"] == "Mark step done & unblock"
    assert "Interactive browser SSO login" in norm2["recommendation"]["why"]

    # Verify GET /items returns canonicalized asks when Aurora asks are enabled
    class StubAsks:
        @staticmethod
        def is_configured(home=None):
            return True

        @staticmethod
        def list_open_asks(profile="default", home=None):
            return [raw_open_decision, raw_handson]

    monkeypatch.setenv("HERMES_INBOX_ENABLE_AURORA_IN_TESTS", "1")
    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    monkeypatch.setattr(api_mod, "_aurora_asks", lambda: StubAsks)
    transcript = [{"role": "tool", "content": "raw-tool-schema-output" * 10000}]
    raw_open_decision["peek_messages"].extend(transcript)
    snapshot = {
        "items": [{"session_id": "proposal", "title": "Proposal", "peek_messages": transcript}],
        "social_sessions": [{"session_id": "social", "title": "Draft", "peek_messages": transcript}],
        "discussions": {},
    }
    monkeypatch.setattr(store_mod.Inbox, "display_snapshot", lambda self: snapshot)
    app = FastAPI()
    app.include_router(api_mod.router)
    client = TestClient(app)
    resp = client.get("/items")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["items"] and payload["social_sessions"]
    for collection in ("items", "asks", "social_sessions"):
        assert all("peek_messages" not in row for row in payload[collection])
    assert "raw-tool-schema-output" not in resp.text
    assert "peek_messages" in snapshot["items"][0]  # do not mutate shared snapshots
    assert "peek_messages" in snapshot["social_sessions"][0]
    asks_out = payload["asks"]
    assert len(asks_out) == 2
    assert all(a.get("attention_normalized") is True for a in asks_out)
    assert asks_out[0]["recommendation"]["action"] == "open_nuance"
    assert asks_out[1]["category"] == "handson"
    assert all("peek_messages" not in a for a in asks_out)
    # Normalization may retain a bounded summary, but never the full transcript.
    assert "Verified PR #5107 restored lanes" in asks_out[0]["tried"]
    assert "peek_messages" in raw_open_decision  # shared source not mutated



def test_aurora_discuss_and_peek_fetch_latest_window_past_tool_rows(inbox_env, monkeypatch):
    """Tool-heavy Aurora discussion turns (>40 tool/tool_call rows) must still return user + final assistant reply."""
    home, *_ = inbox_env
    inbox = store_mod.Inbox(home)
    sid = "20261204_175958_toolheavy"
    raw_rows = [
        {"id": 1, "role": "assistant", "content": f"{store_mod.DISCUSS_SEED_PREFIX}\nSeed brief", "created_at": 100},
        {"id": 2, "role": "user", "content": "EchoEar had no return audio", "created_at": 101},
    ]
    next_id = 3
    for i in range(40):
        raw_rows.append({"id": next_id, "role": "assistant", "content": "", "tool_calls": [{"name": "terminal"}], "created_at": 102 + i})
        next_id += 1
        raw_rows.append({"id": next_id, "role": "tool", "content": f"tool output {i}", "created_at": 102 + i})
        next_id += 1
    raw_rows.append({"id": next_id, "role": "assistant", "content": "All three steps are done.", "created_at": 200})

    calls = []

    class FakeAuroraClient:
        def get_session_state(self, req_sid, include_lineage=False):
            assert req_sid == sid
            return {"session": {"id": sid, "cwd": "/home/ubuntu/code/babybear", "active_turn_state": "idle", "archived": False}}

        def _request(self, method, path, query=None, **kwargs):
            calls.append((method, path, dict(query or {})))
            order = (query or {}).get("order", "oldest")
            lim = int((query or {}).get("limit") or 200)
            sliced = raw_rows[-lim:] if order == "latest" else raw_rows[:lim]
            return {"session_id": sid, "messages": sliced}

    class StubAsks:
        @staticmethod
        def is_configured(home=None):
            return True

        @staticmethod
        def default_client(home=None):
            return FakeAuroraClient()

    monkeypatch.setenv("HERMES_INBOX_ENABLE_AURORA_IN_TESTS", "1")
    monkeypatch.setattr(api_mod, "_store", lambda: store_mod)
    monkeypatch.setattr(api_mod, "_aurora_asks", lambda: StubAsks)

    # 1. _aurora_remote_session_reader with limit=40 uses order=latest, visible_only=true, and large raw budget
    remote = api_mod._aurora_remote_session_reader(home, sid, limit=40)
    assert remote is not None and remote["exists"] is True
    assert calls[-1][2]["order"] == "latest"
    assert calls[-1][2]["visible_only"] == "true"
    assert calls[-1][2]["limit"] >= 200
    formatted, stats = inbox._format_discussion_messages_with_stats(remote["messages"], limit=40)
    assert [m["role"] for m in formatted] == ["user", "assistant"]
    assert formatted[0]["content"] == "EchoEar had no return audio"
    assert formatted[1]["content"] == "All three steps are done."
    assert stats["assistant_count"] == 1

    # 2. _aurora_remote_session_reader with limit=0 skips /messages while returning cwd
    before = len(calls)
    cwd_only = api_mod._aurora_remote_session_reader(home, sid, limit=0)
    assert cwd_only["cwd"] == "/home/ubuntu/code/babybear"
    assert cwd_only["messages"] == []
    assert len(calls) == before

    # 3. GET /peek reuses _aurora_remote_session_reader (order=latest, visible_only=true) and filters empty rows
    app = FastAPI()
    app.include_router(api_mod.router)
    client = TestClient(app)
    peek_resp = client.get("/peek", params={"session": sid})
    assert peek_resp.status_code == 200
    peek_msgs = peek_resp.json()["messages"]
    assert calls[-1][2]["order"] == "latest"
    assert calls[-1][2]["visible_only"] == "true"
    assert calls[-1][2]["limit"] >= 100
    assert [m["role"] for m in peek_msgs] == ["assistant", "user", "assistant"]
    assert peek_msgs[-1]["content"] == "All three steps are done."

    # 4. Shared aurora_cp.session_messages helper defaults to order=latest and supports visible_only
    import aurora_cp as _acp
    seen_params = []

    def _fake_get(base_url, token, path, params=None, timeout=5.0):
        seen_params.append((path, dict(params or {})))
        return {"messages": [{"id": 1, "role": "assistant", "content": "ok"}]}

    monkeypatch.setattr(_acp, "get", _fake_get)
    _acp.session_messages("http://cp", "tok", sid, limit=20)
    assert seen_params[-1] == (f"/v1/sessions/{sid}/messages", {"limit": 20, "order": "latest"})
    _acp.session_messages("http://cp", "tok", sid, limit=20, visible_only=True)
    assert seen_params[-1] == (f"/v1/sessions/{sid}/messages", {"limit": 20, "order": "latest", "visible_only": "true"})


def test_inbox_list_skips_session_db_reader_when_no_open_items(tmp_path):
    # Use this file's explicit loader; no dependence on another file's sys.path edits.
    reader_calls = []

    def _boom_reader():
        reader_calls.append(1)
        raise AssertionError("Inbox.list() must not open SessionDB when sidecar has 0 open items")

    ib = store_mod.Inbox(tmp_path, read_factory=_boom_reader)
    # Create an empty sidecar DB so self.exists() is True
    side = ib._side()
    side.close()
    assert ib.list() == []
    assert reader_calls == []


