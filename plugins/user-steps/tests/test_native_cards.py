"""Native local Release lookup preserves the source owner and never decides."""
import json
import sqlite3

import pytest
from test_linked_release import setup_offer
from test_withdrawal import ROOT, OWNER, core, load_module

native = load_module('native_cards_test', ROOT / 'native_cards.py')


def setup(tmp_path, monkeypatch):
    mirror, store, path, hr = setup_offer(tmp_path)
    monkeypatch.setattr(core, 'home', lambda: tmp_path)
    mirror.remote.gateway = lambda: 'gateway-a'
    # Match the reported allowance_exhausted stop: an open stamped ask on triage,
    # not a runnable or ordinarily blocked task. No release is invoked by lookup.
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE tasks SET status='triage'")
    mirror.reconcile(OWNER)
    target = dict(ownerGateway='gateway-a', ownerProfile='default', board='default', task='t_test')
    return mirror, store, path, target


@pytest.mark.parametrize('session', ['session-a', 'session-b'])
def test_local_exhausted_release_lookup_is_exact_and_passive(tmp_path, monkeypatch, session):
    mirror, store, path, target = setup(tmp_path, monkeypatch)
    original = store.requests(OWNER)[0]
    result = native.request_for(mirror, dict(OWNER, storedSessionId=session), target)
    assert result == original
    assert [c['label'] for c in result['choices']] == ['Release', "Don't"]
    assert store.requests(dict(OWNER, storedSessionId='session-b')) == []
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT status FROM tasks').fetchone()[0] == 'triage'
        assert conn.execute('SELECT count(*) FROM task_comments').fetchone()[0] == 0
    with store._read() as conn:
        assert conn.execute('SELECT count(*) FROM operations').fetchone()[0] == 0


@pytest.mark.parametrize('invalid', ['profile', 'board', 'task', 'unlinked', 'released', 'revised', 'withdrawn'])
def test_local_lookup_never_binds_unrelated_or_retired_ask(tmp_path, monkeypatch, invalid):
    mirror, store, path, target = setup(tmp_path, monkeypatch)
    owner = dict(OWNER, storedSessionId='session-b')
    if invalid in ('profile', 'board', 'task'):
        target[{'profile': 'ownerProfile', 'board': 'board', 'task': 'task'}[invalid]] = 'other'
    elif invalid == 'unlinked':
        owner['storedSessionId'] = 'unrelated'
    elif invalid == 'released':
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE task_chat_links SET released=1 WHERE chat_session='session-b'")
    else:
        request = store.requests(OWNER)[0]
        if invalid == 'withdrawn':
            store.withdraw(OWNER, request['requestId'], by='agent', reason='not needed')
        else:
            store.revise(OWNER, request['requestId'], 1, dict(request, title='Different scope'))
    with pytest.raises(core.ActionError, match='unavailable|undecided'):
        native.request_for(mirror, owner, target)


def test_tool_routes_local_ask_without_remote_courier(tmp_path, monkeypatch):
    from test_review_regressions import plugin_at
    plugin = plugin_at(tmp_path, monkeypatch)
    mirror, store, _, target = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(plugin, '_presenter', lambda st: mirror)
    result = json.loads(plugin.publish_action_request({'cardAsk': target}, session_id=OWNER['storedSessionId']))
    assert 'error' not in result
    assert result['request'] == store.requests(OWNER)[0]


@pytest.mark.parametrize('exc', [OSError('no courier identity'), ImportError('no hub view')])
@pytest.mark.parametrize('local', [True, False])
def test_unavailable_gateway_identity_is_structured_409(tmp_path, monkeypatch, exc, local):
    mirror, store, path, target = setup(tmp_path, monkeypatch)
    if not local:
        target['ownerGateway'] = 'gateway-b'

    def boom():
        raise exc
    mirror.remote.gateway = boom
    with pytest.raises(core.ActionError) as err:
        native.request_for(mirror, dict(OWNER, storedSessionId='session-a'), target)
    assert err.value.status == 409
    assert 'Remote ask unavailable' in str(err.value)


@pytest.mark.parametrize('status', ['running', 'done'])
def test_local_lookup_rechecks_card_snapshot(tmp_path, monkeypatch, status):
    mirror, store, path, target = setup(tmp_path, monkeypatch)
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE tasks SET status=?', (status,))
    with pytest.raises(core.ActionError) as err:
        native.request_for(mirror, dict(OWNER, storedSessionId='session-b'), target)
    assert err.value.status == 409


def test_local_lookup_ignores_unbound_plain_ask(tmp_path, monkeypatch):
    mirror, store, path, target = setup(tmp_path, monkeypatch)
    target['task'] = 't_unbound'
    with pytest.raises(core.ActionError) as err:
        native.request_for(mirror, dict(OWNER, storedSessionId='session-a'), target)
    assert err.value.status == 409
