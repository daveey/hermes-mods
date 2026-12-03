import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = load('clarification_core', ROOT / 'core.py')
chat = load('clarification_chat', ROOT / 'chat.py')
OWNER = {'gatewayId': 'test', 'profile': 'default', 'storedSessionId': 'session'}
QUESTION = 'Do you mean open a pull request implementing these strategy changes, or something else?'


@pytest.fixture
def env(tmp_path):
    st = core.ActionStore(tmp_path / 'actions.sqlite3')
    step = dict(id='us_test', text=QUESTION, paragraph=QUESTION, kind='choose',
                session='session', options=['open a pull request', 'something else', 'invented permission'])
    r = st.migrate_step(OWNER, step)
    db = tmp_path / 'state.db'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT,active INTEGER,display_kind TEXT,tool_calls TEXT)')
        c.executemany('INSERT INTO messages VALUES (?,?,?,?,1,NULL,NULL)', [
            (1, 'session', 'assistant', core.directive(['us_test'], 'session', QUESTION)),
            (2, 'session', 'user', 'make the changes you want'),
            (3, 'session', 'assistant', 'Updated PLAN.md, GROWTH.md and OUTCOMES.md locally. This directory is not a git repository; no pull request was created.')])
    return st, r, db


def judged(system, user):
    return json.dumps({'outcome': 'superseded', 'quote': json.loads(user)['answer']})


def test_literal_options_and_non_authorizing_answer(env):
    st, r, _ = env
    assert r['state'] == 'open' and r['scope']['complete']
    # desktop-1321064734: the question's real alternative is the button; 'something else' is the free-text answer
    pr = 'Open a pull request implementing these strategy changes'
    assert [c['label'] for c in r['choices']] == [pr, 'Answer in your own words']
    d = dict(requestId=r['requestId'], expectedRevision=1, choiceId='answer-0',
             revisionText=pr, idempotencyKey='test')
    op = st.decide(OWNER, d)['operation']
    assert op['intent']['executionAuthorized'] is False
    assert op['intent']['permissionGrants'] == []


def test_transcript_redirect_supersedes_without_button_approval(env):
    st, r, db = env
    result = chat.reconcile(core, st, OWNER, judged, db)
    assert result[0]['request']['state'] == 'superseded'
    assert 'resolution' not in result[0]['request']
    assert result[0]['chatEvidence']['messageIds'] == [1, 2, 3]
    assert result[0]['chatEvidence']['executionAuthorized'] is False
    with st._connect() as c:
        assert c.execute('SELECT count(*) FROM operations').fetchone()[0] == 0
    assert chat.reconcile(core, st, OWNER, judged, db) == []


@pytest.mark.parametrize('mutation', [
    "UPDATE messages SET session_id='other' WHERE id=2",
    "UPDATE messages SET active=0 WHERE id=2",
    "UPDATE messages SET display_kind='notice' WHERE id=2",
    "UPDATE messages SET content='yes' WHERE id=2",
    "UPDATE messages SET content='do it' WHERE id=2",
    "DELETE FROM messages WHERE id=3",
    "UPDATE messages SET content='unbound question' WHERE id=1",
])
def test_bad_evidence_cannot_retire(env, mutation):
    st, r, db = env
    with sqlite3.connect(db) as c:
        c.execute(mutation)
    assert chat.reconcile(core, st, OWNER, judged, db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


def test_unmatched_reply_remains_open(env):
    st, r, db = env
    assert chat.reconcile(core, st, OWNER, lambda *_: '{"outcome":"unmatched"}', db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


def test_stale_counts_flag_answered_but_open_until_retired(env):
    """Detection (desktop-1321064734): a request still up after the user answered in chat is counted."""
    st, r, db = env
    ap = st.migrate_step(OWNER, dict(id='us_ap', text='Approve the deploy', paragraph='Want me to deploy?',
                                     kind='approve', session='session', options=[]))
    assert ap['state'] == 'needs_context'
    got = chat.stale_counts(core, st, db)
    assert got['answeredOpen'] == 1 and got['answeredOpenIds'] == [r['requestId']]
    assert got['planPending'] == 1
    chat.reconcile(core, st, OWNER, judged, db)
    assert chat.stale_counts(core, st, db)['answeredOpen'] == 0


@pytest.mark.parametrize('prefix', ['⏸ ', '⚠️ ', '— ', 'ℹ ', ''])
def test_kanban_notice_is_not_a_user_answer(env, prefix):
    st, r, db = env
    notice = prefix + '[default] @default Kanban t_test: Parent t_parent is held in triage.'
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (notice,))
    before = st.get(OWNER, r['requestId'])
    assert chat.evidence(core, r, db, st) is None
    assert chat.stale_counts(core, st, db)['answeredOpenIds'] == []
    assert chat.answered_open(core, st, db) == []
    def never_judge(*_):
        pytest.fail('system notices must not reach the judge')
    assert chat.reconcile(core, st, OWNER, never_judge, db) == []
    assert st.get(OWNER, r['requestId']) == before
    with st._connect() as c:
        assert c.execute('SELECT count(*) FROM operations').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM chat_retirements').fetchone()[0] == 0


@pytest.mark.parametrize('answer', [
    '⏸ make the changes you want',
    'ℹ make the changes you want',
    '— make the changes you want',
    'Please implement the changes; ⏸ [default] @default Kanban t_test is just a notice.',
])
def test_notice_filter_preserves_genuine_user_answers(env, answer):
    st, r, db = env
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (answer,))
    assert chat.evidence(core, r, db, st)['answer'] == answer
    assert chat.stale_counts(core, st, db)['answeredOpenIds'] == [r['requestId']]
    assert chat.reconcile(core, st, OWNER, judged, db)[0]['request']['state'] == 'superseded'


