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


def test_pg_bridge_short_circuits_sqlite_pragmas_and_idempotent_ddl(monkeypatch):
    mod = _load("_test_cp_throttle_pg_bridge", "pg_bridge.py")
    conn = mod.CPPostgresConnection("http://127.0.0.1:9", "tok", read_only=False)
    calls = []

    def fake_post(route, payload):
        calls.append((route, payload))
        return {"results": [{"columns": ["v"], "rows": [[len(calls)]], "rowcount": 1}]}

    monkeypatch.setattr(conn, "_post", fake_post)

    # SQLite-only PRAGMAs and idempotent CREATE IF NOT EXISTS make zero HTTP calls.
    for sql in (
        "PRAGMA query_only=ON",
        "PRAGMA synchronous=FULL",
        "PRAGMA busy_timeout=5000",
        "PRAGMA foreign_keys=ON",
        "PRAGMA temp_store=MEMORY",
        "PRAGMA cache_size=-2000",
        "PRAGMA wal_checkpoint(PASSIVE)",
        "PRAGMA user_version",
        "CREATE TABLE IF NOT EXISTS requests (id TEXT)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_req ON requests(id)",
    ):
        cur = conn.execute(sql)
        assert cur.fetchall() == []

    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA encoding").fetchone()[0] == "UTF-8"
    assert calls == []

    # Mutable reads, data_version, table_info, ALTER TABLE, and writes ALWAYS hit CP fresh.
    assert conn.execute("PRAGMA data_version").fetchone()[0] == 1
    assert conn.execute("PRAGMA data_version").fetchone()[0] == 2
    assert conn.execute("SELECT state FROM requests WHERE id=?", ("r1",)).fetchone()[0] == 3
    assert conn.execute("SELECT state FROM requests WHERE id=?", ("r1",)).fetchone()[0] == 4
    assert conn.execute("PRAGMA table_info(lifecycle)").fetchone()[0] == 5
    assert conn.execute("ALTER TABLE lifecycle ADD COLUMN extra TEXT").fetchone()[0] == 6
    assert len(calls) == 6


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
    # Exactly once per session in the chain (s3, s2, s1) — never re-fetching s2 or s1.
    assert calls == ["s3", "s2", "s1"]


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

        m.store = types.SimpleNamespace(_ns=lambda _o: "ns", _read=lambda: nullcontext(db))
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


def test_aurora_single_pass_dedup_and_non_strict_cooldown(monkeypatch):
    km = _load("_test_cp_throttle_km_pass", "kanban_mirror.py")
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

        class CountingConn:
            def execute(self, sql, params=()):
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

        def fake_snapshot(card, owner):
            # Exercise _session_row and _tip twice for the same session inside one pass.
            assert m._session_row(card["owning_session_id"])[0] == "s1"
            assert m._tip(card["owning_session_id"]) == "s1"
            return None

        m._aurora_snapshot = fake_snapshot
        m._reconcile_binding = lambda owner, b: reconciled_bindings.append((owner["storedSessionId"], b["request_id"]))

        owner = {"gatewayId": "gw", "profile": "default", "storedSessionId": "s1"}

        # First pass: runs _key() + _reconcile().
        # list_cards must be called ONCE per status (reused from _key() into _reconcile()).
        # get_session / latest_descendant must be called ONCE for "s1" across both cards.
        # kanban_projections bindings + older must be fetched in ONE SELECT query.
        m._reconcile_local(owner, strict=False)
        assert list_calls == ["blocked", "triage"]
        assert session_calls == ["s1"]
        assert tip_calls == ["s1"]
        assert reconciled_bindings == [("s1", "r1"), ("s_old", "r2")]
        proj_selects = [s for s in exec_sqls if "SELECT p.* FROM kanban_projections" in s]
        assert len(proj_selects) == 1

        # Outside _reconcile_local(), direct calls are NEVER cached.
        m._session_row("s1")
        m._tip("s1")
        assert session_calls == ["s1", "s1"]
        assert tip_calls == ["s1", "s1"]

        # Non-strict poll within cooldown (2s < 5s): zero additional list_cards calls.
        clock[0] += 2.0
        list_calls.clear()
        m._reconcile_local(owner, strict=False)
        assert list_calls == []

        # strict=True ALWAYS bypasses the non-strict cooldown.
        m._reconcile_local(owner, strict=True)
        assert list_calls == ["blocked", "triage"]

        # Token rotation gets an isolated cooldown key and is never skipped by old token's cooldown.
        list_calls.clear()
        m._aurora_kanban.token = "tok-b"
        m._reconcile_local(owner, strict=False)
        assert list_calls == ["blocked", "triage"]

        # After cooldown expires (6s > 5s), non-strict poll runs _key() again.
        clock[0] += 6.0
        list_calls.clear()
        m._reconcile_local(owner, strict=False)
        assert list_calls == ["blocked", "triage"]
