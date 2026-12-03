"""Real ledger and ActionStore: a declaration suppresses asks, never records consent."""
import json
import sqlite3
import time

import pytest
import test_session_outcome as helpers

home, fake, plugin = helpers.home, helpers.fake, helpers.plugin


@pytest.fixture
def env(plugin, home, monkeypatch):
    us = plugin._user_steps()
    monkeypatch.setattr(us, 'server_owner', lambda sid: dict(
        gatewayId='example-install', profile='default', storedSessionId=sid))
    with sqlite3.connect(home / 'state.db') as conn:
        conn.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, '
                     'timestamp REAL, active INTEGER DEFAULT 1, display_kind TEXT, tool_calls TEXT)')
        conn.execute("INSERT INTO messages VALUES (1,'S1','user','Please investigate',?,1,NULL,NULL)", (time.time()-10,))
    result = json.loads(plugin.handle({'kind':'decide', 'items':[{
        'question':'Restart this gateway?', 'choices':[{'label':'Restart','value':'yes'}, {'label':'Wait','value':'no'}]}]}, 'S1'))
    assert result['ok'], result
    store = us.ActionStore()
    owner = us.server_owner('S1')
    req = store.get(owner, result['requests'][0]['requestId'])
    step = us.Ledger().open_steps('S1')[0]
    return plugin, us, store, owner, req, step, home


def reply(env, text='do it', session='S1', display=None):
    with sqlite3.connect(env[-1] / 'state.db') as conn:
        conn.execute('INSERT INTO messages (session_id,role,content,timestamp,display_kind) VALUES (?,?,?,?,?)',
                     (session,'user',text,time.time()+1,display))


def outcome(env, kind='wait'):
    args = {'kind':'wait','on':[{'kind':'time','id':'later','eta':time.time()+60}]} if kind == 'wait' else {
        'kind':'done','summary':'Investigation complete; nothing remains.'}
    return json.loads(env[0].handle(args, 'S1'))


@pytest.mark.parametrize('kind', ['wait', 'done'])
def test_reply_then_outcome_withdraws_durably(env, kind):
    plugin, us, store, owner, req, step, _ = env
    reply(env)
    got = outcome(env, kind)
    assert got['ok'], got
    assert got['superseded_decisions'] == [{'stepId':step['id'],'requestId':req['requestId'],'messageIds':[2]}]
    assert store.get(owner, req['requestId'])['state'] == 'withdrawn'
    view = store.views(owner, include_withdrawn=True)[0]
    assert view['withdrawal']['by'] == 'agent'
    assert view['withdrawal']['reason'] == f'superseded by later {kind} outcome'
    assert '2' in view['withdrawal']['evidence']
    assert not us.Ledger().open_steps('S1')
    assert us.ActionStore().migrate_step(owner, step)['state'] == 'withdrawn'
    with store._read() as conn:
        assert conn.execute('SELECT count(*) FROM operations').fetchone()[0] == 0


@pytest.mark.parametrize('case', ['no_reply','notice','kanban','foreign','inactive','pending','recorded','alias','redeclare','cited'])
def test_ineligible_asks_stay_open(env, case):
    plugin, us, store, owner, req, step, home = env
    if case != 'no_reply':
        reply(env, text='[default] @default Kanban t_abc: running' if case == 'kanban' else 'do it',
              session='T1' if case == 'foreign' else 'S1', display='notice' if case == 'notice' else None)
    if case == 'inactive':
        with sqlite3.connect(home / 'state.db') as conn:
            conn.execute('UPDATE messages SET active=0 WHERE id=2')
    if case in ('pending','recorded'):
        op = store.decide(owner, dict(requestId=req['requestId'], expectedRevision=1,
             choiceId=req['choices'][0]['id'], revisionText='Restart', idempotencyKey='test'))['operation']
        if case == 'recorded':
            with store._tx() as conn:
                conn.execute("UPDATE requests SET state='resolved' WHERE id=?", (req['requestId'],))
    if case == 'alias':
        changed = dict(req, aliases=req['aliases'] + [dict(gatewayId=owner['gatewayId'], profile='default',
                                                        type='kanban', board='default', id='t_example')])
        store.revise(owner, req['requestId'], 1, changed)
    if case == 'redeclare':
        got = json.loads(plugin.handle({'kind':'decide','items':[{'question':step['text'],
                                                'choices':step['choices']}]}, 'S1'))
        assert got['steps'] == [step['id']]
    if case == 'cited':
        with sqlite3.connect(home / 'state.db') as conn:
            conn.execute("INSERT INTO messages (session_id,role,content,timestamp) VALUES ('S1','assistant',?,?)",
                         ('Citing ' + step['id'],time.time()+2))
    before = store.get(owner, req['requestId'])
    got = outcome(env)
    assert got['ok'], got
    assert got['superseded_decisions'] == []
    assert store.get(owner, req['requestId']) == before
    assert us.Ledger()._read_strict(us.Ledger().root('S1'))['steps'][0]['status'] == 'open'


