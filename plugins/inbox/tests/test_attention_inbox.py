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

    def search_sessions(self, limit: int = 50, include_archived: bool = False):
        with self._conn() as c:
            q = "SELECT * FROM sessions" + ("" if include_archived else " WHERE archived=0") + " ORDER BY updated_at DESC LIMIT ?"
            return [dict(r) for r in c.execute(q, (limit,))]


@pytest.fixture
def inbox_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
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
    monkeypatch.setattr(store_mod.Inbox, "_reader", lambda self: fake_db)
    return tmp_path, fake_db, pr_dir


def test_riff_and_keep_in_inbox_preserve_open_hidden_state(inbox_env):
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
    assert "Push feeds cut idle CPU" in (refreshed.get("latest_assistant_text") or "")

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


def test_weekly_drafts_exposes_full_body_on_single_message_card_and_peek(inbox_env, monkeypatch):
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
    assert "Q-37" in (items[0].get("body") or "")
    assert "Q-T6" in (items[0].get("body") or "")
    assert "Third thread part testing coordination beyond formation." in (items[0].get("body") or "")

    peek = client.get("/peek", params={"session": sid})
    assert peek.status_code == 200
    peek_text = "\n".join(m["content"] for m in peek.json()["messages"])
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
