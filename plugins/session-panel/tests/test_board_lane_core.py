"""The retired local remote-parent ledger is not an alternative CP authority."""
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from test_core_readers import api, board, readers_for, kanban_db


def test_primary_remote_refusal_never_reads_native_board(api, board, monkeypatch):
    from hermes_cli import aurora_kanban
    path, conn = board
    cid = kanban_db.create_task(conn, title='Same ID is not alternate authority', session_id='chat')
    reader = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(aurora_kanban, 'is_primary', lambda: True)
    def refused(*args, **kwargs):
        raise RuntimeError('primary capture refused')
    monkeypatch.setattr(aurora_kanban, 'session_card_detail_for_panel', refused)
    monkeypatch.setattr(reader, 'conn', lambda *a: pytest.fail('SQLite fallback after primary refusal'))
    with pytest.raises(RuntimeError, match='primary capture refused'):
        reader.card(cid, 'default')
    assert kanban_db.get_task(conn, cid).title == 'Same ID is not alternate authority'
    reader.release()
