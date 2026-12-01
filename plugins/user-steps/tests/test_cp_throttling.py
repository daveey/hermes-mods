"""Unit tests for Control Plane throttling and single-pass deduplication in user-steps."""
from __future__ import annotations

from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import types

import pytest


PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_pg_bridge_short_circuits_only_safe_sqlite_pragmas_and_ddl(monkeypatch):
    mod = _load("_test_cp_throttle_pg_bridge", "pg_bridge.py")
    conn = mod.CPPostgresConnection("http://127.0.0.1:9", "tok", read_only=False)
    calls = []

    def fake_post(route, payload):
        calls.append((route, payload))
        return {"results": [{"columns": ["v"], "rows": [[len(calls)]], "rowcount": 1}]}

    monkeypatch.setattr(conn, "_post", fake_post)

    # SQLite-only connection PRAGMA setters and idempotent CREATE TABLE/INDEX IF NOT EXISTS make zero HTTP calls.
    for sql in (
        "PRAGMA query_only=ON",
        "PRAGMA synchronous=FULL;",
        "PRAGMA busy_timeout=5000",
        "PRAGMA foreign_keys=ON",
        "PRAGMA temp_store=MEMORY",
        "PRAGMA cache_size=-2000",
        "PRAGMA wal_checkpoint(PASSIVE)",
        "CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_req ON requests(id);",
        "CREATE INDEX IF NOT EXISTS idx_req2 ON requests(id)",
    ):
        cur = conn.execute(sql)
        assert cur.fetchall() == []

    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA encoding").fetchone()[0] == "UTF-8"
    assert calls == []

    # PRAGMA getters, user_version, non-wal journal_mode, encoding setters, multi-statement SQL,
    # CTAS, invalid CREATE UNIQUE TABLE, ALTER TABLE, and all mutable reads ALWAYS hit CP fresh.
    must_forward = [
        "PRAGMA query_only",
        "PRAGMA synchronous",
        "PRAGMA user_version",
        "PRAGMA user_version=42",
        "PRAGMA journal_mode=DELETE",
        "PRAGMA encoding='UTF-16'",
        "PRAGMA query_only=ON; DELETE FROM requests",
        "CREATE TABLE IF NOT EXISTS t (id TEXT); INSERT INTO t VALUES ('x')",
        "CREATE TABLE IF NOT EXISTS t AS SELECT * FROM requests",
        "CREATE UNIQUE TABLE IF NOT EXISTS t (id TEXT)",
        "PRAGMA data_version",
        "PRAGMA data_version",
        "SELECT state FROM requests WHERE id=?",
        "SELECT state FROM requests WHERE id=?",
        "PRAGMA table_info(lifecycle)",
        "ALTER TABLE lifecycle ADD COLUMN extra TEXT",
    ]
    for i, sql in enumerate(must_forward, start=1):
        params = ("r1",) if "?" in sql else ()
        assert conn.execute(sql, params).fetchone()[0] == i
    assert len(calls) == len(must_forward)


def test_lineage_does_not_refetch_parent_row_twice(monkeypatch, tmp_path):
    core = _load("_test_cp_throttle_core", "core.py")
    db = tmp_path / "state.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, end_reason TEXT, source TEXT)")
    c.commit()
    c.close()

    rows = {
        "s3": ("s3", "s2", None, "desktop"),
        "s2": ("s2", "s1", "compression", "desktop"),
        "s1": ("s1", None, "compression", "desktop"),
    }
    calls = []

    def fake_row(_db, sid):
        calls.append(sid)
        return rows.get(sid)

    monkeypatch.setattr(core, "_row", fake_row)
    assert core.lineage("s3", db) == ["s3", "s2", "s1"]
    assert calls == ["s3", "s2", "s1"]
    calls.clear()
    assert core.lineage("", db) == []
    assert calls == []


