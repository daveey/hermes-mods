"""Aurora decision-obligation collection tests without user-steps."""
import copy
import json
import sqlite3
import types
import uuid
from contextlib import contextmanager

import pytest

import test_session_outcome as helpers

home = helpers.home
fake = helpers.fake
plugin = helpers.plugin


class FakeActionStore:
    def __init__(self, db_path, *, read_only=False):
        self.db_path = db_path
        self.read_only = read_only
        if not read_only:
            with sqlite3.connect(db_path) as conn:
                conn.executescript(
                    "CREATE TABLE IF NOT EXISTS requests (namespace TEXT, id TEXT, session TEXT, body TEXT);"
                    "CREATE TABLE IF NOT EXISTS operations (namespace TEXT, session TEXT, body TEXT);"
                )

    def _ns(self, owner):
        return json.dumps([owner["gatewayId"], owner["profile"]], sort_keys=True)

    @contextmanager
    def _read(self):
        try:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
            conn.execute("select 1 from sqlite_master limit 1")
        except sqlite3.OperationalError:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=rw", uri=True)
            conn.execute("PRAGMA query_only=ON")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _get(self, conn, owner, rid):
        row = conn.execute(
            "SELECT body FROM requests WHERE namespace=? AND id=? AND session=?",
            (self._ns(owner), rid, owner["storedSessionId"]),
        ).fetchone()
        return json.loads(row["body"])

    def put_request(self, owner, request):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO requests VALUES (?,?,?,?)",
                (self._ns(owner), request["requestId"], owner["storedSessionId"], json.dumps(request)),
            )

    def put_operation(self, owner, operation):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO operations VALUES (?,?,?)",
                (self._ns(owner), owner["storedSessionId"], json.dumps(operation)),
            )


@pytest.fixture
def action(plugin, tmp_path):
    mod = plugin._load_sibling("session_outcome_decision_obligations", "session-outcome/decision_obligations.py")
    db_path = tmp_path / "aurora-actions.sqlite3"
    owner = dict(gatewayId="example-install", profile="default", storedSessionId="S1")
    store = FakeActionStore(db_path)
    rid = str(uuid.uuid4())
    request = {
        "requestId": rid,
        "title": "Select a configuration",
        "state": "open",
        "owner": dict(owner),
        "aliases": [],
        "choices": [{"id": "c1", "label": "One"}, {"id": "c2", "label": "Two"}],
    }
    store.put_request(owner, request)
    opens = []

    def make_store(*, read_only=False):
        opens.append(read_only)
        assert read_only is True, "status provider must never initialize/migrate storage"
        return FakeActionStore(db_path, read_only=True)

    us = types.SimpleNamespace(
        is_aurora_actions=lambda: True,
        ActionStore=make_store,
        server_owner=lambda sid: dict(owner, storedSessionId=sid),
        lineage=lambda sid, *a: [sid],
    )
    return mod, us, owner, store, request, opens


def test_collect_never_opens_writable_action_store(action):
    mod, us, owner, store, request, opens = action
    opened, pending = mod.collect(us, "S1", [])
    assert len(opened) == 1
    assert opened[0]["question" if "question" in opened[0] else "text"] == "Select a configuration"
    assert pending == []
    assert opens == [True]


def test_open_and_pending_have_distinct_responsibility(action):
    mod, us, owner, store, request, _ = action
    opened, pending = mod.collect(us, "S1", [])
    assert [i["id"] for i in opened] == [request["requestId"]]
    assert pending == []

    op_id = str(uuid.uuid4())
    store.put_operation(owner, {
        "operationId": op_id,
        "owner": dict(owner),
        "dispatchState": "pending",
        "intent": {"request": copy.deepcopy(request)},
    })
    with sqlite3.connect(store.db_path) as conn:
        resolved = dict(request, state="resolved", resolution={"operationId": op_id})
        conn.execute("UPDATE requests SET body=? WHERE id=?", (json.dumps(resolved), request["requestId"]))

    opened, pending = mod.collect(us, "S1", [])
    assert opened == []
    assert pending == [{
        "kind": "goal",
        "id": "decision-answer:" + op_id,
        "label": "Answer pending on agent: Select a configuration",
        "state": "pending",
    }]


@pytest.mark.parametrize("terminal", ["delivered", "cancelled"])
def test_terminal_outbox_disposes_obligation(action, terminal):
    mod, us, owner, store, request, _ = action
    op_id = str(uuid.uuid4())
    store.put_operation(owner, {
        "operationId": op_id,
        "owner": dict(owner),
        "dispatchState": terminal,
        "intent": {"request": copy.deepcopy(request)},
    })
    with sqlite3.connect(store.db_path) as conn:
        resolved = dict(request, state="resolved", resolution={"operationId": op_id})
        conn.execute("UPDATE requests SET body=? WHERE id=?", (json.dumps(resolved), request["requestId"]))
    assert mod.collect(us, "S1", []) == ([], [])


def test_foreign_session_does_not_hold_this_chat(action):
    mod, us, owner, store, request, _ = action
    op_id = str(uuid.uuid4())
    store.put_operation(owner, {
        "operationId": op_id,
        "owner": dict(owner),
        "dispatchState": "pending",
        "intent": {"request": copy.deepcopy(request)},
    })
    assert mod.collect(us, "T1", []) == ([], [])


def test_non_aurora_returns_legacy_unchanged(tmp_path):
    spec = helpers._load()
    mod = spec._load_sibling("session_outcome_decision_obligations", "session-outcome/decision_obligations.py")
    assert mod.collect(None, "S1", [{"id": "step_1"}]) == ([{"id": "step_1"}], [])
    non_aurora = types.SimpleNamespace(is_aurora_actions=lambda: False)
    assert mod.collect(non_aurora, "S1", [{"id": "step_1"}]) == ([{"id": "step_1"}], [])
