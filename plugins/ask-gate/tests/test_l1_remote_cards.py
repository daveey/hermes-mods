"""Persisted remote-card contracts replace consumer projection/warm/TTL tests.

Core now owns the complete linked set: no consumer cap, recency window, thread,
replica fetch, or local-only fallback. Keep remote asks, equal-id owner separation,
source failure, stale evidence and no-silent-truncation coverage.
"""
import sqlite3
import pytest
from persisted_fixture import publish_boards

REMOTE = 't_01a1d4920ce3cbf4'
ASK = 'Reply A or B on this card: which host runs the repair.'


def row(tid=REMOTE, status='running', human=False, gateway='hub', stale=False):
    return {'id': tid, 'key': f'{gateway}/default/default/{tid}', 'board': 'default',
            'gateway': gateway, 'profile': 'default', 'title': 'remote card', 'status': status,
            'session_id': 'chat', 'via': 'origin', 'remote': True, 'stale': stale,
            'block_kind': 'needs_input' if human else None,
            'human_request': {'action': ASK, 'why_human': 'Only user knows',
                              'interaction': 'reply', 'scope': 'host', 'evidence': 'Host choice needed'} if human else None}


def test_remote_and_local_equal_ids_keep_both_owners(gate, board, tmp_path):
    board(REMOTE, 'running', session='chat')
    publish_boards(gate, 'chat', [tmp_path / 'kanban.db'], extra_rows=[row()])
    rows, complete = gate.core.linked_state('chat')
    assert complete and len(rows) == 2 and len({r['key'] for r in rows}) == 2
    assert gate.core.card_status([REMOTE]) == {}
    assert gate.core.card_status([row()['key']])[row()['key']]['remote']
    assert row()['key'] + ' [running]' in gate.core.l1_block('chat', None)


def test_remote_human_ask_survives_complete_large_publication(gate):
    inputs = [row(tid=f't_{i:016x}') for i in range(60)] + [row(status='blocked', human=True)]
    publish_boards(gate, 'chat', [], extra_rows=inputs)
    cards, complete = gate.core.linked_state('chat', limit=1)
    assert complete and len(cards) == 61 and cards.more_open == 0
    assert {c['key'] for c in cards} == {r['key'] for r in inputs}
    assert [c['key'] for c in gate.core.waiting_on_david(cards)] == [row()['key']]
    assert ASK in gate.core.l1_block('chat', None)


@pytest.mark.parametrize('failure', ['absent', 'corrupt', 'source'])
def test_unavailable_publication_never_falls_back_to_local_board(gate, board, tmp_path, monkeypatch, failure):
    board(REMOTE, 'blocked', session='chat')
    if failure == 'absent':
        (tmp_path / 'state.db').unlink()
    elif failure == 'corrupt':
        with sqlite3.connect(tmp_path / 'state.db') as conn:
            conn.execute("UPDATE session_state SET body='invalid'")
    else:
        publish_boards(gate, 'chat', [tmp_path / 'kanban.db'], errors={'requests:canonical': 'unavailable'})
    monkeypatch.setattr(gate.core, 'boards', lambda: pytest.fail('status board fallback'))
    assert gate.core.linked_state('chat') == ([], False)
    assert 'coverage unknown' in gate.core.l1_block('chat', None)


def test_stale_remote_has_no_human_authority(gate):
    publish_boards(gate, 'chat', [], extra_rows=[row(status='blocked', human=True, stale=True)])
    cards, complete = gate.core.linked_state('chat')
    assert not complete and not gate.core.waiting_on_david(cards)


def test_core_projection_is_never_invoked_even_when_broken(gate, monkeypatch):
    import sys
    import types
    mod = types.ModuleType('hermes_cli.kanban_session_activity')
    mod.session_tasks = lambda *a, **k: pytest.fail('consumer collector invoked')
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    publish_boards(gate, 'chat', [], extra_rows=[row()])
    assert gate.core.linked_state('chat')[1]
    gate._warm_projection(join=100)
    assert gate.core.linked_state('chat')[1]


def test_newer_incomplete_publication_does_not_revive_old_status(gate):
    remote = row(status='blocked', human=True)
    publish_boards(gate, 'chat', [], extra_rows=[remote])
    assert remote['key'] in gate.core.card_status([remote['key']])
    publish_boards(gate, 'other-chat', [], extra_rows=[remote], errors={'requests:canonical': 'offline'})
    assert gate.core.card_status([remote['key']]) == {}
