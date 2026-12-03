"""The watchdog uses current core's durable local session association."""
import pytest

from test_closeout import plugin


@pytest.fixture
def board(tmp_path, monkeypatch):
    kb = pytest.importorskip("hermes_cli.kanban_db")
    from hermes_cli.kanban_db_connect import connect_closing

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    return kb, connect_closing, tmp_path


def test_watchdog_card_and_worker_child_keep_owning_session(board):
    kb, connect, home = board
    from store_fixture import create_store

    sid = "20260101_010101_aabbcc"
    create_store(home, [sid])
    key = f"chat-closeout:no-closeout:{sid}:signature"
    with connect(board="default") as conn:
        tid = plugin.file_card("Original problem", "Observed state", key)
        assert plugin.file_card("Repeated problem", "Observed state", key) == tid
        assert kb.get_task(conn, tid).session_id == sid
        child = kb.create_task(conn, title="Child", creator_task_id=tid)
        assert kb.get_task(conn, child).session_id == sid


def test_existing_unlinked_watchdog_card_is_not_rehomed(board):
    kb, connect, _ = board
    with connect(board="default") as conn:
        key = "chat-closeout:no-closeout:another-chat:signature"
        tid = kb.create_task(conn, title="Old incident", created_by="chat-closeout", idempotency_key=key)
        assert plugin.file_card("Retry", "Observed state", key) == tid
        assert kb.get_task(conn, tid).session_id is None