def test_revision_and_owner_safety(env):
    st, r, db = env
    with pytest.raises(core.ActionError):
        chat.reconcile(core, st, dict(OWNER, storedSessionId='other'), judged, db,
                       request_id=r['requestId'], expected_revision=1)
    st.revise(OWNER, r['requestId'], 1, r)
    with pytest.raises(core.ActionError):
        chat.reconcile(core, st, OWNER, judged, db, request_id=r['requestId'], expected_revision=1)
    assert chat.reconcile(core, st, OWNER, judged, db) == []


def test_changed_evidence_during_judgment_rejected(env):
    st, r, db = env
    def race(system, user):
        with sqlite3.connect(db) as c:
            c.execute('UPDATE messages SET active=0 WHERE id=2')
        return judged(system, user)
    assert chat.reconcile(core, st, OWNER, race, db) == []


def test_approval_never_reconciled(env):
    st, r, db = env
    other = dict(id='us_approval', text=QUESTION, paragraph=QUESTION, kind='approve', session='session')
    approval = st.migrate_step(OWNER, other)
    chat.reconcile(core, st, OWNER, judged, db)
    assert st.get(OWNER, approval['requestId'])['state'] == 'needs_context'


def test_missing_plan_returns_agent_work(monkeypatch, env):
    plugin = load('clarification_plugin', ROOT / '__init__.py')
    st, r, _ = env
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.delenv('HERMES_USER_STEPS_OFF', raising=False)
    monkeypatch.setattr(plugin.core, 'server_owner', lambda _: OWNER)
    monkeypatch.setattr(plugin.core, 'ActionStore', lambda **kw: st)
    monkeypatch.setattr(plugin.core, '_worth_asking', lambda _: True)
    monkeypatch.setattr(plugin.core, 'extract', lambda *_, **__: {'steps': [{'kind': 'approve', 'text': 'Approve the changes?'}]})
    assert plugin.publication_buffer(session_id='session', final_response='Approve?')['hold']
    nudged = [{'role': 'user', 'content': plugin.PUBLISH_NUDGE, '_pre_final_gate_synthetic': True}] * 2
    assert 'replace' in plugin.publication_buffer(session_id='session', final_response='Approve?', attempt=2,
                                                  turn_messages=nudged)
    result = json.loads(plugin.publish_action_request({'request': {'kind': 'approval', 'scope': {'complete': False}}}, 'session'))
    assert result['status'] == 422 and 'agent work' in result['error']
    broken = dict(schemaVersion=2, owner=OWNER, requestId='00000000-0000-0000-0000-000000000099',
        revision=1, kind='approval', title='Approve the changes?',
        scope={'complete': True, 'markdown': 'Exact plan.', 'sourceRefs': []},
        limits=[], exclusions=[], outcomes={'revise':'Revise the plan'},
        choices=[{'id':'revise','label':'Revise','effect':'revise'}], aliases=[], state='open')
    st.create(OWNER, broken)
    assert plugin.publication_buffer(session_id='session', final_response='Approve?')['hold']
    complete = dict(broken, outcomes={'approve':'Apply exactly this plan','revise':'Change plan','decline':'Do nothing'},
        choices=[{'id':e, 'label':e, 'effect':e} for e in ('approve','revise','decline')])
    st.revise(OWNER, broken['requestId'], 1, complete)
    # A ready approval with the same title, but not published by this turn: an equal title is not provenance.
    assert plugin.publication_buffer(session_id='session', final_response='Approve?')['hold']
    # The producer tool publishes (revises) it in this turn: the reply relays its own request.
    body = {k: v for k, v in complete.items() if k not in ('owner', 'requestId', 'revision')}
    out = json.loads(plugin.publish_action_request({'request': body, 'requestId': broken['requestId'],
                                                    'expectedRevision': 2}, 'session'))
    assert out['request']['revision'] == 3, out
    assert plugin.publication_buffer(session_id='session', final_response='Approve?') is None
    monkeypatch.setattr(plugin.core, 'extract', lambda *_, **__: {'steps': [{'kind': 'choose', 'text': QUESTION}]})
    assert plugin.publication_buffer(session_id='session', final_response=QUESTION) is None


