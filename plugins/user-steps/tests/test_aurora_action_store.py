from __future__ import annotations

import importlib.util
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest


def _load_core():
    spec = importlib.util.spec_from_file_location(
        "user_steps_core_aurora_test",
        Path(__file__).resolve().parents[1] / "core.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _InMemoryPGSchemaCP:
    """In-memory SQLite-backed simulator for `/v1/stores/pg-schema/user_steps/*`."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE requests (namespace TEXT, id TEXT, session TEXT, revision INTEGER, state TEXT, resolution TEXT, PRIMARY KEY(namespace,id));
            CREATE TABLE revisions (namespace TEXT, id TEXT, revision INTEGER, body TEXT, PRIMARY KEY(namespace,id,revision));
            CREATE TABLE aliases (ref TEXT PRIMARY KEY, namespace TEXT, id TEXT);
            CREATE TABLE operations (id TEXT PRIMARY KEY, namespace TEXT, session TEXT, request TEXT, revision INTEGER, idem TEXT, fingerprint TEXT, body TEXT, UNIQUE(namespace,session,idem), UNIQUE(namespace,request,revision));
            CREATE TABLE chat_retirements (namespace TEXT, request TEXT, revision INTEGER, evidence TEXT, PRIMARY KEY(namespace,request,revision));
            CREATE TABLE clarification_upgrades (namespace TEXT, request TEXT, revision INTEGER, body TEXT, PRIMARY KEY(namespace,request,revision));
            CREATE TABLE lifecycle (namespace TEXT, id TEXT, created_at REAL, withdrawal TEXT, notified_at REAL, asked_revision INTEGER, PRIMARY KEY(namespace,id));
            CREATE TABLE withdrawal_history (namespace TEXT, id TEXT, revision INTEGER, withdrawal TEXT, PRIMARY KEY(namespace,id,revision));
            CREATE TABLE question_bindings (namespace TEXT, request TEXT, revision INTEGER, digest TEXT, body TEXT, PRIMARY KEY(namespace,request,revision));
            CREATE TABLE list_snapshots (namespace TEXT, session TEXT, source TEXT, digest TEXT, body TEXT, PRIMARY KEY(namespace,session,source));
            CREATE TABLE owner_receipts (namespace TEXT, operation TEXT, phase TEXT, fingerprint TEXT, body TEXT, PRIMARY KEY(namespace,operation,phase));
            CREATE TABLE kanban_projections (namespace TEXT NOT NULL, request_id TEXT NOT NULL, session TEXT NOT NULL, board TEXT NOT NULL, task TEXT NOT NULL, snapshot TEXT NOT NULL, request TEXT NOT NULL, PRIMARY KEY(namespace,request_id));
            CREATE TABLE kanban_projection_display (namespace TEXT NOT NULL, request_id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(namespace,request_id));
            CREATE TABLE old_ask_reviews (namespace TEXT, id TEXT, revision INTEGER, reviewed_at REAL, reason TEXT, evidence TEXT, PRIMARY KEY(namespace,id));
            """
        )
        self.lock = threading.Lock()
        self.tx_counter = 0

    def _exec_one(self, sql: str, params: list):
        cur = self.db.execute(sql, params)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [list(r) for r in cur.fetchall()] if cols else []
        return {"columns": cols, "rows": rows, "rowcount": cur.rowcount}

    def handle(self, path: str, body: dict):
        with self.lock:
            if path.endswith("/tx/begin"):
                self.tx_counter += 1
                return 200, {"tx_id": f"tx_{self.tx_counter}"}
            if "/tx/" in path and path.endswith("/exec"):
                try:
                    return 200, self._exec_one(body["sql"], body.get("params", []))
                except sqlite3.IntegrityError as exc:
                    return 409, {"error_class": "IntegrityError", "detail": str(exc)}
            if "/tx/" in path and path.endswith("/commit"):
                self.db.commit()
                return 200, {"ok": True}
            if "/tx/" in path and path.endswith("/rollback"):
                self.db.rollback()
                return 200, {"ok": True}
            if path.endswith("/exec"):
                results = []
                for st in body.get("statements", []):
                    try:
                        results.append(self._exec_one(st["sql"], st.get("params", [])))
                    except sqlite3.IntegrityError as exc:
                        return 409, {"error_class": "IntegrityError", "detail": str(exc)}
                self.db.commit()
                return 200, {"results": results}
            return 404, {"detail": "not found"}


def test_aurora_action_store_create_decide_and_zero_sqlite(tmp_path: Path, monkeypatch):
    cp = _InMemoryPGSchemaCP()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            status, payload = cp.handle(self.path, body)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "1")
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{port}")

        core = _load_core()
        sqlite_path = tmp_path / "never_created" / "actions.sqlite3"
        store = core.ActionStore(sqlite_path)
        assert store.is_aurora is True

        owner = {"gatewayId": "gw-1", "profile": "default", "storedSessionId": "sess-1"}
        rid = "11111111-1111-4111-8111-111111111111"
        req = {
            "schemaVersion": 2,
            "requestId": rid,
            "revision": 1,
            "owner": owner,
            "kind": "approval",
            "title": "Deploy Postgres backend",
            "state": "open",
            "scope": {"complete": True, "markdown": "Deploy Wave 2 Postgres backend", "sourceRefs": []},
            "limits": [],
            "exclusions": [],
            "outcomes": {"approve": "Deploy proceeds", "decline": "No deploy", "revise": "Revise plan"},
            "choices": [
                {"id": "approve", "label": "Approve", "effect": "approve"},
                {"id": "decline", "label": "Decline", "effect": "decline"},
                {"id": "revise", "label": "Request changes", "effect": "revise"},
            ],
            "aliases": [],
        }
        created = store.create(owner, req)
        assert created["requestId"] == rid
        assert store.get(owner, rid)["title"] == "Deploy Postgres backend"

        # Duplicate raises ActionError(409) via IntegrityError translation
        with pytest.raises(core.ActionError) as exc_info:
            store.create(owner, req)
        assert getattr(exc_info.value, "status", None) == 409 or "already exists" in str(exc_info.value).lower()

        # Decide works atomically
        dec = store.decide(
            owner,
            {
                "requestId": rid,
                "expectedRevision": 1,
                "choiceId": "approve",
                "idempotencyKey": "idem-1",
            },
        )
        assert dec["operation"]["intent"]["executionAuthorized"] is True
        assert dec["request"]["resolution"]["choiceId"] == "approve"

        # ZERO sqlite file or parent directory was created
        assert not sqlite_path.exists()
        assert not sqlite_path.parent.exists()
    finally:
        server.shutdown()
        server.server_close()