def test_aurora_key_reuses_active_cards_without_redundant_get_card():
    km = _load("_test_cp_throttle_km_key", "kanban_mirror.py")
    m = object.__new__(km.Mirror)
    m.session_exists = m._user_session
    m.session_present = m._stored_session
    m.tip = m._tip

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE kanban_projections(namespace, board, task, request_id, session)")
        db.execute("CREATE TABLE requests(namespace, id, session, state)")
        db.execute("INSERT INTO kanban_projections VALUES ('ns', 'default', 't_active', 'r1', 's1')")
        db.execute("INSERT INTO requests VALUES ('ns', 'r1', 's1', 'open')")
        db.execute("INSERT INTO kanban_projections VALUES ('ns', 'default', 't_done', 'r2', 's1')")
        db.execute("INSERT INTO requests VALUES ('ns', 'r2', 's1', 'open')")

        m.store = types.SimpleNamespace(path=Path("/tmp/a.sqlite3"), _ns=lambda _o: "ns", _read=lambda: nullcontext(db))
        list_calls = []
        get_card_calls = []

        class FakeClient:
            base_url = "http://127.0.0.1:8780"
            token = "tok"

            def list_cards(self, *, status=None, limit=500):
                list_calls.append(status)
                if status == "blocked":
                    return [{"id": "t_active", "status": "blocked", "updated_at": "2026-12-01T00:00:00Z"}]
                return []

        m._aurora_kanban = FakeClient()
        m._aurora_get_card = lambda tid: get_card_calls.append(tid) or {"id": tid, "status": "done", "updated_at": "u2"}

        digest = m._key({"storedSessionId": "s1"}, True)
        assert digest is not None
        assert list_calls == ["blocked", "triage"]
        # t_active was already in list_cards; only t_done requires an extra GET /v1/cards/{id}.
        assert get_card_calls == ["t_done"]

        # Token rotation MUST change _key() digest even with identical card signatures.
        m._aurora_kanban.token = "tok-rotated"
        digest2 = m._key({"storedSessionId": "s1"}, True)
        assert digest2 is not None and digest2 != digest