def test_existing_legacy_question_upgraded_and_chat_still_retires(env):
    st, r, db = env
    old = dict(r, requestId='00000000-0000-0000-0000-000000000001', state='needs_context')
    old['scope'] = dict(r['scope'], complete=False)
    old['aliases'] = [dict(r['aliases'][0], id='us_old')]
    old['scope']['sourceRefs'] = old['aliases']
    old['choices'] = [{'id': 'request-context', 'label': 'Request complete action', 'effect': 'revise'}]
    st.create(OWNER, old)
    upgraded = st.migrate_step(OWNER, dict(id='us_old', text=QUESTION, paragraph=QUESTION,
        kind='choose', session='session', options=['something else']))
    assert upgraded['revision'] == 2 and upgraded['state'] == 'open'
    # desktop-1321064734: the real alternative, not a lone 'something else' button
    assert upgraded['choices'][0]['label'] == 'Open a pull request implementing these strategy changes'
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=1', (core.directive(['us_old'], 'session', QUESTION),))
    out = chat.reconcile(core, st, OWNER, judged, db, request_id=upgraded['requestId'], expected_revision=2)
    assert out[0]['request']['state'] == 'superseded'


def test_clarification_answer_outcome_contract(env):
    _, r, _ = env
    r['outcomes'] = {'answer': 'Send only this answer; no permission granted.'}
    assert core.validate_action(r)['outcomes'] == r['outcomes']


def test_explicit_producer_question_not_duplicated(env, tmp_path):
    # The producer published this question in this very turn (server-recorded turn_requests): the reply that
    # relays it is not a second ask.
    st, r, db = env
    r.update(requestId='00000000-0000-0000-0000-000000000088', aliases=[])
    st.create(OWNER, r)
    ledger = core.Ledger(tmp_path / 'ledger', db)
    out = core.process_reply(QUESTION, 'session', ledger=ledger, action_store=st, action_owner=OWNER,
        llm=lambda *_: json.dumps({'steps':[{'text':QUESTION, 'kind':'choose',
            'options':['open a pull request', 'something else'], 'verbatim_span':QUESTION}]}),
        turn_requests={r['requestId']})
    assert out['steps'] == []
    assert len(st.requests(OWNER)) == 2


def test_same_title_as_an_earlier_producer_question_is_its_own_ask(env, tmp_path):
    # No provenance (published in an earlier turn, not cited, not marked as a repeat): an equal title is a
    # different request, never folded into the open one.
    st, r, db = env
    r.update(requestId='00000000-0000-0000-0000-000000000088', aliases=[])
    st.create(OWNER, r)
    before = st.get(OWNER, r['requestId'])
    ledger = core.Ledger(tmp_path / 'ledger', db)
    out = core.process_reply(QUESTION, 'session', ledger=ledger, action_store=st, action_owner=OWNER,
        llm=lambda *_: json.dumps({'steps':[{'text':QUESTION, 'kind':'choose',
            'options':['open a pull request', 'something else'], 'verbatim_span':QUESTION}]}))
    assert len(out['steps']) == 1 and out['steps'][0]['requestId'] != r['requestId']
    assert len(st.requests(OWNER)) == 3
    assert st.get(OWNER, r['requestId']) == before


