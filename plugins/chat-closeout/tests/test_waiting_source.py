"""Sidebar waiting source cost: one remote-inventory read per pass, one pass per concurrent burst of polls."""
import threading
import time

import pytest
from test_closeout import plugin, core


def test_local_boards_read_once_per_pass_with_the_same_answer(tmp_path, monkeypatch):
    """Five chats on one local board: one board open per pass (not one per chat), and each chat sees its own cards."""
    import sqlite3
    board = tmp_path / 'kanban.db'
    with sqlite3.connect(board) as db:
        db.execute('CREATE TABLE tasks (id TEXT, title TEXT, status TEXT)')
        db.executemany('INSERT INTO tasks VALUES (?,?,?)', [(f't_{n}', f'card {n}', 'done') for n in range(5)])
    led = core.Ledger(tmp_path / 'ledger.db')
    for n in range(5):
        led.write(f'chat{n}', batch=[f'default/t_{n}'], open=[])
    from reader_probe import trace_readers
    statements, opens = trace_readers(monkeypatch, core)
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(plugin, 'board_paths', lambda: [board])
    monkeypatch.setattr(plugin, 'remote_cards', lambda: [])
    monkeypatch.setattr(plugin, 'session_proof', lambda *a: False)
    monkeypatch.delenv('CHAT_CLOSEOUT_OFF', raising=False)
    monkeypatch.delitem(plugin._state, 'waiting_cache', raising=False)
    expected = {f'chat{n}': [f'default/t_{n}'] for n in range(5)}
    assert core.pending_closeouts(led, plugin.read_cards) == expected  # the per-row reader, for comparison
    assert len(opens) == 1  # all five queries share a retained observer
    assert sum(s.startswith('SELECT t.id') for s in statements) == 5
    opens.clear()
    statements.clear()
    assert plugin.waiting_source() == expected
    # The board is not opened again (its retained observer). The declared-inputs pass (WAITING-INPUTS.md) opens the
    # ledger's observer and each state.db for the lineage watermarks: never the board.
    assert [p for p in opens if p == board] == []
    assert sum(s.startswith('SELECT t.id') for s in statements) == 1  # union still read once per pass
    read = plugin._pass_reader()
    assert read(['default/t_3']) == plugin.read_cards(['default/t_3']) and read(['default/t_absent']) == {}