def test_aurora_single_pass_dedup_cooldown_gating_and_races(monkeypatch):
    km = _load("_test_cp_throttle_km_pass", "kanban_mirror.py")
    monkeypatch.setenv("HERMES_USER_STEPS_AURORA_KEY_COOLDOWN_S", "inf")
    assert km._aurora_key_cooldown_s() == 5.0
    monkeypatch.setenv("HERMES_USER_STEPS_AURORA_KEY_COOLDOWN_S", "nan")
    assert km._aurora_key_cooldown_s() == 5.0
    monkeypatch.setenv("HERMES_USER_STEPS_AURORA_KEY_COOLDOWN_S", "5.0")

    clock = [100.0]
    monkeypatch.setattr(km.time, "monotonic", lambda: clock[0])

    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE kanban_projections(namespace, board, task, request_id, session, snapshot, request)"
        )
        db.execute("CREATE TABLE requests(namespace, id, session, state)")
        db.execute(
            "INSERT INTO kanban_projections VALUES ('ns', 'default', 't1', 'r1', 's1', ?, '{}')",
            (json.dumps({"task": "t1"}),),
        )
        db.execute("INSERT INTO requests VALUES ('ns', 'r1', 's1', 'open')")
        db.execute(
            "INSERT INTO kanban_projections VALUES ('ns', 'default', 't2', 'r2', 's_old', ?, '{}')",
            (json.dumps({"task": "t2"}),),
        )
        db.execute("INSERT INTO requests VALUES ('ns', 'r2', 's_old', 'open')")

        exec_sqls = []
        fail_read = [False]

        class CountingConn:
            def execute(self, sql, params=()):
                if fail_read[0] and "SELECT p.*" in sql:
                    raise sqlite3.OperationalError("simulated read failure")
                exec_sqls.append(sql)
                return db.execute(sql, params)

        m = object.__new__(km.Mirror)
        m.core = types.SimpleNamespace(validate_owner=lambda _o: None, ActionError=RuntimeError)
        m.store = types.SimpleNamespace(
            path=Path("/tmp/fake-actions.sqlite3"),
            _ns=lambda _o: "ns",
            _read=lambda: nullcontext(CountingConn()),
        )
        m.session_exists = m._user_session
        m.session_present = m._stored_session
        m.tip = m._tip
        m._fenced_core = lambda: True

        list_calls = []
        session_calls = []
        tip_calls = []

        class FakeClient:
            base_url = "http://127.0.0.1:8780"
            token = "tok-a"

            def list_cards(self, *, status=None, limit=500):
                list_calls.append(status)
                if status == "blocked":
                    return [
                        {"id": "t1", "status": "blocked", "updated_at": "u1", "owning_session_id": "s1"},
                        {"id": "t2", "status": "blocked", "updated_at": "u2", "owning_session_id": "s1"},
                    ]
                return []

            def get_session(self, sid):
                session_calls.append(sid)
                return {"id": sid, "parent_session_id": None, "end_reason": None, "source": "desktop"}

            def latest_descendant(self, sid):
                tip_calls.append(sid)
                return sid

        m._aurora_kanban = FakeClient()
        reconciled_bindings = []
        full_passes = [0]

        def fake_snapshot(card, owner):
            assert m._session_row(card["owning_session_id"])[0] == "s1"
            assert m._tip(card["owning_session_id"]) == "s1"
            return None

        m._aurora_snapshot = fake_snapshot

        def fake_reconcile_binding(owner, b):
            reconciled_bindings.append((owner["storedSessionId"], b["request_id"]))

        m._reconcile_binding = fake_reconcile_binding
        orig_reconcile = m._reconcile

        def counting_reconcile(owner, fenced):
            full_passes[0] += 1
            return orig_reconcile(owner, fenced)

        m._reconcile = counting_reconcile

        owner = {"gatewayId": "gw", "profile": "default", "storedSessionId": "s1"}

        # 1. First pass: _key() + _reconcile() share active_cards, dedupe session/tip, 1 projection SELECT.
        m._reconcile_local(owner, strict=False, allow_cooldown=True)
        assert list_calls == ["blocked", "triage"]
        assert session_calls == ["s1"]
        assert tip_calls == ["s1"]
        assert full_passes[0] == 1
        assert reconciled_bindings == [("s1", "r1"), ("s_old", "r2")]
        assert len([s for s in exec_sqls if "SELECT p.* FROM kanban_projections" in s]) == 1

        # Verify plaintext bearer token is NEVER stored in cooldown dict keys.
        assert all("tok-a" not in str(k) for k in km._AURORA_POLL_COOLDOWN)

        # 2. Direct calls outside _reconcile_local() are NEVER cached.
        m._session_row("s1")
        m._tip("s1")
        assert session_calls == ["s1", "s1"]
        assert tip_calls == ["s1", "s1"]

        # 3. Background poll (allow_cooldown=True) within cooldown (2s < 5s) skips _key().
        clock[0] += 2.0
        list_calls.clear()
        m._reconcile_local(owner, strict=False, allow_cooldown=True)
        assert list_calls == []

        # 4. Explicit synchronous Mirror.reconcile(owner) (allow_cooldown=False) ALWAYS bypasses cooldown.
        m._reconcile_local(owner, strict=False)
        assert list_calls == ["blocked", "triage"]

        # 5. Token rotation bypasses cooldown AND does NOT hit stale _MEMO from old token -> runs full pass.
        list_calls.clear()
        m._aurora_kanban.token = "tok-b"
        m._reconcile_local(owner, strict=False, allow_cooldown=True)
        assert list_calls == ["blocked", "triage"]
        assert full_passes[0] == 2

        # 6. An unhandled exception clears cooldown AND resets _AURORA_PASS_CACHE.
        clock[0] += 6.0
        list_calls.clear()
        fail_read[0] = True
        with pytest.raises(sqlite3.OperationalError, match="simulated read failure"):
            m._reconcile_local(owner, strict=False, force_full=True)
        assert km._AURORA_PASS_CACHE.get() is None
        fail_read[0] = False
        list_calls.clear()
        m._reconcile_local(owner, strict=False, allow_cooldown=True)
        assert list_calls == ["blocked", "triage"]

        # 7. Concurrent clear race: an older started timestamp cannot overwrite a newer clear.
        ckey = m._aurora_poll_key(km.encoded(owner))
        older_start = clock[0] - 1.0
        km._clear_aurora_poll(ckey)
        km._mark_aurora_poll_clean(ckey, older_start)
        assert ckey not in km._AURORA_POLL_COOLDOWN


