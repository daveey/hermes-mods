"""The task-owner GET is read-only reuse, not new release authority."""
import json
import sqlite3
import sys
from types import ModuleType

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_linked_release import setup_offer
from test_withdrawal import ROOT, OWNER, core, load_module


PREFIX = '/api/plugins/user-steps'


def endpoint(tmp_path, monkeypatch, offer='exhausted'):
    mirror, store, board, hr = setup_offer(tmp_path)
    if offer != 'exhausted':
        hr['scope'] = ('Explicit bounded release scope' if offer == 'ordinary' else
                       'Safety approval: preserve every other hold')
        with sqlite3.connect(board) as c:
            c.execute('UPDATE tasks SET human_request=?', (json.dumps(hr),))
        mirror.reconcile(OWNER)
    monkeypatch.setattr(core, 'home', lambda: tmp_path)
    monkeypatch.setattr(core, 'kanban_boards', lambda home: [('default', board)])
    monkeypatch.setattr(core, 'server_owner', lambda sid: dict(OWNER, storedSessionId=sid))
    api = load_module('task_requests_api', ROOT / 'dashboard' / 'plugin_api.py')
    original_load = api._load
    monkeypatch.setattr(api, '_load', lambda name: core if name == 'core' else original_load(name))
    router = api.create_router(action_store=store, state_db=tmp_path / 'state.db')
    # A GET must not acquire the recovery worker, even on its first request.
    def forbidden(*a, **kw):
        raise AssertionError('read-only task lookup initialized a producer/runtime')
    monkeypatch.setattr(api._load('outbox'), 'acquire', forbidden)
    monkeypatch.setattr(api._load('kanban_mirror'), 'Mirror', forbidden)
    app = FastAPI()
    app.include_router(router, prefix=PREFIX)
    client = TestClient(app)
    return client, store, board, hr


def get(client, **params):
    return client.get(PREFIX + '/task-requests', params=params or dict(board='default', task='t_test'))


def database_snapshot(paths):
    result = []
    for path in paths:
        with sqlite3.connect(path) as c:
            result.append('\n'.join(c.iterdump()))
    return result


@pytest.mark.parametrize('offer', ['ordinary', 'exhausted', 'safety'])
def test_exact_offer_no_chat_link_no_writes(tmp_path, monkeypatch, offer):
    client, store, board, hr = endpoint(tmp_path, monkeypatch, offer)
    with sqlite3.connect(board) as c:
        c.execute('DROP TABLE task_chat_links')
    original = store.requests(OWNER)[0]
    paths = [store.path, board, tmp_path / 'state.db']
    before = database_snapshot(paths)
    response = get(client)
    assert response.status_code == 200, response.text
    rows = response.json()['requests']
    assert len(rows) == 1
    assert (rows[0]['owner'], rows[0]['requestId'], rows[0]['revision']) == (
        OWNER, original['requestId'], original['revision'])
    assert rows[0]['release_binding_current'] is True
    assert rows[0]['choices'] == original['choices']
    assert database_snapshot(paths) == before