def test_other_session_step_is_untouched(env):
    plugin, us, store, owner, req, step, home = env
    other = us.add_step('T1', 'Another question?', ['One','Two'])
    reply(env)
    outcome(env)
    assert us.Ledger().open_steps('T1')[0]['id'] == other['id']


def test_decide_after_decide_does_not_retire(env):
    plugin, us, store, owner, req, step, home = env
    reply(env)
    got = json.loads(plugin.handle({'kind':'decide','items':[{'question':'A different question?',
                                        'choices':[{'label':'One','value':'1'},{'label':'Two','value':'2'}]}]}, 'S1'))
    assert got['ok']
    assert store.get(owner, req['requestId'])['state'] == 'open'
    assert len(us.Ledger().open_steps('S1')) == 2


def test_multiple_eligible_steps_and_nonproducer_ask(env):
    plugin, us, store, owner, req, step, home = env
    second = us.add_step('S1', 'Select another setting?', ['One','Two'])
    unrelated = us.add_step('S1', 'A nonproducer question?', ['One','Two'])
    lg = us.Ledger()
    with lg.edit(lg.root('S1')) as data:
        next(s for s in data['steps'] if s['id'] == unrelated['id'])['source'] = 'extractor'
    reply(env)
    got = outcome(env)
    assert {s['stepId'] for s in got['superseded_decisions']} == {step['id'], second['id']}
    assert [s['id'] for s in lg.open_steps('S1')] == [unrelated['id']]


def test_click_racing_with_withdrawal_wins(env, monkeypatch):
    plugin, us, store, owner, req, step, home = env
    reply(env)
    original = us.ActionStore.withdraw
    def race(self, own, rid, **kwargs):
        store.decide(owner, dict(requestId=rid, expectedRevision=1,
            choiceId=req['choices'][0]['id'], revisionText='Restart', idempotencyKey='race'))
        return original(self, own, rid, **kwargs)
    monkeypatch.setattr(us.ActionStore, 'withdraw', race)
    assert outcome(env)['superseded_decisions'] == []
    assert store.get(owner, req['requestId'])['state'] == 'open'


def test_unavailable_transcript_retains_ask(env):
    plugin, us, store, owner, req, step, home = env
    reply(env)
    with sqlite3.connect(home / 'state.db') as conn:
        conn.execute('DROP TABLE messages')
    got = outcome(env)
    assert got['superseded_decisions'] == []
    assert got['supersession_warning']
    assert store.get(owner, req['requestId'])['state'] == 'open'


def test_disabled_user_steps_in_config_skips_ledger_and_preserves_row_source(plugin, home):
    (home / 'config.yaml').write_text('plugins:\n  enabled:\n    - session-outcome\n  disabled:\n    - user-steps\n')
    with sqlite3.connect(home / 'state.db') as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, source TEXT)')
        conn.execute("INSERT OR REPLACE INTO sessions (id, source) VALUES ('S-local', 'local')")
    assert plugin._user_steps() is None
    assert plugin._row_source('S-local') == 'local'
    got = json.loads(plugin.handle({
        'kind': 'decide',
        'items': [{'question': 'Keep proof?', 'choices': [{'label': 'A', 'value': 'a'}, {'label': 'B', 'value': 'b'}]}],
    }, 'S-local'))
    assert got['ok'] is True
    assert 'user-steps is not installed' in got.get('note', '')
    assert not (home / 'user-steps').exists()
    assert plugin.provider('S-local') is None


def test_aurora_messages_used_for_supersession_when_pg_bridge_configured(env, monkeypatch):
    plugin, us, store, owner, req, step, home = env
    with sqlite3.connect(home / 'state.db') as conn:
        conn.execute('DROP TABLE messages')
    sup = plugin._load_sibling('session_outcome_supersession', 'session-outcome/supersession.py')
    aurora_rows = [
        {'id': 1, 'role': 'user', 'content': 'Please investigate', 'timestamp': step['created'] - 5,
         'display_kind': None, 'tool_calls': None},
        {'id': 2, 'role': 'user', 'content': '1.b', 'timestamp': step['created'] + 5,
         'display_kind': None, 'tool_calls': None},
    ]
    fake_chat = type('FakeChat', (), {
        '_pg_bridge': type('FakeBridge', (), {'aurora_user_steps_config': staticmethod(lambda _p: ('http://cp', 'tok'))}),
        '_load_aurora_messages': staticmethod(lambda url, tok, sid: aurora_rows if sid == 'S1' else None),
    })
    monkeypatch.setattr(sup, '_chat_mod', lambda: fake_chat)
    got = outcome(env, 'done')
    assert got['ok'], got
    assert got['superseded_decisions'] == [{'stepId': step['id'], 'requestId': req['requestId'], 'messageIds': [2]}]
    assert store.get(owner, req['requestId'])['state'] == 'withdrawn'