def test_kanban_mirror_batch_prefetch_single_pass_and_404_fallback(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    km = _load("_test_cp_throttle_km_batch", "kanban_mirror.py")
    state = {"posts": [], "gets": [], "batch_status": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, code, body):
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["posts"].append((self.path, body))
            if state["batch_status"] != 200:
                return self.respond(state["batch_status"], {"detail": "not supported"})
            if state.get("malformed"):
                return self.respond(200, {"unexpected": True})
            sids = body.get("session_ids") or []
            return self.respond(200, {
                "sessions": {
                    sid: {"id": sid, "parent_session_id": None, "end_reason": None, "source": "desktop"}
                    for sid in sids if sid != "missing"
                }
            })

        def do_GET(self):
            state["gets"].append(self.path)
            if self.path.startswith("/v1/cards"):
                cards = [
                    {"id": "t1", "status": "blocked", "updated_at": "u1", "owning_session_id": "s1"},
                    {"id": "t2", "status": "blocked", "updated_at": "u2", "owning_session_id": "s2"},
                ] if "status=blocked" in self.path else []
                return self.respond(200, {"cards": cards})
            sid = self.path.rsplit("/", 1)[-1]
            if sid == "missing":
                return self.respond(404, {})
            return self.respond(200, {
                "session": {"id": sid, "parent_session_id": None, "end_reason": None, "source": "desktop"}
            })

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = km._AuroraKanbanClient(f"http://127.0.0.1:{server.server_port}", "tok-batch")
        # 1. Batch endpoint fetches N sessions in 1 POST with 0 individual GETs.
        got = client.get_sessions_batch(["s1", "s2", "missing", "s1"])
        assert set(got.keys()) == {"s1", "s2"}
        assert len(state["posts"]) == 1
        assert state["posts"][0] == ("/v1/sessions/batch", {"session_ids": ["s1", "s2", "missing"]})
        assert state["gets"] == []

        # 2. Clean fallback to per-ID GET on both 404 and 405.
        for code in (404, 405):
            state["posts"].clear()
            state["gets"].clear()
            state["batch_status"] = code
            got_fb = client.get_sessions_batch(["s1", "missing", "s2"])
            assert set(got_fb.keys()) == {"s1", "s2"}
            assert len(state["posts"]) == 1
            assert state["gets"] == ["/v1/sessions/s1", "/v1/sessions/missing", "/v1/sessions/s2"]

        # 3. HTTP 500 raises OSError WITHOUT falling back to per-ID GETs.
        state["posts"].clear()
        state["gets"].clear()
        state["batch_status"] = 500
        with pytest.raises(OSError, match="Aurora HTTP 500"):
            client.get_sessions_batch(["s1", "s2"])
        assert state["gets"] == []

        # 4. Malformed HTTP 200 payload (missing "sessions" dict) fails closed with ValueError.
        state["batch_status"] = 200
        state["malformed"] = True
        with pytest.raises(ValueError, match="invalid sessions payload"):
            client.get_sessions_batch(["s1"])
        state["malformed"] = False

        # 5. Full Mirror._reconcile_local() prefetches active-card sessions in 1 batch POST
        #    into _AURORA_PASS_CACHE with 0 per-ID GET /v1/sessions/* calls, and clears on exit.
        state["posts"].clear()
        state["gets"].clear()
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.execute(
                "CREATE TABLE kanban_projections(namespace, board, task, request_id, session, snapshot, request)"
            )
            db.execute("CREATE TABLE requests(namespace, id, session, state)")
            m = object.__new__(km.Mirror)
            m.core = types.SimpleNamespace(validate_owner=lambda _o: None, ActionError=RuntimeError)
            m.store = types.SimpleNamespace(
                path=Path("/tmp/fake-batch-actions.sqlite3"),
                _ns=lambda _o: "ns",
                _read=lambda: nullcontext(db),
            )
            m.session_exists = m._user_session
            m.session_present = m._stored_session
            m.tip = m._tip
            m._fenced_core = lambda: True
            m._aurora_kanban = client
            seen_rows = []
            def fake_snap(card, owner):
                seen_rows.append(m._session_row(card["owning_session_id"]))
                return None
            m._aurora_snapshot = fake_snap
            owner = {"gatewayId": "gw", "profile": "default", "storedSessionId": "s1"}
            m._reconcile_local(owner, strict=False, force_full=True)
            assert [r[0] for r in seen_rows] == ["s1", "s2"]
            assert state["posts"] == [("/v1/sessions/batch", {"session_ids": ["s1", "s2"]})]
            assert not any(p.startswith("/v1/sessions/") for p in state["gets"])
            assert km._AURORA_PASS_CACHE.get() is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
