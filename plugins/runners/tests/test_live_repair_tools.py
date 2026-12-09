"""Registered tool authority fences and refusal when canonical repair status is unavailable."""
import json
import sys
import threading
from copy import deepcopy
from types import ModuleType, SimpleNamespace

import pytest

pytestmark = pytest.mark.usefixtures("receipt_reader")

from plugins.runners import register
from plugins.runners.tests.test_repairs import env, PRINCIPAL, reserve
from plugins.runners.tests.test_receipts import make_store, OP


@pytest.fixture
def registered_tools(env, monkeypatch, tmp_path):
    from plugins.runners.dashboard import plugin_api as api
    from plugins.runners import operations, receipts
    e = env
    row = reserve(e)
    profile = e.service.config['owner_profile']
    server = SimpleNamespace(_sessions_lock=threading.RLock(), _profile_home=lambda _: None,
        _session_auth_user_id=lambda r: r['auth_user_id'],
        _sessions={'runtime': dict(session_key='chat_first', profile_home=None,
            auth_user_id=PRINCIPAL, agent=SimpleNamespace(session_id='chat_compressed'))})
    module = ModuleType('tui_gateway')
    module.server = server
    monkeypatch.setitem(sys.modules, 'tui_gateway', module)
    service_id = 'service_' + 'a' * 32
    e.service.config['bindings'] = [dict(runner_id=e.runner['id'], service_ref=service_id, host_id=e.host['id'])]
    e.runner['display_name'] = 'example-canary-1'
    path = make_store(tmp_path, ns=json.dumps(['install:test', profile]))
    monkeypatch.setattr(receipts, 'store_path', lambda: path)
    calls = []
    monkeypatch.setattr(operations, 'BrokerClient', lambda: SimpleNamespace(
        request=lambda body: calls.append(body) or dict(ok=True)))
    monkeypatch.setattr(api, 'service', lambda: e.service)
    monkeypatch.setattr(api, 'active_profile', lambda: profile)
    monkeypatch.setattr(api, 'repair_domain', lambda _: e.domain)
    tools = {}
    register(SimpleNamespace(register_tool=lambda **kw: tools.update({kw['name']: kw['handler']})))
    args = dict(repair_id=row['id'], operation_id=OP)
    operate_args = dict(repair_id=row['id'], operation='diagnose', target_id=service_id)
    def invoke(tool, sid='runtime'):
        return json.loads(tools[tool](args if tool == 'runners_receipt' else operate_args, session_id=sid))
    return SimpleNamespace(e=e, row=row, server=server, calls=calls, invoke=invoke)


def change_record(t, *, state, active=1, **fields):
    cp = t.e.domain._cp
    row = t.e.domain.get(t.row['id'], principal=PRINCIPAL)
    row.update(state=state, **fields)
    cp.request('POST', '/v1/stores/runners/repairs/records/update', payload={
        'namespace': cp.namespace, 'repair_id': row['id'], 'payload': json.dumps(row), 'active': active,
    })


@pytest.fixture
def live_tools(registered_tools, monkeypatch):
    t = registered_tools
    # Supply an already-resolved status to exercise the registered tools as
    # consumers. This does not run, emulate, or claim success for reconciliation.
    t.resolved = deepcopy(t.row)
    t.resolved['state'] = 'active'
    t.resolved['session'].update(state='running', stored_session_id='chat_first',
                                 lineage_tip_id='chat_compressed', initial_turn_id='turn_first')

    def resolved_status(repair_id, *, principal):
        assert (repair_id, principal) == (t.row['id'], PRINCIPAL)
        return deepcopy(t.resolved)

    monkeypatch.setattr(t.e.domain, 'reconcile', resolved_status)
    return t


@pytest.mark.parametrize('previous', ['unknown_outcome', 'paused'])
@pytest.mark.parametrize('sid', ['runtime', 'chat_first', 'chat_compressed'])
def test_receipt_consumes_resumed_chat_status(live_tools, previous, sid):
    t = live_tools
    change_record(t, state=previous)
    assert t.invoke('runners_receipt', sid)['verified'] is True


