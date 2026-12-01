"""Hermetic CP regressions: no production endpoints or database required."""
from contextlib import nullcontext
import importlib.util
import sqlite3
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import types

import pytest

spec = importlib.util.spec_from_file_location("kanban_aurora_safety", Path(__file__).parents[1] / "kanban_mirror.py")
km = importlib.util.module_from_spec(spec)
spec.loader.exec_module(km)


class ActionError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@pytest.fixture
def cp():
    state = dict(status="blocked", comments=[], posts=[], gets=[], failure=None,
                 session=None, tip="s1")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            state["gets"].append((self.path, self.headers.get("Authorization")))
            card = dict(id="t1", status=state["status"], title=self.headers.get("Authorization"))
            if self.path.endswith("latest-descendant"):
                result = dict(session_id=state["tip"])
            elif self.path.startswith("/v1/sessions/"):
                if state["session"] is None:
                    return self.respond(404, {})
                result = dict(session=state["session"])
            elif self.path.startswith("/v1/cards?"):
                result = dict(cards=[card])
            else:
                result = dict(card=card, comments=state["comments"], runs=[])
            self.respond(200, result)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            action = self.path.rsplit("/", 1)[-1]
            state["posts"].append(action)
            if action == "comments":
                state["comments"].append(dict(author=body["author"], body=body["body"]))
            elif state["failure"]:
                return self.respond(state["failure"], dict(error="injected failure"))
            else:
                state["status"] = "archived" if action == "archive" else "ready"
            self.respond(200, dict(ok=True))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


def mirror(cp, value="unblock", other=None, choices=False):
    state, url = cp
    m = object.__new__(km.Mirror)
    m.core = types.SimpleNamespace(ActionError=ActionError)
    m._aurora_kanban = km._AuroraKanbanClient(url, "test-token")
    m._aurora_card_cache = {}
    m._aurora_session_cache = {}
    m._aurora_tip_cache = {}
    ask = dict(action="Choose", interaction="reply")
    if choices:
        ask["choices"] = [dict(label=value, value=value)]
    snapshot = dict(task="t1", session="s1", generation="g1", title="Example", ask=ask)
    binding = dict(board="default", task="t1", snapshot=km.encoded(snapshot),
                   request=json.dumps(dict(choices=[dict(id="card-0"), dict(id="answer-text")])) )
    m._bound = lambda op: binding
    m._read_snapshot = lambda *a, **kw: snapshot
    op = dict(operationId="op1", owner={}, intent={}, decision=dict(choiceId="card-0"))
    if other is not None:
        op["decision"]["choiceId"] = "answer-text"
        op["provenance"] = dict(type="kanban_other", version=1)
        op["intent"] = dict(revisionText=other, executionAuthorized=False, permissionGrants=[])
    return m, op, binding


@pytest.mark.parametrize("failure", [500, 404])
def test_mutation_failure_is_not_a_receipt(cp, failure):
    state, _ = cp
    m, op, binding = mirror(cp)
    state["failure"] = failure
    # CP has no atomic idempotent operation/receipt contract: refuse BEFORE any write.
    for attempt in range(2):
        with pytest.raises(ActionError, match="idempotent"):
            m.deliver(op)
        assert m._aurora_receipt(binding, op) is None
    assert state["posts"] == []
    assert state["status"] == "blocked"


@pytest.mark.parametrize("word", ["archive", "release", "replan"])
def test_other_never_dispatches_reserved_lifecycle_text(cp, word):
    m, op, _ = mirror(cp, other=word)
    with pytest.raises(ActionError, match="idempotent"):
        m.deliver(op)
    assert cp[0]["posts"] == []


@pytest.mark.parametrize("value", ["archive", "release", "replan"])
def test_custom_choice_values_are_not_authorized_system_actions(cp, value):
    m, op, _ = mirror(cp, value=value, choices=True)
    with pytest.raises(ActionError, match="idempotent"):
        m.deliver(op)
    assert cp[0]["posts"] == []


def test_comment_only_cannot_certify_failed_legacy_delivery(cp):
    m, op, binding = mirror(cp)
    cp[0]["comments"] = [dict(author="user-steps", body="Operation: op1")]
    assert m._aurora_receipt(binding, op) is None
    assert not m.readback(op, dict(operationId="op1"))


@pytest.mark.parametrize("failure", [500, 404])
def test_legacy_partial_write_retry_never_certifies_or_replays(cp, failure):
    state, _ = cp
    m, op, binding = mirror(cp)
    m._aurora_kanban.add_comment("t1", "user-steps", "Operation: op1")
    state["failure"] = failure
    with pytest.raises(OSError, match=str(failure)):
        m._aurora_kanban.card_action("t1", "unblock")
    state["failure"] = None
    for _ in range(2):
        with pytest.raises(ActionError, match="idempotent"):
            m.deliver(op)
        assert m._aurora_receipt(binding, op) is None
        assert not m.readback(op, None)
    assert state["posts"] == ["comments", "unblock"]
    assert state["status"] == "blocked"