def test_pending_button_decision_cannot_be_retired(env):
    st, r, db = env
    def race(system, user):
        st.decide(OWNER, dict(requestId=r['requestId'], expectedRevision=1,
            choiceId='answer-text', revisionText='something else', idempotencyKey='pending'))
        return judged(system, user)
    assert chat.reconcile(core, st, OWNER, race, db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


def test_repeated_retired_question_is_held(env, tmp_path):
    st, r, db = env
    ledger = core.Ledger(tmp_path / 'ledger', db)
    step = dict(id='us_test', text=QUESTION, paragraph=QUESTION, verbatim_span=QUESTION,
                kind='choose', options=['open a pull request', 'something else'], session='session', status='open',
                created=1, requestId=r['requestId'])
    with ledger.edit('session') as data:
        data['steps'].append(step)
    chat.reconcile(core, st, OWNER, judged, db)
    out = core.process_reply(QUESTION, 'session', ledger=ledger, action_store=st, action_owner=OWNER,
        llm=lambda *_: json.dumps({'steps': [step], 'resolved': []}))
    assert out['text'] == core.HELD_REPLY


def test_repair_rest_rejects_client_evidence_and_stale_revision(env, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    st, r, db = env
    api = load('clarification_api', ROOT / 'dashboard/plugin_api.py')
    monkeypatch.setattr(api._load('chat'), 'llm', judged)
    # Function defaults bind at import; use a wrapper to inject the test judge.
    module = api._load('chat')
    original = module.reconcile
    monkeypatch.setattr(module, 'reconcile', lambda c, s, o, **kw: original(c, s, o, judged, **kw))
    app = FastAPI()
    app.include_router(api.create_router(tmp_path / 'ledger', db, action_store=st,
                                        owner_resolver=lambda sid: dict(OWNER, storedSessionId=sid)))
    client = TestClient(app)
    path = f'/requests/{r["requestId"]}/reconcile-chat'
    body = {'session': 'session', 'expectedRevision': 1}
    assert client.post(path, json={**body, 'answer': 'fake'}).status_code == 422
    assert client.post(path, json={**body, 'expectedRevision': 2}).status_code == 409
    result = client.post(path, json=body)
    assert result.status_code == 200 and result.json()['request']['state'] == 'superseded'
    assert client.get(f'/requests/{r["requestId"]}', params={'session':'session'}).json()['request']['state'] == 'superseded'


@pytest.mark.parametrize('wrap', [
    lambda j: '```json\n' + j + '\n```',   # observed live (Diplomacy request bedaa07f, 2026-10-27)
    lambda j: '```\n' + j + '\n```',
    lambda j: '  ' + j + '\n',
])
def test_fenced_judge_output_still_reconciles(env, wrap):
    st, r, db = env
    out = chat.reconcile(core, st, OWNER, lambda s, u: wrap(judged(s, u)), db)
    assert out and out[0]['request']['state'] == 'superseded'
    assert out[0]['chatEvidence']['executionAuthorized'] is False


@pytest.mark.parametrize('raw', [
    'Sure! ```json\n{"outcome":"answered","quote":"make the changes you want"}\n```',
    '```json\n{"outcome":"answered","quote":"make the changes you want"}\n``` trailing',
    '{"outcome":"answered","quote":"make the changes you want"} {"outcome":"unmatched"}',
    '```json\n["answered"]\n```',
])
def test_judge_prose_or_extra_objects_fail_closed(env, raw):
    st, r, db = env
    assert chat.reconcile(core, st, OWNER, lambda s, u: raw, db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


def _wrapper(request_id):
    body = {'operationId': 'op1', 'intent': {'request': {'requestId': request_id, 'owner': OWNER, 'aliases': []},
                                             'userText': 'C - drop the migration'}}
    return ('Canonical user decision. Act only on the frozen revision below.\n'
            + json.dumps(body, sort_keys=True, separators=(',', ':')))


def test_other_requests_canonical_decision_is_not_the_answer(env):
    st, r, db = env
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (_wrapper('5c9f061a-other'),))
    assert chat.stale_counts(core, st, db)['answeredOpen'] == 0
    assert chat.reconcile(core, st, OWNER, judged, db) == []
    # a decision naming this very request stays ordinary evidence for the judge
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (_wrapper(r['requestId']),))
    assert chat.stale_counts(core, st, db)['answeredOpen'] == 1


@pytest.mark.parametrize('prefix', ['', 'Go\n\n'])
def test_foreign_wrapper_keeps_first_reply_boundary(env, prefix):
    st, r, db = env
    with sqlite3.connect(db) as c:
        c.execute('DELETE FROM messages WHERE id=3')
        c.execute('UPDATE messages SET content=? WHERE id=2', (prefix + _wrapper('other'),))
        c.execute("INSERT INTO messages VALUES (3,'session','user','Open a pull request',1,NULL,NULL)")
    assert chat.evidence(core, r, db, st) is None
    assert chat.reconcile(core, st, OWNER, judged, db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


@pytest.mark.parametrize('mutation', ['gateway', 'profile', 'session', 'type', 'null', 'list'])
def test_wrapper_identity_is_scoped_and_well_formed(env, mutation):
    st, r, db = env
    req: dict = dict(requestId='other', owner=dict(OWNER), aliases=[dict(r['aliases'][0])])
    if mutation in ('gateway', 'profile', 'session'):
        key = {'gateway': 'gatewayId', 'profile': 'profile', 'session': 'storedSessionId'}[mutation]
        req['owner'][key] = 'foreign'
        if key != 'storedSessionId':
            req['aliases'][0][key] = 'foreign'
    elif mutation == 'type':
        req['aliases'][0]['type'] = 'message'
    elif mutation == 'null':
        req['requestId'] = None
        req['aliases'] = [{'id': None}]
    elif mutation == 'list':
        req['requestId'] = []
    text = 'Canonical user decision.\n' + json.dumps({'request': req})
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (text,))
    assert chat.evidence(core, r, db, st) is None


@pytest.mark.parametrize('prefix', ['', 'Go\n\n'])
@pytest.mark.parametrize('body', ['broken', 'null', '[]', '{}', '{"request":null}'])
def test_malformed_wrapper_fails_closed(env, prefix, body):
    st, r, db = env
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2',
                  (prefix + 'Canonical user decision.\n' + body,))
    assert chat.evidence(core, r, db, st) is None


