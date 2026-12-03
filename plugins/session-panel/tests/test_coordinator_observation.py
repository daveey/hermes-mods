"""Shared coordinator fixture with current local board and typed session storage."""
import pytest

from test_core_readers import api, board, kanban_db, readers_for, seed_sessions
from test_source_coordinator_core import compose, drain
from test_feed import feedmod


@pytest.fixture
def observed(api, board, monkeypatch):
    path, conn = board
    monkeypatch.setenv('HERMES_GATEWAY_NAME', 'fixture')
    reader = readers_for(api, path, monkeypatch)
    seed_sessions(path.parent, {'S0': None, 'S1': 'S0'})
    card = kanban_db.create_task(conn, title='Shared local card', session_id='S0')
    now = [1800000000.]
    feed = feedmod.Feed(reader, emit=lambda _: None, clock=lambda: now[0])
    feed.watch(['S0', 'S1'])
    coordinator = compose(feed, reader)
    try:
        feed.changes(['S0', 'S1'])
        drain(coordinator)
        assert all(card in {row['id'] for row in feed.bundles[s]['bundle']['tasks']} for s in ('S0', 'S1'))
        yield reader, feed, coordinator, conn, card, now
    finally:
        feed.stopped.set()
        coordinator.close()
        reader.release()