def test_slow_pre_mutation_read_cannot_repopulate_stale_cache(cp):
    state, _ = cp
    m, _, _ = mirror(cp)
    original = m._aurora_kanban._req
    captured, finish = threading.Event(), threading.Event()
    results = []

    def slow(method, path, **kwargs):
        response = original(method, path, **kwargs)
        if threading.current_thread().name == "slow-read":
            captured.set()
            assert finish.wait(3)
        return response

    m._aurora_kanban._req = slow
    worker = threading.Thread(target=lambda: results.append(m._aurora_get_card_full("t1")), name="slow-read")
    worker.start()
    try:
        assert captured.wait(3)
        state["status"] = "archived"
        assert m._aurora_get_card_full("t1")["status"] == "archived"
    finally:
        finish.set()
        worker.join(3)
    assert not worker.is_alive()
    assert results[0]["status"] == "blocked"
    # The old in-flight caller may observe its old snapshot, but cannot poison
    # any subsequent action validation/readback with a stale cache fill.
    assert m._aurora_get_card_full("t1")["status"] == "archived"


def test_mutating_404_raises_and_never_becomes_empty_success(cp):
    m, _, _ = mirror(cp)
    cp[0]["failure"] = 404
    with pytest.raises(OSError, match="404"):
        m._aurora_kanban.card_action("t1", "unblock")


def test_list_does_not_seed_detail_or_hide_reopened_card(cp):
    m, _, _ = mirror(cp)
    client = m._aurora_kanban
    client.list_cards(status="blocked")
    assert m._aurora_get_card_full("t1")["id"] == "t1"
    cp[0]["status"] = "archived"
    assert m._aurora_get_card_full("t1")["status"] == "archived"
    cp[0]["status"] = "blocked"
    assert m._aurora_get_card_full("t1")["status"] == "blocked"


def test_auth_isolation_and_token_rotation(cp):
    _, url = cp
    a = km._AuroraKanbanClient(url, "a")
    b = km._AuroraKanbanClient(url, "b")
    assert a.get_card("t1")["card"]["title"] == "Bearer a"
    assert b.get_card("t1")["card"]["title"] == "Bearer b"
    assert a.list_cards()[0]["title"] == "Bearer a"
    assert b.list_cards()[0]["title"] == "Bearer b"
    a.token = "rotated"
    assert a.get_card("t1")["card"]["title"] == "Bearer rotated"
    assert a.list_cards()[0]["title"] == "Bearer rotated"


def test_new_session_and_compression_are_immediately_visible(cp):
    m, _, _ = mirror(cp)
    assert m._session_row("s1") is None
    cp[0]["session"] = dict(id="s1", source="cli", parent_session_id=None, end_reason=None)
    assert m._session_row("s1")[0] == "s1"
    assert m._tip("s1") == "s1"
    cp[0]["tip"] = "s2"
    assert m._tip("s1") == "s2"
    cp[0]["session"]["end_reason"] = "compressed"
    assert m._session_row("s1")[2] == "compressed"


def test_key_drops_terminal_bindings_but_keeps_open_and_missing_requests(cp):
    m, _, _ = mirror(cp)
    m.session_exists, m.session_present, m.tip = m._user_session, m._stored_session, m._tip
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE kanban_projections(namespace, board, task, request_id, session)")
        db.execute("CREATE TABLE requests(namespace, id, session, state)")
        for state in ("resolved", "superseded", "cancelled", "withdrawn", "open", "needs_context"):
            db.execute("INSERT INTO kanban_projections VALUES ('ns', 'default', ?, ?, 's1')", (state, state))
            db.execute("INSERT INTO requests VALUES ('ns', ?, 's1', ?)", (state, state))
        db.execute("INSERT INTO kanban_projections VALUES ('ns', 'default', 'missing', 'missing', 's1')")
        # A terminal request in another session/namespace cannot hide this binding.
        db.execute("INSERT INTO requests VALUES ('ns', 'missing', 'other', 'resolved')")
        db.execute("INSERT INTO requests VALUES ('other', 'missing', 's1', 'resolved')")
        m.store = types.SimpleNamespace(_ns=lambda owner: "ns", _read=lambda: nullcontext(db))
        fetched = []
        m._aurora_kanban.list_cards = lambda **kw: []
        m._aurora_get_card = lambda tid: fetched.append(tid) or dict(status="blocked", updated_at="g1")
        assert m._key({}, None) is not None
        assert sorted(fetched) == ["missing", "needs_context", "open"]


def test_unsupported_replan_is_not_offered(cp):
    m, _, _ = mirror(cp)
    m.session_present = lambda sid: True
    m.tip = lambda sid: sid
    snap = m._aurora_overdue_snapshot(dict(id="t1", status="triage", owning_session_id="s1"), dict(storedSessionId="s1"))
    assert snap is not None
    assert all(c["value"] != "replan" for c in snap["ask"]["choices"])
