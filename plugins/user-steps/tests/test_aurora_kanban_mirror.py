from __future__ import annotations

import importlib.util
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeAuroraKanbanCP:
    def __init__(self):
        self.cards: dict[str, dict] = {}
        self.comments: dict[str, list[dict]] = {}
        self.sessions: dict[str, dict] = {}
        self.actions: list[tuple[str, str]] = []

    def handle(self, method: str, full_path: str, body: dict | None):
        parsed = urllib.parse.urlsplit(full_path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if method == "GET" and path == "/v1/cards":
            st = qs.get("status")
            cards = [c for c in self.cards.values() if st is None or c["status"] == st]
            return 200, {"cards": cards}

        if method == "GET" and path.startswith("/v1/cards/"):
            cid = urllib.parse.unquote(path.split("/v1/cards/", 1)[1])
            card = self.cards.get(cid)
            if card is None:
                return 404, {"detail": "not found"}
            return 200, {"card": card, "comments": list(self.comments.get(cid, [])), "runs": [], "dependencies": []}

        if method == "POST" and path.startswith("/v1/cards/") and path.endswith("/comments"):
            cid = urllib.parse.unquote(path[len("/v1/cards/") : -len("/comments")])
            self.comments.setdefault(cid, []).append({"author": body["author"], "body": body["body"]})
            return 200, {"ok": True}

        if method == "POST" and path.startswith("/v1/cards/"):
            rest = path[len("/v1/cards/") :]
            cid, action = rest.rsplit("/", 1)
            cid = urllib.parse.unquote(cid)
            self.actions.append((cid, action))
            if cid in self.cards:
                if action == "archive":
                    self.cards[cid]["status"] = "archived"
                elif action in ("unblock", "release"):
                    self.cards[cid]["status"] = "ready"
            return 200, {"ok": True}

        if method == "GET" and path.startswith("/v1/sessions/") and path.endswith("/latest-descendant"):
            sid = urllib.parse.unquote(path[len("/v1/sessions/") : -len("/latest-descendant")])
            return 200, {"session_id": sid}

        if method == "GET" and path.startswith("/v1/sessions/"):
            sid = urllib.parse.unquote(path[len("/v1/sessions/") :])
            s = self.sessions.get(sid)
            if s is None:
                return 404, {"detail": "not found"}
            return 200, {"session": s}

        return 404, {"detail": f"unhandled {method} {path}"}


def test_aurora_kanban_mirror_projects_withdraws_and_delivers_without_kanban_db(tmp_path: Path, monkeypatch):
    cp = _FakeAuroraKanbanCP()
    cp.sessions["sess_1"] = {"id": "sess_1", "parent_session_id": None, "end_reason": None, "source": "desktop"}
    cp.cards["t_live_1"] = {
        "id": "t_live_1",
        "title": "Approve deploy",
        "status": "blocked",
        "block_kind": "needs_input",
        "owning_session_id": "sess_1",
        "blocking_question": json.dumps({
            "action": "Choose deployment target for release #140",
            "interaction": "reply",
            "scope": (
                "Situation: Staging checks passed and production is ready for release #140.\n"
                "Options:\n"
                "A) Deploy to production now: ships immediately; reversible via rollback.\n"
                "B) Hold in staging: waits for tomorrow's window; zero risk.\n"
                "Recommend: A - all checks are green."
            ),
            "choices": [
                {"label": "A: Deploy to production now (recommended)", "value": "A"},
                {"label": "B: Hold in staging", "value": "B"},
            ],
        }),
        "blocking_choices": [],
        "updated_at": "2026-11-30T17:00:00+00:00",
        "metadata": {},
    }

    class Handler(BaseHTTPRequestHandler):
        def _run(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            status, payload = cp.handle(method, self.path, body)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._run("GET")

        def do_POST(self):
            self._run("POST")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
        monkeypatch.setenv("HERMES_AURORA_KANBAN_FORCE", "1")
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")

        core = _load("us_core_akm", "core.py")
        km = _load("us_km_akm", "kanban_mirror.py")

        store = core.ActionStore(tmp_path / "actions.sqlite3")
        nonexistent_kanban = tmp_path / "must_never_exist" / "kanban.db"
        mirror = km.Mirror(core, store, boards={"default": nonexistent_kanban})
        assert mirror._aurora_kanban is not None

        owner = {"gatewayId": "gw-1", "profile": "default", "storedSessionId": "sess_1"}
        mirror.reconcile(owner)

        # 1. Blocked card in Aurora was projected into ActionStore
        reqs = store.requests(owner)
        assert len(reqs) == 1
        assert reqs[0]["state"] == "open"
        assert "Choose deployment target" in reqs[0]["scope"]["markdown"] or "Approve deploy" in reqs[0]["title"]
        assert not nonexistent_kanban.exists()

        # 2. When card is released (-> ready) in Aurora, reconcile withdraws the ask automatically!
        cp.cards["t_live_1"]["status"] = "ready"
        cp.cards["t_live_1"]["updated_at"] = "2026-11-30T17:05:00+00:00"
        mirror.reconcile(owner)
        assert store.requests(owner) == []
        withdrawn = store.requests(owner, include_withdrawn=True)
        assert withdrawn[0]["state"] == "withdrawn"
        assert not nonexistent_kanban.exists()

        # 3. Re-blocking card projects fresh ask and deliver() + readback() operate strictly via Aurora
        cp.cards["t_live_1"]["status"] = "blocked"
        cp.cards["t_live_1"]["updated_at"] = "2026-11-30T17:10:00+00:00"
        mirror.reconcile(owner)
        reqs2 = store.requests(owner)
        assert len(reqs2) == 1
        req2 = reqs2[0]
        dec = store.decide(
            owner,
            {
                "requestId": req2["requestId"],
                "expectedRevision": req2["revision"],
                "choiceId": req2["choices"][0]["id"],
                "revisionText": req2["choices"][0]["label"],
                "idempotencyKey": "idem-aurora-1",
            },
        )
        op = dec["operation"]
        receipt = mirror.deliver(op)
        assert receipt["operationId"] == op["operationId"]
        assert mirror.readback(op, receipt) is True
        assert cp.cards["t_live_1"]["status"] == "ready"
        assert ("t_live_1", "unblock") in cp.actions
        assert not nonexistent_kanban.exists()
    finally:
        server.shutdown()
        server.server_close()


def test_aurora_kanban_mirror_demotes_hollow_card_ask_and_preserves_metadata_brief(tmp_path: Path, monkeypatch):
    cp = _FakeAuroraKanbanCP()
    cp.sessions["sess_2"] = {"id": "sess_2", "parent_session_id": None, "end_reason": None, "source": "desktop"}
    # Card 1: stripped Aurora blocking_question pointing to comments with empty choices -> must demote to needs_context
    cp.cards["t_hollow_1"] = {
        "id": "t_hollow_1",
        "title": "BB CI: implement reviewed Setup coverage prerequisite and prove production reuse",
        "status": "blocked",
        "block_kind": "needs_input",
        "owning_session_id": "sess_2",
        "blocking_question": (
            "1) Read the Situation and Options on this card (or comments 21321 and 21454).\n"
            "2) Reply A, B or C (C recommended) in this chat, or comment it on the card.\n"
            "3) Unblock the card."
        ),
        "blocking_choices": [],
        "updated_at": "2026-12-01T03:03:38+00:00",
        "metadata": {},
    }
    # Card 2: full human_request preserved in metadata -> stays open with real options & recommendation
    cp.cards["t_full_1"] = {
        "id": "t_full_1",
        "title": "BB CI: full brief preserved",
        "status": "blocked",
        "block_kind": "needs_input",
        "owning_session_id": "sess_2",
        "blocking_question": "Choose how to resolve BB CI reuse",
        "blocking_choices": [
            {"label": "A: Close card with PR #1033 landed", "value": "A"},
            {"label": "B: Expand scope to workflow redesign", "value": "B"},
            {"label": "C: Fix AudioBridgeHandoffTests first (recommended)", "value": "C"},
        ],
        "updated_at": "2026-12-01T03:05:00+00:00",
        "metadata": {
            "human_request": {
                "action": "Choose how to resolve BB CI reuse",
                "why_human": "Tried: measured releases #137-#139. Only you can: change card scope.",
                "interaction": "reply",
                "scope": (
                    "Situation: PR #1033 landed, but releases #137-#139 fell back and failed on AudioBridgeHandoffTests.\n"
                    "Options:\n"
                    "A) Close card with PR #1033 landed: marks Setup done; reuse stays open.\n"
                    "B) Expand scope to workflow redesign: changes CI workflow; higher effort.\n"
                    "C) Fix AudioBridgeHandoffTests first: unblocks red releases; smallest blast radius.\n"
                    "Recommend: C - gets green releases before redesigning reuse."
                ),
                "choices": [
                    {"label": "A: Close card with PR #1033 landed", "value": "A"},
                    {"label": "B: Expand scope to workflow redesign", "value": "B"},
                    {"label": "C: Fix AudioBridgeHandoffTests first (recommended)", "value": "C"},
                ],
            }
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def _run(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            status, payload = cp.handle(method, self.path, body)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._run("GET")

        def do_POST(self):
            self._run("POST")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
        monkeypatch.setenv("HERMES_AURORA_KANBAN_FORCE", "1")
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")

        core = _load("us_core_akm2", "core.py")
        km = _load("us_km_akm2", "kanban_mirror.py")
        store = core.ActionStore(tmp_path / "actions2.sqlite3")
        mirror = km.Mirror(core, store, boards={"default": tmp_path / "never.db"})
        owner = {"gatewayId": "gw-1", "profile": "default", "storedSessionId": "sess_2"}
        mirror.reconcile(owner)

        by_card = {r["scope"]["sourceRefs"][0]["id"]: r for r in store.requests(owner)}
        assert by_card["t_hollow_1"]["state"] == "needs_context"
        assert "hollow_meta_reference" in by_card["t_hollow_1"].get("brief_gaps", [])
        assert "mismatched_fallback_choices" in by_card["t_hollow_1"].get("brief_gaps", [])

        assert by_card["t_full_1"]["state"] == "open"
        assert len(by_card["t_full_1"]["brief"]["options"]) == 3
        assert by_card["t_full_1"]["brief"]["recommendation"]["letter"] == "C"
    finally:
        server.shutdown()
        server.server_close()
