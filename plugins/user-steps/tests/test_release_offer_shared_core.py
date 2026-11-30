"""A second linked shepherd chat's ``kanban_offer_release`` shares the one canonical user-steps request.

Real core (isolated home, core's tests conftest), real ``kanban_release_offer.offer_release``, real mirror.
"""

import sqlite3

import pytest
from core_runtime import require_isolated_core
from test_withdrawal import ROOT, OWNER, core, load_module

require_isolated_core()
from test_kanban_mirror_release_core import real, no_instant_review, stopped, status, mandates  # noqa: E402,F401

OWN = "own-gw"
CHAT_A = "20261128_040840_673ada"
CHAT_B = "20261128_050901_b2c4de"


def _mirror(mod, store, path):
    return mod.Mirror(core, store, boards=[("default", path)],
                      session_exists=lambda sid: sid in ("session-a", CHAT_A, CHAT_B), tip=lambda sid: sid)


def _own_gateway(kb, connect, path, monkeypatch):
    from hermes_cli import kanban_origin
    monkeypatch.setattr(kanban_origin, "gateway_names", lambda: (OWN, {OWN, "remote"}))
    c = connect(path)
    with kb.write_txn(c):
        c.execute("CREATE TABLE IF NOT EXISTS task_chat_links (id INTEGER PRIMARY KEY, uid TEXT, "
                  "task_id TEXT NOT NULL, chat_gateway TEXT NOT NULL, chat_profile TEXT, chat_session TEXT NOT NULL, "
                  "kind TEXT NOT NULL, released INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)")
    return c


def test_release_offer_shared_second_chat_reuses_canonical_request(real, monkeypatch):
    kb, connect, path, store, mod = real
    from hermes_cli import kanban_release_offer as offers
    c = _own_gateway(kb, connect, path, monkeypatch)
    try:
        task = stopped(kb, c, ask=None)

        first = offers.offer_release(c, task, for_chat=f"{OWN}/default/{CHAT_A}")
        assert first["outcome"] == "offered" and first["task"] == task
        mirror = _mirror(mod, store, path)
        mirror.reconcile(OWNER)
        (original,) = store.requests(OWNER)
        assert [ch["label"] for ch in original["choices"]][:1] == ["Release"]

        second = offers.offer_release(c, task, for_chat=f"{OWN}/default/{CHAT_B}")
        assert second["outcome"] == "already_offered"
        assert second["episode"] == first["episode"] and second["target"] == first["target"]
        # Core bound the second chat to the same card without filing a second ask.
        linked = {r[0] for r in c.execute(
            "SELECT chat_session FROM task_chat_links WHERE task_id=? AND released=0", (task,))}
        assert {CHAT_A, CHAT_B} <= linked
        subs = {r[0] for r in c.execute("SELECT chat_id FROM kanban_notify_subs WHERE task_id=?", (task,))}
        assert {CHAT_A, CHAT_B} <= subs
        filings = c.execute("SELECT COUNT(*) FROM task_events WHERE task_id=? AND kind='stranded_park_escalated' "
                            "AND json_extract(payload,'$.request') = 1", (task,)).fetchone()[0]
        assert filings == 1

        mirror.reconcile(OWNER)
        _mirror(mod, store, path).reconcile(OWNER)  # a fresh mirror over the same store agrees
        (again,) = store.requests(OWNER)  # no duplicate minted
        for key in ("requestId", "owner", "revision"):
            if key in original:
                assert again[key] == original[key], key
        assert again["requestId"] == original["requestId"]
        assert again.get("revision") == original.get("revision")
        # Compose the actual offer's second-chat link with the read-only shared
        # reader, not just the original creator's mirror/store view.
        with kb.write_txn(c):
            c.execute('CREATE TABLE IF NOT EXISTS kanban_sync_state '
                      '(board_id TEXT PRIMARY KEY,cursor INTEGER NOT NULL DEFAULT 0,gateway_id TEXT NOT NULL,'
                      'hlc_last TEXT NOT NULL,mode TEXT NOT NULL,applying INTEGER NOT NULL DEFAULT 0,pending_run_uid TEXT)')
            c.execute("INSERT OR REPLACE INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) VALUES ('default',?,'0','primary')", (OWN,))
        with sqlite3.connect(path.parent / 'state.db') as state:
            state.execute('CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY)')
            state.executemany('INSERT OR IGNORE INTO sessions(id) VALUES (?)', [('session-a',), (CHAT_A,), (CHAT_B,)])
        monkeypatch.setattr(core, 'kanban_boards', lambda home: [('default', path)])
        linked_reader = load_module('real_offer_linked_reader', ROOT / 'linked_release.py')
        shepherd = dict(OWNER, storedSessionId=CHAT_B)
        shared = linked_reader.requests(core, store, path.parent, [shepherd], presenter=mirror)
        (visible,) = shared[CHAT_B]
        assert visible['release_binding_current'] is True
        assert (visible['requestId'], visible['owner'], visible['revision']) == (
            original['requestId'], original['owner'], original['revision'])
        assert store.requests(shepherd) == []
        assert status(c, task) == "triage" and not mandates(c, task)  # offering releases nothing
    finally:
        c.close()
