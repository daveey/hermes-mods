"""Aurora-primary homes (HERMES_AURORA_PRIMARY): sessions and messages live in the control plane and
state.db has no sessions/messages tables. The store must use the SessionDB API there and never open
state.db. A fake SessionDB stands in for the control plane, so these run without Hermes core."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from test_store import HERE, store


class AuroraSessionDB:
    """The SessionDB surface the Inbox uses, backed by dicts, flagged like init_aurora_primary_db."""

    _aurora_primary = True
    _inbox_keep_open = True

    def __init__(self, home):
        self.db_path = home / "state.db"  # never opened: the test asserts it is absent afterwards
        self.sessions, self.messages, self.calls = {}, {}, []
        self._next_id = 0

    def _sess(self, sid):
        return self.sessions[sid]

    def create_session(self, sid, source, model=None, cwd=None, **_):
        self.calls.append("create_session")
        self.sessions[sid] = {"id": sid, "source": source, "model": model, "cwd": cwd, "title": None,
                              "hidden": False, "archived": False, "pinned": False, "last_read_at": None,
                              "ended_at": None, "active_turn_state": "idle", "is_active": True}
        self.messages[sid] = []
        return sid

    def get_session(self, sid):
        s = self.sessions.get(sid)
        if s is None:
            return None
        # Derived, clock-dependent fields (is_active flips per read here) must not reach the revision.
        self._reads = getattr(self, "_reads", 0) + 1
        return dict(s, is_active=bool(self._reads % 2), message_count=len(self.messages[sid]))

    def get_messages(self, sid, **_):
        return [dict(m) for m in self.messages.get(sid, [])]

    def append_message(self, sid, role, content=None, **_):
        self.calls.append("append_message")
        self._next_id += 1
        self.messages.setdefault(sid, []).append({"id": self._next_id, "session_id": sid, "role": role,
                                                  "content": content, "active": 1, "timestamp": 0.0})
        return self._next_id

    def set_session_title(self, sid, title):
        self._sess(sid)["title"] = title
        return True

    def set_session_hidden(self, sid, hidden):
        self._sess(sid)["hidden"] = bool(hidden)
        return True

    def set_session_read(self, sid, read=True):
        self._sess(sid)["last_read_at"] = 2e9 if read else 0.0
        return True

    def set_session_archived(self, sid, archived, notify=True):
        self.calls.append("set_session_archived")
        self._sess(sid)["archived"] = bool(archived)
        return True

    def update_session_cwd(self, sid, cwd, **_):
        self._sess(sid)["cwd"] = cwd
        return 1

    def close(self):
        pass


@pytest.fixture
def aurora(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    try:
        import hermes_state_ids  # noqa: F401  (real core when present)
    except ImportError:  # core-free plugin CI: only new_session_id is needed
        import itertools
        import types
        ids = itertools.count(1)
        monkeypatch.setitem(sys.modules, "hermes_state_ids", types.SimpleNamespace(
            new_session_id=lambda: f"20000101_000000_{next(ids):06x}"))
    db = AuroraSessionDB(tmp_path)
    clock = {"t": 1_000_000.0}
    from ask_fixtures import decision_inbox, register_test_posters
    register_test_posters(tmp_path)
    inbox = decision_inbox(store.Inbox(home=tmp_path, db_factory=lambda: db, clock=lambda: clock["t"]))
    yield inbox, db, clock
    assert not (tmp_path / "state.db").exists(), "Aurora-primary must never create or open state.db"


def post(inbox, **condition):
    return inbox.post("Draft", "Options", "Review options", key="draft:example", poster="cli", **condition)


def test_outcome_not_found_and_found(aurora):
    inbox, db, _ = aurora
    inbox._side().close()  # inbox.db exists but has no such key
    assert inbox.outcome("nonexistent:key") is None
    sid = post(inbox)["session_id"]
    out = inbox.outcome("draft:example")
    assert out["session_id"] == sid and out["state"] == "open" and out["message_count"] == 1
    assert out["revision"] == inbox.outcome("draft:example")["revision"]  # derived fields don't churn it
    db.set_session_hidden(sid, False)
    assert inbox.outcome("draft:example")["state"] == "accepted"
    db.set_session_archived(sid, True)
    assert inbox.outcome("draft:example")["state"] == "archived"


def test_outcome_of_pruned_session_is_archived(aurora):
    inbox, db, _ = aurora
    sid = post(inbox)["session_id"]
    del db.sessions[sid]
    out = inbox.outcome("draft:example")
    assert out["state"] == "archived" and out["message_count"] == 0


@pytest.fixture
def authority_refusal(monkeypatch):
    try:
        from persistence.core.errors import AuthorityRefusal
    except ImportError:  # Public CI has no core; use the same typed boundary, not message matching.
        import types
        class FakeAuthorityRefusal(Exception):
            pass
        monkeypatch.setitem(sys.modules, "persistence.core.errors", types.SimpleNamespace(
            AuthorityRefusal=FakeAuthorityRefusal))
        return FakeAuthorityRefusal
    return AuthorityRefusal


@pytest.mark.parametrize("owner", [None, "foreign-install"])
@pytest.mark.parametrize("state,outcome", [("accepted", "choose_1"), ("archived", "archived"),
                                           ("open", None), ("resolved", "choose_3")])
def test_outcome_authority_refusal_preserves_inbox_decision(
        aurora, monkeypatch, authority_refusal, owner, state, outcome):
    inbox, db, _ = aurora
    sid = post(inbox)["session_id"]
    side = inbox._side()
    side.execute("UPDATE items SET state=?,outcome=?,outcome_value=?,outcome_task=?,"
                 "resolved_by=?,resolved_at=? WHERE session_id=?",
                 (state, outcome, "chosen value", "decision-task", "user", 999, sid))
    side.commit()
    before = dict(side.execute("SELECT * FROM items WHERE session_id=?", (sid,)).fetchone())
    side.close()
    # Model the physical-owner fence: neither NULL nor a foreign owner is readable.
    db.sessions[sid].update(coordination_install_id=owner, secret="foreign session text")
    reads = []
    def fenced_read(session_id):
        reads.append(session_id)
        raise authority_refusal("owner_mismatch")
    monkeypatch.setattr(db, "get_session", fenced_read)
    monkeypatch.setattr(db, "get_messages", lambda *_: pytest.fail("must not hydrate messages"))
    out = inbox.outcome("draft:example")
    assert out["state"] == state and out["item_state"] == state and out["outcome"] == outcome
    assert out["value"] == "chosen value" and out["task"] == "decision-task"
    assert out["resolved_by"] == "user" and out["resolved_at"] == 999 and out["at"] == 999
    assert out["session_snapshot"] == {"status": "unavailable", "reason": "authority_refusal"}
    assert out["revision"] is None and out["message_count"] is None and out["last_message_id"] is None
    assert "foreign session text" not in json.dumps(out) and reads == [sid]
    side = inbox._side()
    assert dict(side.execute("SELECT * FROM items WHERE session_id=?", (sid,)).fetchone()) == before
    side.close()
    # The degraded read must never be used by CAS/writer snapshots.
    with inbox._atomic() as (conn, sessions):
        with pytest.raises(authority_refusal):
            inbox._snapshot(conn, "draft:example", sessions)


def test_outcome_missing_key_does_not_read_session(aurora, monkeypatch):
    inbox, db, _ = aurora
    post(inbox)
    monkeypatch.setattr(db, "get_session", lambda *_: pytest.fail("missing key needs no session"))
    assert inbox.outcome("missing:key") is None


@pytest.mark.parametrize("error_kind", ["authority", "operational"])
def test_outcome_inbox_store_error_fails_closed(aurora, monkeypatch, authority_refusal, error_kind):
    from contextlib import contextmanager
    inbox, db, _ = aurora
    post(inbox)
    error_type = authority_refusal if error_kind == "authority" else sqlite3.OperationalError
    class BrokenStore:
        def execute(self, *_):
            raise error_type("inbox_store_refused")
    @contextmanager
    def broken_atomic():
        yield BrokenStore(), db
    monkeypatch.setattr(inbox, "_atomic", broken_atomic)
    with pytest.raises(error_type, match="inbox_store_refused"):
        inbox.outcome("draft:example")


def test_outcome_message_authority_refusal_omits_entire_snapshot(aurora, monkeypatch, authority_refusal):
    inbox, db, _ = aurora
    post(inbox)
    def refused_messages(*_):
        raise authority_refusal("owner_mismatch")
    monkeypatch.setattr(db, "get_messages", refused_messages)
    out = inbox.outcome("draft:example")
    assert out["state"] == "open" and out["outcome"] is None
    assert out["session_snapshot"] == {"status": "unavailable", "reason": "authority_refusal"}
    assert out["revision"] is None and out["message_count"] is None


def test_outcome_non_authority_session_error_fails_closed(aurora, monkeypatch):
    inbox, db, _ = aurora
    post(inbox)
    def broken_read(*_):
        raise RuntimeError("owner_mismatch")  # Text is not authority evidence.
    monkeypatch.setattr(db, "get_session", broken_read)
    with pytest.raises(RuntimeError, match="owner_mismatch"):
        inbox.outcome("draft:example")


def test_conditional_post_create_refresh_and_conflict(aurora):
    inbox, db, clock = aurora
    first = post(inbox, if_absent=True)
    assert first["applied"] and not first["updated"]
    sid = first["session_id"]
    s = db.sessions[sid]
    assert s["hidden"] and not s["archived"] and s["title"] == "Draft" and s["last_read_at"] == 0.0
    assert [m["role"] for m in db.messages[sid]] == ["assistant"]
    assert post(inbox, if_absent=True) == {"applied": False, "reason": "exists",
                                           "snapshot": inbox.outcome("draft:example")}
    clock["t"] += 10
    again = post(inbox, expected=first["snapshot"])
    assert again["applied"] and again["updated"] and again["session_id"] == sid
    assert len(db.messages[sid]) == 2 and again["snapshot"]["revision"] != first["snapshot"]["revision"]
    stale = post(inbox, expected=first["snapshot"])
    assert stale["applied"] is False and stale["reason"] == "changed"
    assert len(db.messages[sid]) == 2


def test_conditional_refresh_refuses_active_turn(aurora):
    inbox, db, _ = aurora
    first = post(inbox, if_absent=True)
    db.sessions[first["session_id"]]["active_turn_state"] = "running"
    with pytest.raises(store.ActiveTurn):
        post(inbox, expected=first["snapshot"])
    assert len(db.messages[first["session_id"]]) == 1
    assert inbox.get(first["session_id"])["updated_at"] == 1_000_000.0  # sidecar rolled back


def test_failed_control_plane_write_rolls_back_sidecar(aurora, monkeypatch):
    inbox, db, _ = aurora

    def boom(*a, **k):
        raise RuntimeError("control plane down")
    monkeypatch.setattr(db, "append_message", boom)
    with pytest.raises(RuntimeError, match="control plane down"):
        post(inbox, if_absent=True)
    assert inbox.outcome("draft:example") is None and not inbox.list()


def test_plain_post_and_list(aurora):
    inbox, db, _ = aurora
    r = post(inbox)
    [item] = inbox.list()
    assert item["session_id"] == r["session_id"] and item["unread"]


@pytest.mark.parametrize("accepted", [False, True])
def test_settle_resolves_and_is_idempotent(aurora, accepted):
    inbox, db, _ = aurora
    sid = post(inbox)["session_id"]
    if accepted:
        inbox.accept(sid)
    result = inbox.settle(sid, key="draft:example", poster="cli", outcome="posted", body="Result")
    assert result == dict(status="resolved", session_id=sid, key="draft:example", state="resolved",
                          outcome="posted", resolved_by="producer:cli")
    assert db.sessions[sid]["archived"] == (not accepted)
    assert len(db.messages[sid]) == 2 and "Result" in db.messages[sid][-1]["content"]
    out = inbox.outcome("draft:example")
    assert out["state"] == "resolved" and out["outcome"] == "posted"
    again = inbox.settle(sid, key="draft:example", poster="cli", outcome="posted", body="Retry")
    assert again["status"] == "already-settled" and len(db.messages[sid]) == 2


def test_settle_errors(aurora):
    inbox, db, _ = aurora
    sid = post(inbox)["session_id"]
    with pytest.raises(store.SettlementError, match="not_found"):
        inbox.settle("nope", key="draft:example", poster="cli", outcome="posted", body="x")
    del db.sessions[sid]
    with pytest.raises(store.SettlementError, match="session_missing"):
        inbox.settle(sid, key="draft:example", poster="cli", outcome="posted", body="x")


def test_resolve_and_archive_actions(aurora):
    inbox, db, _ = aurora
    inbox.types.define("pick", {"label": "Pick", "actions": [{"id": "yes", "label": "Yes", "kind": "resolve"}]})
    a = inbox.post("Pick one", "Body", key="pick:1", type="pick", poster="cli")["session_id"]
    b = inbox.post("Pick two", "Body", key="pick:2", type="pick", poster="cli")["session_id"]
    assert inbox.act(a, "yes")["state"] == "resolved"
    assert db.sessions[a]["archived"]
    out = inbox.outcome("pick:1")
    assert out["state"] == "resolved" and out["outcome"] == "yes"
    assert inbox.archive(b) and db.sessions[b]["archived"]
    assert inbox.outcome("pick:2")["state"] == "archived"


def test_atomic_never_touches_state_db(aurora, monkeypatch):
    inbox, db, _ = aurora
    sid = post(inbox)["session_id"]
    with closing(inbox._side()) as side:
        item = dict(side.execute("SELECT * FROM items WHERE session_id=?", (sid,)).fetchone())

    calls = []

    def query(sql, params):
        assert "FROM inbox.items WHERE key=?" in sql
        assert params == ("draft:example",)
        calls.append("query")
        return SimpleNamespace(fetchone=lambda: item)

    def config(home):
        assert home == inbox.home
        return "http://fixture.invalid", "fixture"

    def open_side(home):
        assert home == inbox.home
        return SimpleNamespace(execute=query, begin=lambda: calls.append("begin"),
                               commit=lambda: calls.append("commit"),
                               rollback=lambda: pytest.fail("unexpected CP rollback"),
                               close=lambda: calls.append("close"))

    adapter = store._load_mtime_module(HERE / "cp_sessions.py", "_hermes_inbox_cp_sessions")

    def open_sessions(home, url, token, *, read_only):
        assert (home, url, token, read_only) == (inbox.home, *config(inbox.home), False)
        calls.append("open_sessions")
        return db

    monkeypatch.setattr(adapter, "CPSessions", open_sessions)
    monkeypatch.setattr(store.Inbox, "_pg_bridge", staticmethod(
        lambda: SimpleNamespace(config=config, open_connection=open_side)))
    monkeypatch.setattr(sqlite3, "connect",
                        lambda path, *a, **kw: pytest.fail(f"unexpected SQLite open: {path}"))
    out = store.Inbox(home=inbox.home).outcome("draft:example")
    assert out["session_id"] == sid and out["state"] == "open" and out["message_count"] == 1
    assert calls == ["open_sessions", "begin", "query", "commit", "close"]
