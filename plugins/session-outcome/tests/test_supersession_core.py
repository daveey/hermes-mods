"""Real producer/store/status chain, including a later card-change refresh."""
import json
import os
import sys
import time
from pathlib import Path

import pytest
from test_real_core import real, _drain


@pytest.fixture
def live_db(real, tmp_path):
    # Keep the WAL generation pinned while controls-refresh callbacks are alive.
    from hermes_state import SessionDB
    db = SessionDB(db_path=tmp_path / 'state.db')
    yield db
    _drain(real[1])
    db.close()


@pytest.mark.parametrize('kind', ['wait', 'done'])
def test_real_declared_outcome_retires_chat_answer(real, live_db, tmp_path, monkeypatch, kind):
    db = live_db
    so, plugin = real
    plugin.PLUGINS = Path(__file__).resolve().parents[2]
    us = plugin._user_steps()
    monkeypatch.setattr(us, 'server_owner', lambda sid: dict(
        gatewayId='example-install', profile='default', storedSessionId=sid))
    plugin._llm = lambda *_: 'NO'
    db.append_message('chat', role='assistant', content='', tool_calls=[{'id':'decide-call','type':'function',
        'function':{'name':'session_outcome','arguments':'{"kind":"decide"}'}}])
    decide = json.loads(plugin.handle({'kind':'decide', 'items':[{'question':'Restart the gateway?',
                    'choices':[{'label':'Restart','value':'yes'},{'label':'Wait','value':'no'}]}]}, 'chat'))
    assert decide['ok'], decide
    before = so.refresh_outcome('chat', trigger='notice')
    assert 'human_ask' in before['status']['presentation']['reason_codes'], before
    db.append_message('chat', role='user', content='do it')
    db.append_message('chat', role='assistant', content='', tool_calls=[{'id':'later-call','type':'function',
        'function':{'name':'session_outcome','arguments':json.dumps({'kind':kind})}}])
    args = {'kind':'done','summary':'The requested investigation is complete.'}
    if kind == 'wait':
        monkeypatch.setenv('HERMES_KANBAN_HOME', os.environ['HERMES_HOME'])
        for key in ('HERMES_KANBAN_DB', 'HERMES_KANBAN_BOARD', 'HERMES_KANBAN_WORKSPACES_ROOT',
                    'HERMES_DELEGATED_CHILD_CONTEXT'):
            monkeypatch.delenv(key, raising=False)
        for name in [m for m in sys.modules if m.startswith('hermes_cli.kanban')]:
            monkeypatch.delitem(sys.modules, name, raising=False)
        from hermes_cli import kanban_db as kb
        from hermes_cli import kanban_db_connect as kbc
        kb.init_db()
        with kbc.connect_closing() as conn:
            card = kb.create_task(conn, title='Finish the verification', assignee='default')
        args = {'kind':'wait','on':[{'kind':'card','id':card}]}
    got = json.loads(plugin.handle(args, 'chat'))
    assert got['ok'], got
    assert len(got['superseded_decisions']) == 1, got
    db.append_message('chat', role='assistant', content='The requested change is complete; waiting on the next window.'
                      if kind == 'wait' else 'The requested investigation is complete.')
    stored = so.refresh_outcome('chat', trigger='card_change')
    assert stored['kind'] == ('waiting' if kind == 'wait' else 'done'), stored
    assert 'human_ask' not in stored['status']['presentation']['reason_codes']
    if kind == 'wait':
        assert stored['status']['presentation']['stripe'] == 'waiting', stored
        assert got['linked'] == [card]
    assert not us.Ledger().open_steps('chat')
    assert us.ActionStore().get(us.server_owner('chat'), decide['requests'][0]['requestId'])['state'] == 'withdrawn'
