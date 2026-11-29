"""Configured production adapter -> real ActionStore -> real board receiver."""
from threading import Event

import pytest
from core_runtime import require_isolated_core

require_isolated_core()
from tests.session_state import conftest as harness
from tests.waiting import wait_until
from test_session_state_collector import setup_reader
from hermes_cli import kanban_db as kb
from hermes_session_state_actions import apply_action, ActionRefused
from test_withdrawal import ROOT, load_module

kanban_root = harness.kanban_root
registry = harness.registry
board = harness.board
db = harness.db
clock = harness.clock
store = harness.store


def environment(tmp_path, monkeypatch, board, store):
    core, owner, disposals = setup_reader(tmp_path, monkeypatch)
    adapter = load_module('configured_adapter_test', ROOT / 'session_state.py')
    api = adapter._api()
    tid = kb.create_task(board, title='Configured decision', assignee='worker', session_id='chat')
    assert kb.block_task(board, tid, kind='needs_input', human_request=harness.HUMAN_REQUEST)
    (tmp_path / 'install_id').write_text('a' * 32 + '\n')
    st = core.ActionStore(tmp_path / 'user-steps' / 'actions.sqlite3')
    mirror_module = api._load('kanban_mirror')
    mirror = mirror_module.Mirror(core, st)
    mirror.reconcile(owner)
    request = st.requests(owner)[0]
    obj = store.recompute('chat')
    key = 'default/' + tid
    payload = dict(action='answer', session_id='chat', card=key, episode=obj['cards'][key]['block_episode'],
        request_id=request['requestId'], request_owner=owner, request_revision=request['revision'],
        choice_id=request['choices'][0]['id'], idempotency_key='same-click')
    return core, st, owner, tid, payload, disposals, mirror_module


@pytest.mark.parametrize('inventory', [False, True])
def test_registered_pending_delivery_replay_recovery_and_reblock(tmp_path, monkeypatch, db, board, store, inventory):
    core, st, owner, tid, payload, disposals, mod = environment(tmp_path, monkeypatch, board, store)
    if inventory:
        payload.update(inventory=True, session_id='')
        before = store.inventory.recompute()
        assert before['cards'][payload['card']]['view']['request_id'] == payload['request_id']
    entered, release = Event(), Event()
    original = mod.Mirror.deliver

    def held(self, operation):
        entered.set()
        assert release.wait(10)
        return original(self, operation)

    monkeypatch.setattr(mod.Mirror, 'deliver', held)
    try:
        first = apply_action(store, payload)
        obj = first['inventory'] if inventory else first['object']
        assert entered.wait(5)
        assert first['operation']['dispatchState'] == 'pending'
        assert first['resolution']['delivery'] == 'pending'
        assert obj['resolutions'][-1]['delivery'] == 'pending'
        assert not obj['cards'][payload['card']]['red']
        assert 'unblocked by you' not in obj['cards'][payload['card']]['detail']
        duplicate = apply_action(store, payload)
        assert duplicate['operation']['operationId'] == first['operation']['operationId']
        assert len(st.undelivered(owner['gatewayId'], owner['profile'])) == 1
        release.set()
        oid = first['operation']['operationId']
        wait_until(lambda: st.operation(owner, oid)['operation']['dispatchState'] == 'delivered', timeout=10)
        assert kb.get_task(board, tid).status != 'blocked'
        settled = apply_action(store, payload)
        assert settled['operation']['operationId'] == oid
        assert settled['resolution']['delivery'] == 'committed'
        assert kb.block_task(board, tid, kind='needs_input', human_request=harness.HUMAN_REQUEST)
        later = store.inventory.recompute() if inventory else store.recompute('chat')
        assert later['cards'][payload['card']]['red'], str(later.get('sources')) + '\n' + str(later['cards'][payload['card']]) + '\n' + str(later['resolutions'])
        status = kb.get_task(board, tid).status
        with pytest.raises(ActionRefused):
            apply_action(store, dict(payload, episode=later['cards'][payload['card']]['block_episode']))
        assert kb.get_task(board, tid).status == status
    finally:
        release.set()
        for dispose in disposals:
            dispose()


@pytest.mark.parametrize('change', [
    {'request_revision': 2}, {'choice_id': 'wrong'}, {'card': 'default/t_wrong'},
    {'request_owner': {'gatewayId': 'install:' + 'b' * 32, 'profile': 'default', 'storedSessionId': 'chat'}},
    {'request_owner': {'gatewayId': 'install:' + 'a' * 32, 'profile': 'other', 'storedSessionId': 'chat'}},
    {'idempotency_key': ''}, {'request_revision': True}, {'episode': 'stale'},
])
def test_configured_binding_refusals_commit_no_operation(tmp_path, monkeypatch, db, board, store, change):
    _, st, owner, tid, payload, disposals, _ = environment(tmp_path, monkeypatch, board, store)
    try:
        with pytest.raises(ActionRefused):
            apply_action(store, dict(payload, **change))
        assert st.undelivered(owner['gatewayId'], owner['profile']) == []
        assert store.resolutions('chat') == []
        assert kb.get_task(board, tid).status == 'blocked'
    finally:
        for dispose in disposals:
            dispose()
