"""Real producer/store/status chain, including a later card-change refresh."""
import json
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
    args = {'kind':'wait','on':[{'kind':'time','id':'next-window','eta':time.time()+3600}]} if kind == 'wait' else {
        'kind':'done','summary':'The requested investigation is complete.'}
    got = json.loads(plugin.handle(args, 'chat'))
    assert got['ok'], got
    assert len(got['superseded_decisions']) == 1, got
    db.append_message('chat', role='assistant', content='The requested change is complete; waiting on the next window.'
                      if kind == 'wait' else 'The requested investigation is complete.')
    stored = so.refresh_outcome('chat', trigger='card_change')
    assert stored['kind'] == ('waiting' if kind == 'wait' else 'done'), stored
    assert 'human_ask' not in stored['status']['presentation']['reason_codes']
    assert not us.Ledger().open_steps('chat')
    assert us.ActionStore().get(us.server_owner('chat'), decide['requests'][0]['requestId'])['state'] == 'withdrawn'