@pytest.mark.parametrize('invalid', [
    'missing-projections', 'missing-requests', 'missing-revisions', 'missing-file',
    'wrong-gateway', 'wrong-profile', 'stale-generation', 'changed-ask',
    'deleted-session', 'deleted-task', 'completed', 'remote', 'no-stamp',
    'unqualified-gateway', 'wrong-board', 'wrong-task', 'changed-body',
    'withdrawn', 'snapshot-task', 'snapshot-session',
])
def test_unavailable_offer_is_empty(tmp_path, monkeypatch, invalid):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    params = dict(board='default', task='t_test')
    if invalid.startswith('missing-') and invalid.split('missing-')[1] in ('projections', 'requests', 'revisions'):
        table = {'missing-projections': 'kanban_projections', 'missing-requests': 'requests',
                 'missing-revisions': 'revisions'}[invalid]
        with sqlite3.connect(store.path) as c:
            c.execute('DROP TABLE ' + table)
    elif invalid == 'missing-file':
        store.path.unlink()
    elif invalid in ('wrong-gateway', 'wrong-profile'):
        key = 'gatewayId' if invalid == 'wrong-gateway' else 'profile'
        monkeypatch.setattr(core, 'server_owner', lambda sid: dict(OWNER, storedSessionId=sid, **{key: 'elsewhere'}))
    elif invalid == 'deleted-session':
        with sqlite3.connect(tmp_path / 'state.db') as c:
            c.execute('DELETE FROM sessions')
    elif invalid == 'withdrawn':
        r = store.requests(OWNER)[0]
        store.withdraw(OWNER, r['requestId'], expected_revision=r['revision'], reason='retired', by='user')
    elif invalid in ('wrong-board', 'wrong-task'):
        params['board' if invalid == 'wrong-board' else 'task'] = 'other'
    elif invalid in ('remote', 'snapshot-task', 'snapshot-session'):
        with sqlite3.connect(store.path) as c:
            snap = json.loads(c.execute('SELECT snapshot FROM kanban_projections').fetchone()[0])
            snap[{'remote': 'remote', 'snapshot-task': 'task', 'snapshot-session': 'session'}[invalid]] = 'elsewhere'
            c.execute('UPDATE kanban_projections SET snapshot=?', (json.dumps(snap),))
    elif invalid == 'changed-body':
        with sqlite3.connect(store.path) as c:
            body = json.loads(c.execute('SELECT body FROM revisions').fetchone()[0])
            body['title'] = 'Expanded scope'
            c.execute('UPDATE revisions SET body=?', (json.dumps(body),))
    else:
        with sqlite3.connect(board) as c:
            if invalid == 'stale-generation':
                c.execute("INSERT INTO task_events(task_id,kind) VALUES ('t_test','blocked')")
            elif invalid == 'deleted-task':
                c.execute('DELETE FROM tasks')
            elif invalid == 'completed':
                c.execute("UPDATE tasks SET status='done'")
            elif invalid == 'unqualified-gateway':
                c.execute('UPDATE kanban_sync_state SET gateway_id=NULL')
            elif invalid == 'missing-sync':
                c.execute('DROP TABLE kanban_sync_state')
            else:
                if invalid == 'no-stamp':
                    hr.pop('release_target')
                else:
                    hr['release_target']['episode'] = 'new-episode'
                c.execute('UPDATE tasks SET human_request=?', (json.dumps(hr),))
    response = get(client, **params)
    assert response.status_code == 200, response.text
    assert response.json() == {'requests': []}
    if invalid == 'missing-file':
        assert not store.path.exists()


def test_local_only_task_lookup_does_not_require_sync_activation(tmp_path, monkeypatch):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    with sqlite3.connect(board) as c:
        c.execute('DROP TABLE kanban_sync_state')
    assert len(get(client).json()['requests']) == 1


def test_duplicate_current_canonical_offers_fail_closed(tmp_path, monkeypatch):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    with sqlite3.connect(store.path) as c:
        row = c.execute('SELECT * FROM kanban_projections').fetchone()
        columns = [r[1] for r in c.execute('PRAGMA table_info(kanban_projections)')]
        binding = dict(zip(columns, row))
        frozen = json.loads(binding['request'])
        frozen['requestId'] = 'duplicate-canonical-request'
        frozen['owner']['storedSessionId'] = 'session-b'
        binding['request_id'] = frozen['requestId']
        binding['session'] = 'session-b'
        snap = json.loads(binding['snapshot'])
        snap['session'] = 'session-b'
        binding['snapshot'] = json.dumps(snap)
        binding['request'] = json.dumps(frozen)
        c.execute('INSERT INTO requests VALUES (?,?,?,?,?,NULL)',
                  (binding['namespace'], binding['request_id'], 'session-b', frozen['revision'], 'open'))
        c.execute('INSERT INTO revisions VALUES (?,?,?,?)',
                  (binding['namespace'], binding['request_id'], frozen['revision'], json.dumps(frozen)))
        c.execute('INSERT INTO kanban_projections (' + ','.join(columns) + ') VALUES (' +
                  ','.join('?' for _ in columns) + ')', [binding[k] for k in columns])
    response = get(client)
    assert response.status_code == 409
    assert 'Ambiguous' in response.json()['detail']


