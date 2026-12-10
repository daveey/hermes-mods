"""Retired automatic subscription must not weaken worker-to-human refusal.

Current core's add_notify_sub overwrites supplied reasons and has no atomic
preserve-existing verb. Refusal is read-only; completion delivery belongs to
existing canonical subscriptions, not a second plugin-owned authority.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sm_sub_plugin", _ROOT / "__init__.py")
sm = importlib.util.module_from_spec(_spec)
sys.modules["sm_sub_plugin"] = sm
_spec.loader.exec_module(sm)  # type: ignore[union-attr]
rf = sm.rf

REMOTE = "@session:default@macbook/20261023_204125_cb2658"
LOCAL = "@session:default/20261027_133954_1b6eae"


@pytest.fixture(autouse=True)
def isolated_board(monkeypatch):
    # TMPDIR may live under the worker's fenced ~/.hermes root. A test board
    # directly under the user home stays outside that root, including in CI.
    # Keep the descendant fence intact; a DB env pin is itself fenced, so use
    # the isolated Kanban home instead. TemporaryDirectory cleans up on failure.
    with TemporaryDirectory(prefix="session-mentions-test-", dir=Path.home()) as directory:
        board_home = Path(directory)
        monkeypatch.setenv("HERMES_HOME", str(board_home))
        monkeypatch.setattr(rf, "_hermes_home", lambda: board_home)
        import sqlite3
        with sqlite3.connect(board_home / "state.db") as conn:
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT)")
            conn.executemany("INSERT INTO sessions VALUES (?, 'desktop')", [("20261027_133954_1b6eae",), ("abc123",)])
        monkeypatch.setenv("HERMES_KANBAN_HOME", str(board_home))
        monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
        monkeypatch.setenv("HERMES_KANBAN_BOARD", "default")
        monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
        yield board_home


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(rf, "_this_gateway", lambda: "hub")
    monkeypatch.setattr(rf, "session_source", lambda _t: "desktop")
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_worker")


@pytest.mark.parametrize("target", [REMOTE, LOCAL, "@session:default@hub/abc123"])
def test_retired_auto_subscription_keeps_worker_refusal(worker, target):
    for _ in range(2):
        err = rf.worker_send_refusal(target)
        assert err and "cannot send into a human chat" in err
        assert "subscribed" not in err
        assert "do not message the chat" in err


@pytest.mark.parametrize("first", ["origin", "shepherd", None])
def test_retired_auto_subscription_never_changes_existing_rows(worker, isolated_board, first, monkeypatch):
    # This conservation control deliberately owns a disposable SQLite board.
    # A host's aurora-cp.env must not select remote authority for its setup.
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    kb = pytest.importorskip("hermes_cli.kanban_db")
    kbc = pytest.importorskip("hermes_cli.kanban_db_connect")
    kbn = pytest.importorskip("hermes_cli.kanban_db_notify")
    # Retired production doors must refuse. Conservation tests own an explicit
    # historical oracle; never reinstall it into production module bindings.
    if (Path(kb.__file__).parent.parent / 'tests/_fixtures/kanban_sqlite').is_dir():
        import importlib
        kb, kbc, kbn = (importlib.import_module('tests._fixtures.kanban_sqlite.' + name)
                        for name in ('kanban_db', 'kanban_db_connect', 'kanban_db_notify'))
    with kbc.connect_closing() as conn:
        tid = kb.create_task(conn, title="Already watched", assignee="default")
        kbn.add_notify_sub(conn, task_id=tid, platform="hub", notifier_profile="default",
                           chat_id="macbook/default/20261023_204125_cb2658",
                           delivery_metadata={"reason": first} if first else None)
        before = tuple(conn.iterdump())
        revision = conn.execute("PRAGMA data_version").fetchone()[0]
        for target in (REMOTE, LOCAL):
            err = rf.worker_send_refusal(target, kanban_task=tid)
            assert err and "subscribed" not in err
        assert tuple(conn.iterdump()) == before
        assert conn.execute("PRAGMA data_version").fetchone()[0] == revision


@pytest.mark.parametrize("aurora_primary", ["0", "1"])
def test_retired_auto_subscription_never_opens_board(worker, monkeypatch, aurora_primary):
    import builtins
    import sqlite3
    monkeypatch.setenv("HERMES_AURORA_KANBAN", aurora_primary)
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", aurora_primary)
    def forbidden(*a, **kw):
        pytest.fail("refused send opened subscription storage")
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(builtins, "open", forbidden)
    assert rf.worker_send_refusal(REMOTE)


def test_unconfirmed_source_is_still_refused(worker, monkeypatch):
    monkeypatch.setattr(rf, "session_source", lambda _t: None)
    err = rf.worker_send_refusal(REMOTE)
    assert err and "could not be confirmed" in err and "subscribed" not in err


def test_worker_to_worker_session_is_unchanged(worker, monkeypatch):
    monkeypatch.setattr(rf, "session_source", lambda _t: "kanban")
    assert rf.worker_send_refusal(REMOTE) is None


def test_interactive_sender_is_unchanged(worker, monkeypatch, tmp_path):
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    assert rf.worker_send_refusal(REMOTE) is None
    sent = []
    monkeypatch.setattr(rf, "root", lambda: tmp_path)
    for sub in ("outbox", "claimed", "results"):
        (tmp_path / sub).mkdir()
    real = rf.atomic_write

    def write(path, data):
        real(path, data)
        if Path(path).parent.name == "outbox":
            sent.append(data)
            real(tmp_path / "results" / f"{data['id']}.json", {"ok": True})

    monkeypatch.setattr(rf, "atomic_write", write)
    monkeypatch.setattr(sm, "_sender_info", lambda sid: {"session_id": sid or ""})
    out = json.loads(sm.handle({"action": "send", "target": REMOTE, "message": "hi"}))
    assert out["ok"] is True and sent


def test_tool_refusal_end_to_end(worker):
    out = json.loads(sm.handle({"action": "send", "target": REMOTE, "message": "result"}))
    assert out["ok"] is False and "cannot send into a human chat" in out["error"]
    assert "subscribed" not in out["error"]


def test_enqueue_refusal_does_not_publish_or_subscribe(worker, tmp_path):
    assert rf.enqueue({"id": "req-refused", "action": "send",
        "sender": {"kanban_task": "t_worker"},
        "args": {"target": REMOTE, "message": "not sent"}}, base=tmp_path) is False
    assert list(tmp_path.iterdir()) == []