@pytest.mark.parametrize('previous', ['unknown_outcome', 'paused'])
def test_operate_consumes_resumed_chat_status(live_tools, previous):
    t = live_tools
    change_record(t, state=previous)
    assert t.invoke('runners_operate')['ok'] is True
    assert len(t.calls) == 1


@pytest.mark.parametrize('tool', ['runners_receipt', 'runners_operate'])
@pytest.mark.parametrize('terminal', ['closed', 'failed', 'archived'])
def test_terminal_repair_stays_refused(live_tools, tool, terminal):
    t = live_tools
    state = 'closed' if terminal == 'archived' else terminal
    t.resolved['state'] = state
    t.resolved['session']['state'] = terminal
    change_record(t, state=state, active=0)
    out = t.invoke(tool)
    assert out.get('reason', out.get('refusal')) == 'repair_not_active'
    assert not t.calls


@pytest.mark.parametrize('tool', ['runners_receipt', 'runners_operate'])
@pytest.mark.parametrize('other', ['principal', 'session', 'owner', 'revision', 'entity'])
def test_other_authority_stays_refused(live_tools, tool, other):
    t = live_tools
    change_record(t, state='active')
    if other == 'principal':
        t.server._sessions['runtime']['auth_user_id'] = 'other-principal'
    elif other == 'session':
        t.server._sessions['runtime'].update(session_key='other-chat', agent=SimpleNamespace(session_id='other-tip'))
    elif other == 'owner':
        t.e.service.config['owner_epoch'] += 1
    elif other == 'revision':
        t.e.service.config['config_revision'] += 1
    else:
        # The requested target/receipt must not authorize an unrelated repair subject.
        t.resolved['entity_id'] = 'runner_' + '9' * 32
    out = t.invoke(tool)
    assert not out.get('verified', out.get('ok', False))
    assert not t.calls


@pytest.mark.parametrize('tool', ['runners_receipt', 'runners_operate'])
def test_core_unavailable_refuses_without_mutating_repair(registered_tools, runners_cp, monkeypatch, tool):
    from plugins.runners import receipts

    t = registered_tools
    monkeypatch.setattr(receipts, '_read_receipt', lambda *args: pytest.fail('receipt read before repair authorization'))
    change_record(t, state='unknown_outcome')
    before = t.e.domain.get(t.row['id'], principal=PRINCIPAL)
    calls = len(runners_cp.calls)
    with pytest.raises(RuntimeError, match='^repair_core_unavailable$'):
        t.e.domain.reconcile(t.row['id'], principal=PRINCIPAL)
    out = t.invoke(tool)
    assert out.get('reason', out.get('refusal')) == 'runner_operation_unavailable_or_unauthorized'
    assert t.e.domain.get(t.row['id'], principal=PRINCIPAL) == before
    assert all(method == 'GET' for _, method, _, _ in runners_cp.calls[calls:])
    assert not t.calls


@pytest.mark.parametrize('tool', ['runners_receipt', 'runners_operate'])
def test_lineage_tip_only_binding(live_tools, tool):
    t = live_tools
    t.server._sessions['runtime']['session_key'] = 'unmatched-old-key'
    out = t.invoke(tool, 'chat_compressed')
    assert out.get('verified', out.get('ok')) is True


@pytest.mark.parametrize('tool', ['runners_receipt', 'runners_operate'])
def test_principal_change_during_reconciliation_refused(live_tools, tool, monkeypatch):
    t = live_tools
    reconcile = t.e.domain.reconcile
    def changed(*a, **kw):
        result = reconcile(*a, **kw)
        t.server._sessions['runtime']['auth_user_id'] = 'different-principal'
        return result
    monkeypatch.setattr(t.e.domain, 'reconcile', changed)
    out = t.invoke(tool)
    assert out.get('reason', out.get('refusal')) == 'repair_access_denied'
    assert not t.calls