@pytest.mark.parametrize('prefix', ['', 'Go\n\n'])
@pytest.mark.parametrize('opener', ['{"a":', '['])
def test_deeply_nested_wrapper_does_not_abort_consumers(env, prefix, opener):
    st, r, db = env
    text = prefix + 'Canonical user decision.\n' + '{"request":' + opener * 200000
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (text,))
    assert chat.evidence(core, r, db, st) is None
    assert chat.stale_counts(core, st, db)['answeredOpen'] == 0
    assert chat.answered_open(core, st, db) == []
    assert chat.reconcile(core, st, OWNER, judged, db) == []
    assert st.get(OWNER, r['requestId'])['state'] == 'open'


@pytest.mark.parametrize('mutation', ['owner_gateway', 'owner_profile', 'foreign_alias',
                                       'alias_type', 'alias_board', 'alias_container'])
def test_matching_id_cannot_bypass_wrapper_validation(env, mutation):
    st, r, db = env
    req: dict = dict(r, owner=dict(OWNER), aliases=[dict(r['aliases'][0])])
    if mutation.startswith('owner_'):
        req['owner'][{'owner_gateway': 'gatewayId', 'owner_profile': 'profile'}[mutation]] = 'foreign'
    elif mutation == 'foreign_alias':
        foreign = dict(req['aliases'][0], gatewayId='foreign')
        r = dict(r, aliases=r['aliases'] + [foreign])
        req = dict(req, requestId='other', aliases=[foreign])
    elif mutation == 'alias_type':
        req['aliases'][0]['type'] = 'unknown'
    elif mutation == 'alias_board':
        req['aliases'][0]['board'] = 'unexpected'
    else:
        req['aliases'] = {}
    text = 'Canonical user decision.\n' + json.dumps({'request': req})
    assert chat.foreign_decision(text, r) is True


