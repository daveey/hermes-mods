"""A stamped triage ask in a shepherd chat remains the native request, not prose."""
import json
import sqlite3

import pytest
from test_card_asks import (CARD, OWNER, add_card, boards, plugin, live, turn,
                            ledger_card_asks)


def link(board, *, gateway='test-gateway', profile='default', released=0):
    with sqlite3.connect(board) as c:
        c.executescript('CREATE TABLE kanban_sync_state(gateway_id TEXT);'
                        "INSERT INTO kanban_sync_state VALUES ('test-gateway');"
                        'CREATE TABLE task_chat_links(task_id TEXT,chat_gateway TEXT,chat_profile TEXT,'
                        'chat_session TEXT,kind TEXT,released INTEGER);')
        c.execute('INSERT INTO task_chat_links VALUES (?,?,?,?,?,?)',
                  (CARD, gateway, profile, 'session-a', 'shepherd', released))


def test_triage_release_restatement_reuses_native_ask(plugin, monkeypatch, boards):
    action = "Release this stopped scope? Release = resume; Don't = keep stopped."
    add_card(boards['default'], status='triage', action=action, subscriber=None)
    link(boards['default'])
    with sqlite3.connect(boards['default']) as c:
        ask = dict(action=action, interaction='approval',
                   release_target=dict(task=CARD, episode='episode-1'),
                   choices=[dict(label='Release', value='release'), dict(label="Don't", value='dont')])
        c.execute('UPDATE tasks SET human_request=?', (json.dumps(ask),))
    span = f'Release card {CARD} or keep it stopped?'
    step = dict(text=span, kind='choose', verbatim_span=span, options=[])
    seen = []
    turn(plugin, monkeypatch, 'status?', span, [step], seen=seen)
    assert live(plugin) == []
    assert [(r['card'], r['verdict']) for r in ledger_card_asks(plugin)] == [(CARD, 'restates_card_ask')]
    assert f'kanban:default:{CARD}' in seen[0]


@pytest.mark.parametrize('invalid', ['foreign-gateway', 'foreign-profile', 'released'])
def test_unqualified_shepherd_does_not_suppress_new_ask(plugin, boards, invalid):
    add_card(boards['default'], status='triage', subscriber=None)
    link(boards['default'], gateway='elsewhere' if invalid == 'foreign-gateway' else 'test-gateway',
         profile='elsewhere' if invalid == 'foreign-profile' else 'default',
         released=int(invalid == 'released'))
    assert plugin.core.kanban_asks('session-a') == []