@pytest.mark.parametrize('recorded_state', ['open', 'resolved'])
def test_recorded_task_result_survives_offer_closure_read_only(tmp_path, monkeypatch, recorded_state):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    r = store.requests(OWNER)[0]
    decision = store.decide(OWNER, dict(requestId=r['requestId'], expectedRevision=r['revision'],
                                       choiceId='card-0', revisionText='Release', idempotencyKey='task-recovery'))
    with sqlite3.connect(board) as c:
        c.execute("UPDATE tasks SET status='ready',human_request=NULL")
        c.execute("INSERT INTO task_events(task_id,kind) VALUES ('t_test','unblocked')")
    with sqlite3.connect(store.path) as c:
        c.execute('UPDATE requests SET state=?', (recorded_state,))
    paths = [store.path, board, tmp_path / 'state.db']
    before = database_snapshot(paths)
    response = get(client)
    assert response.status_code == 200, response.text
    rows = response.json()['requests']
    assert len(rows) == 1
    assert rows[0]['requestId'] == r['requestId']
    assert rows[0]['resolution']['operationId'] == decision['operation']['operationId']
    assert rows[0]['state'] == recorded_state
    assert not rows[0].get('release_binding_current')
    assert rows[0]['presentation']['sourceRef']['id'] == 't_test'
    assert database_snapshot(paths) == before
    assert get(client, board='default', task='other').json() == {'requests': []}


@pytest.mark.parametrize('invalid', ['namespace', 'body', 'remote', 'snapshot-task', 'snapshot-session',
                                      'unstamped', 'withdrawn', 'resolution-revision'])
def test_recorded_result_cannot_revive_or_cross_binding(tmp_path, monkeypatch, invalid):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    r = store.requests(OWNER)[0]
    store.decide(OWNER, dict(requestId=r['requestId'], expectedRevision=r['revision'],
                            choiceId='card-0', revisionText='Release', idempotencyKey='old-result'))
    with sqlite3.connect(board) as c:
        c.execute("UPDATE tasks SET status='ready',human_request=NULL")
    if invalid == 'namespace':
        monkeypatch.setattr(core, 'server_owner', lambda sid: dict(OWNER, storedSessionId=sid, gatewayId='foreign'))
    else:
        with sqlite3.connect(store.path) as c:
            if invalid == 'withdrawn':
                c.execute("UPDATE requests SET state='withdrawn'")
            elif invalid == 'resolution-revision':
                c.execute("UPDATE requests SET resolution=json_set(resolution,'$.revision',99)")
            elif invalid == 'body':
                c.execute("UPDATE revisions SET body=json_set(body,'$.title','changed')")
            else:
                snap = json.loads(c.execute('SELECT snapshot FROM kanban_projections').fetchone()[0])
                if invalid == 'unstamped':
                    snap['ask'].pop('release_target')
                else:
                    snap[{'remote': 'remote', 'snapshot-task': 'task', 'snapshot-session': 'session'}[invalid]] = 'foreign'
                c.execute('UPDATE kanban_projections SET snapshot=?', (json.dumps(snap),))
    assert get(client).json() == {'requests': []}


def test_query_requires_exact_identifiers(tmp_path, monkeypatch):
    client, store, board, hr = endpoint(tmp_path, monkeypatch)
    assert client.get(PREFIX + '/task-requests').status_code == 422
    assert get(client, board='', task='t_test').status_code == 422
    assert get(client, board='default ', task='t_test').json() == {'requests': []}


def test_server_owner_empty_is_namespace_only(monkeypatch):
    identity = ModuleType('hermes_cli.install_identity')
    identity.get_install_id = lambda: 'fixture-install'
    profiles = ModuleType('hermes_cli.profiles')
    profiles.current_profile_name = lambda: 'fixture-profile'
    monkeypatch.setitem(sys.modules, 'hermes_cli.install_identity', identity)
    monkeypatch.setitem(sys.modules, 'hermes_cli.profiles', profiles)
    namespace = core.server_owner('')
    assert namespace == dict(gatewayId='install:fixture-install', profile='fixture-profile', storedSessionId='')
    with pytest.raises(core.ActionError):
        core.validate_owner(namespace)
    profiles.current_profile_name = lambda: ''
    with pytest.raises(core.ActionError) as error:
        core.server_owner('')
    assert error.value.status == 503
    identity.get_install_id = lambda: None
    with pytest.raises(core.ActionError):
        core.server_owner('')