def test_quoted_canonical_phrase_is_ordinary_reply(env):
    st, r, db = env
    text = 'Please explain this phrase: ' + _wrapper('other')
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (text,))
    assert chat.evidence(core, r, db, st)['answer'] == text


@pytest.mark.parametrize('prefix', ['', 'Go\n\n'])
@pytest.mark.parametrize('alias', [False, True])
def test_real_prompt_admission_wrapper_matching_owner_remains_evidence(env, prefix, alias):
    st, r, db = env
    delivery = load('chat_prompt_delivery', ROOT / 'prompt_delivery.py')
    req = dict(r, requestId='other') if alias else r
    op = dict(operationId='op-test', owner=OWNER,
              intent=dict(request=req, userText='Go' if prefix else 'chosen'))
    text = delivery.PromptAdmission._params(op)['text']
    assert text.startswith(prefix + 'Canonical user decision.')
    with sqlite3.connect(db) as c:
        c.execute('UPDATE messages SET content=? WHERE id=2', (text,))
    assert chat.evidence(core, r, db, st)['answer'] == text


def _aurora_http_response(payload):
    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps(payload).encode('utf-8')
    return _Resp()


def _make_authorizing_choice(st, step_id='us_37ad38edc7'):
    req = dict(
        schemaVersion=2,
        owner=OWNER,
        requestId='6346281b-8226-450b-9898-6acaf750468c',
        revision=1,
        kind='choice',
        title='Move PR #1493 to the front of the merge queue?',
        scope={
            'complete': True,
            'markdown': 'Should I move PR #1493 to the front of the queue?\n\nOptions: Yes, do both / Leave it as is',
            'sourceRefs': [{'gatewayId': OWNER['gatewayId'], 'profile': OWNER['profile'], 'type': 'user_step', 'id': step_id}],
        },
        limits=[],
        exclusions=[],
        outcomes={'answer': 'Record choice.'},
        choices=[
            {'id': 'answer-0', 'label': 'Yes, do both', 'effect': 'answer', 'authorizes': True},
            {'id': 'answer-1', 'label': 'Leave it as is', 'effect': 'answer'},
            {'id': 'answer-text', 'label': 'Answer in your own words', 'effect': 'answer'},
        ],
        aliases=[{'gatewayId': OWNER['gatewayId'], 'profile': OWNER['profile'], 'type': 'user_step', 'id': step_id}],
        state='open',
    )
    st.create(OWNER, req)
    return st.get(OWNER, req['requestId'])


