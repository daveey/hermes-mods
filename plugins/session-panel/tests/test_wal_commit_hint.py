"""A file hint is not a committed SQLite snapshot watermark."""
from test_core_readers import api, board, kanban_db, readers_for
from test_snapshot_acquisition import acquisition, acquire


def test_commit_visibility_invalidates_even_when_file_stat_is_unchanged(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    try:
        task = kanban_db.create_task(conn, title='Before commit', session_id='S')
        # A WAL frame write precedes its wal-index commit publication. Freeze
        # the file hint to model a consumer which already observed that write;
        # the real SQLite commit below must independently move the wake hint.
        stat = r._stat(path)
        monkeypatch.setattr(r, '_stat', lambda _: stat)
        before = r.board_stamps()
        changes, cursor = r.board_changes(None)
        assert changes.full
        conn.execute('BEGIN')
        conn.execute('UPDATE tasks SET title=? WHERE id=?', ('Committed change', task))
        assert r.board_stamps() == before, 'uncommitted work gained visibility'
        conn.commit()
        assert r._stat(path) == stat
        assert r.board_stamps() != before, 'committed visibility was lost behind a consumed file hint'
        changes, cursor = r.board_changes(cursor)
        assert changes.full
        assert not r.board_changes(cursor)[0].full, 'quiet reads renewed acquisition work'
        assert conn.execute('SELECT title FROM tasks WHERE id=?', (task,)).fetchone()[0] == 'Committed change'
    finally:
        r.release()
        conn.close()


def test_commit_visibility_invalidates_reused_detail_on_real_snapshot(acquisition, monkeypatch):
    r, cap, m, source, store, conn = acquisition
    task = kanban_db.create_task(conn, title='Old detail', session_id='S')
    stat = r._stat(source.canonical_path)
    monkeypatch.setattr(r, '_stat', lambda _: stat)
    store.register([m.Watch(m.ChatKey('fixture', 'default', 'S'), '', ('S',), 0)])
    first, _ = acquire(acquisition)
    conn.execute('UPDATE tasks SET title=? WHERE id=?', ('New detail', task))
    conn.commit()
    second, _ = acquire(acquisition, first)
    key = next(key for key in second.details if key.card_id == task)
    assert second.rows[key]['title'] == 'New detail'
    assert second.details[key]['task']['title'] == 'New detail'
    assert second.metrics['full'] is True
    assert first.details[key]['task']['title'] == 'Old detail'
