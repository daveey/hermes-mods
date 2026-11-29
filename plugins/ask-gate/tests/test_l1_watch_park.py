"""Passive watches remain named, never open work or pinned human asks.

Consumer SQL predicate/warm fallback tests are superseded: core collect owns
watch classification. Exercise its real board -> reducer -> persisted output.
"""
import json
import pytest
from test_g6_core_publication import publication


@pytest.mark.parametrize('carry_request', [False, True])
def test_real_watch_park_is_named_without_open_work_or_pin(publication, gate, monkeypatch, carry_request):
    home, kb, board, db, store = publication
    from hermes_cli import kanban_db_events as events
    # Use the actual persisted scheduled event shape consumed by core's watch predicate.
    tid = kb.create_task(board, title='Recheck release', assignee='worker', session_id='chat')
    board.execute("UPDATE tasks SET status='scheduled' WHERE id=?", (tid,))
    events.append_event(board, tid, 'scheduled', {'watch': True, 'wake_at': 9999999999})
    if carry_request:
        board.execute('UPDATE tasks SET human_request=? WHERE id=?', (json.dumps({
            'action': 'Old approval', 'why_human': 'approval', 'interaction': 'approval',
            'scope': 'deploy', 'evidence': 'old'}), tid))
    board.commit()
    from hermes_cli import kanban_session_activity as ksa
    ksa._reset_cache_for_tests()
    obj = store.recompute('chat')
    assert any(w['id'] == tid for w in obj['session']['watches'])
    monkeypatch.setattr(gate.core, 'home', lambda: home)
    cards, complete = gate.core.linked_state('chat')
    assert complete
    watch = next(c for c in cards if c['id'] == tid)
    assert watch['watch'] and not watch['pinned'] and not gate.core._is_open(watch)
    assert not gate.core.waiting_on_david(cards)
    out = gate.core.l1_block('chat', None)
    assert '(watch: a pending check' in out and 'do not say everything is finished' in out
    assert gate.core.card_status([tid]) == {}  # passive ids cannot become lifecycle authority


def test_plain_scheduled_publication_still_counts_as_open(gate, board, tmp_path):
    from persisted_fixture import publish_boards
    board('t_01a1d0a6b9097a68', 'scheduled', session='chat')
    publish_boards(gate, 'chat', [tmp_path / 'kanban.db'])
    cards, complete = gate.core.linked_state('chat')
    assert complete and len(cards) == 1
    assert not cards[0]['watch'] and gate.core._is_open(cards[0])
    assert '(watch:' not in gate.core.render_cards(cards)