def test_aurora_session_outcome_plain_text_reply_retires_after_completion(monkeypatch, tmp_path):
    st = core.ActionStore(tmp_path / 'actions.sqlite3')
    req = _make_authorizing_choice(st, 'us_37ad38edc7')
    missing_db = tmp_path / 'nonexistent_state.db'

    messages = [
        {'id': 10, 'role': 'tool', 'tool_name': 'session_outcome',
         'content': json.dumps({'ok': True, 'steps': ['us_37ad38edc7'], 'declared': True, 'outcome': {'kind': 'decision'}}),
         'created_at': '2026-12-02T23:36:17+00:00', 'metadata': {}},
        {'id': 11, 'role': 'assistant', 'content': 'I would not replan the cards. Want me to move #1493?',
         'created_at': '2026-12-02T23:36:25+00:00', 'metadata': {}},
    ]

    monkeypatch.setattr(chat._pg_bridge, 'aurora_user_steps_config', lambda _p: ('http://127.0.0.1:8780', 'tok'))
    monkeypatch.setattr(chat.urllib.request, 'urlopen', lambda *_a, **_kw: _aurora_http_response({
        'session_id': OWNER['storedSessionId'], 'session_found': True, 'messages': messages,
    }))

    # 1. No user reply yet: genuine open step stays open.
    assert chat.evidence(core, req, missing_db, st) is None
    assert chat.reconcile(core, st, OWNER, judged, missing_db) == []
    assert st.get(OWNER, req['requestId'])['state'] == 'open'

    # 2. User replies in plain text, but assistant hasn't completed its turn yet:
    #    authorizes=True choice must NOT retire before completion.
    messages.append({
        'id': 12, 'role': 'user', 'content': 'Okay do those things',
        'created_at': '2026-12-02T23:37:13+00:00', 'metadata': {},
    })
    ev = chat.evidence(core, req, missing_db, st)
    assert ev is not None and ev['answer'] == 'Okay do those things' and ev['completion'] == ''
    assert ev['replyAt'] is not None
    answered_judge = lambda _s, u: json.dumps({'outcome': 'answered', 'quote': json.loads(u)['answer']})
    assert chat.reconcile(core, st, OWNER, answered_judge, missing_db) == []
    assert st.get(OWNER, req['requestId'])['state'] == 'open'

    # 3. Assistant completes its turn without re-asking: now retires to superseded, non-authorizing.
    messages.append({
        'id': 13, 'role': 'tool', 'tool_name': 'session_outcome',
        'content': json.dumps({'ok': True, 'declared': True, 'outcome': {'kind': 'waiting'}}),
        'created_at': '2026-12-02T23:38:54+00:00', 'metadata': {},
    })
    messages.append({
        'id': 14, 'role': 'assistant', 'content': "I didn't do either step; waiting on the merge train.",
        'created_at': '2026-12-02T23:39:01+00:00', 'metadata': {},
    })
    ao = chat.answered_open(core, st, missing_db)
    assert len(ao) == 1 and ao[0]['requestId'] == req['requestId'] and ao[0]['replyAt'] is not None
    out = chat.reconcile(core, st, OWNER, answered_judge, missing_db)
    assert len(out) == 1
    assert out[0]['request']['state'] == 'superseded'
    assert out[0]['chatEvidence']['executionAuthorized'] is False
    assert out[0]['chatEvidence']['permissionGrants'] == []
    assert out[0]['chatEvidence']['messageIds'] == [11, 12, 14]


def test_aurora_reasked_session_outcome_step_fails_closed(monkeypatch, tmp_path):
    st = core.ActionStore(tmp_path / 'actions.sqlite3')
    req = _make_authorizing_choice(st, 'us_reasked')
    missing_db = tmp_path / 'nonexistent_state.db'

    messages = [
        {'id': 1, 'role': 'tool', 'tool_name': 'session_outcome',
         'content': json.dumps({'ok': True, 'steps': ['us_reasked'], 'declared': True}), 'metadata': {}},
        {'id': 2, 'role': 'assistant', 'content': 'Move PR #1493?', 'metadata': {}},
        {'id': 3, 'role': 'user', 'content': 'Okay do those things', 'metadata': {}},
        {'id': 4, 'role': 'tool', 'tool_name': 'session_outcome',
         'content': json.dumps({'ok': True, 'steps': ['us_reasked'], 'declared': True}), 'metadata': {}},
        {'id': 5, 'role': 'assistant', 'content': 'Still need confirmation on PR #1493.', 'metadata': {}},
    ]
    monkeypatch.setattr(chat._pg_bridge, 'aurora_user_steps_config', lambda _p: ('http://127.0.0.1:8780', 'tok'))
    monkeypatch.setattr(chat.urllib.request, 'urlopen', lambda *_a, **_kw: _aurora_http_response({
        'session_id': OWNER['storedSessionId'], 'session_found': True, 'messages': messages,
    }))
    assert chat.evidence(core, req, missing_db, st) is None
    assert chat.reconcile(core, st, OWNER, judged, missing_db) == []
    assert st.get(OWNER, req['requestId'])['state'] == 'open'


def test_aurora_unavailable_falls_back_to_sqlite(monkeypatch, env):
    st, r, db = env
    monkeypatch.setattr(chat._pg_bridge, 'aurora_user_steps_config', lambda _p: ('http://127.0.0.1:8780', 'tok'))
    def fail(*_a, **_kw):
        raise chat.urllib.error.URLError('connection refused')
    monkeypatch.setattr(chat.urllib.request, 'urlopen', fail)
    out = chat.reconcile(core, st, OWNER, judged, db)
    assert len(out) == 1 and out[0]['request']['state'] == 'superseded'
