"""Real gateway FIFO, isolated stores; only model scheduling is suppressed."""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable
from test_closed_asks import ut
from cp_fixture import cp_home, cp_service


@pytest.mark.parametrize('surface', ['cli', 'gui'])
@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('final', ['ran', 'declined', 'failed', 'withdrawn', 'abandoned'])
def test_session_completion_commits_once_after_tool_turn(cp_home, monkeypatch, surface, final, compressed):
    tmp_path = cp_home
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    monkeypatch.setattr(ut, 'max_wait_minutes', lambda: 120)
    monkeypatch.setattr(ut, 'reattach_grace_minutes', lambda: 10)
    asyncio.run(scenario(tmp_path, monkeypatch, surface, final, compressed))


async def scenario(tmp_path, monkeypatch, surface, final, compressed):
    from gateway import run
    from persistence_assembly import store_location
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    from gateway.session_controls import AuthorityConnection
    from gateway.session_local import create_local_session
    from hermes_cli import plugins
    from hermes_constants import get_hermes_home
    from typed_storage import list_session_admissions

    monkeypatch.setattr(run, '_load_gateway_config', lambda: {'platform_toolsets': {'cli': []}})
    # Real owner policy/profile checks are part of the public routed API.
    runner = run.GatewayRunner(GatewayConfig())
    store = runner.session_store
    assert store_location(store.persistence.scope) is None
    assert store.persistence.scope.profile_dir == tmp_path
    runner._running = True
    runner._gateway_loop = asyncio.get_running_loop()
    authority = await initialize_session_authority(runner, profile_id=str(get_hermes_home()), instance_id='owner')
    monkeypatch.setattr(authority, '_schedule_admitted', lambda *args: None)
    @asynccontextmanager
    async def scope(source, home=None):
        assert home.resolve() == tmp_path.resolve()
        yield
    runner._plugin_injection_scope = scope
    monkeypatch.setattr(plugins, '_published_gateway_message_injector', (runner, None))
    from hermes_cli import plugin_completions as api
    calls = []
    for name in ('read_routed_completion', 'admit_routed_completion'):
        real = getattr(api, name)
        def observed(*, _real=real, _name=name, **kwargs):
            calls.append((_name, dict(kwargs)))
            return _real(**kwargs)
        monkeypatch.setattr(api, name, observed)
    viewer = AuthorityConnection(authority, object(), {'user_id': 'human', 'profile_id': authority.profile_id})
    ref = create_local_session(authority, viewer.actor, {'request_id': 'create', 'source': surface,
        'cwd': str(tmp_path), 'model': 'm', 'toolsets': []})
    owner_sid = ref.session_id
    if compressed:
        from tests.gateway.test_local_resume_compression_child import _compress
        from uuid import uuid4
        child = 'compressed-' + uuid4().hex
        live = authority.sessions[ref.session_id]
        store._record_gateway_session_peer(ref.session_id, live.route, live.source)
        _compress(authority.persistence, ref.session_id, child, authority.persistence.sessions.get(ref.session_id).source)
        store._record_gateway_session_peer(child, live.route, live.source)
        # Simulate the production turn's route advancing with its physical transcript.
        from gateway.session_detached import route_entry
        route_entry(authority, live.route).session_id = child
        owner_sid = child
    job = ut.create_job('true', 'fixture', str(tmp_path), owner={'kind': 'session', 'session_id': owner_sid})
    (job / 'output.log').write_text('x' * 50000 + 'RESULT-END')
    ut._take_final(job, {'status': final, 'exit_code': 0 if final == 'ran' else None})
    try:
        # Cold session after the caller has gone; preserve durable owner policy.
        authority.sessions.pop(ref.session_id)
        for _ in range(2):
            await asyncio.to_thread(ut.sweep_jobs)
        receipt = json.loads((job / 'completion-receipt.json').read_text())
        assert receipt['status'] == 'admitted'
        rows = list_session_admissions(authority.persistence, session_id=ref.session_id, pending_only=False)
        assert len(rows) == 1
        text = rows[0]['payload']['text']
        assert job.name in text and f'status: {final}' in text and 'exit_code:' in text
        assert text.endswith('RESULT-END') and len(text) < 6500
        assert rows[0]['principal_id'].startswith('automation:')
        # Lost receipt / restarted producer must read back the same admission.
        (job / 'completion-receipt.json').unlink()
        (job / 'output.log').write_text('late mutation must not change payload')
        # Durable public readback succeeds without a published execution owner.
        with monkeypatch.context() as offline:
            offline.setattr(plugins, '_published_gateway_message_injector', None)
            await asyncio.to_thread(ut.sweep_jobs)
        assert len(list_session_admissions(authority.persistence, session_id=ref.session_id, pending_only=False)) == 1
        assert json.loads((job / 'completion-receipt.json').read_text()) == receipt
        payload = json.loads((job / 'completion-payload.json').read_text())
        assert {name for name, _ in calls} == {'read_routed_completion', 'admit_routed_completion'}
        for _, kwargs in calls:
            assert kwargs['home'] == tmp_path
            assert kwargs['session_id'] == owner_sid
            assert kwargs['producer_id'] == payload['identity']
            assert kwargs['text'] == payload['text']
        assert sum(name == 'admit_routed_completion' for name, _ in calls) == 1
        # Same identity with a changed outbox is a real owner readback refusal,
        # never another admission or a successful empty/missing observation.
        (job / 'completion-receipt.json').unlink()
        changed = {**payload, 'text': payload['text'] + 'changed'}
        (job / 'completion-payload.json').write_text(json.dumps(changed))
        await asyncio.to_thread(ut.sweep_jobs)
        assert not (job / 'completion-receipt.json').exists()
        pending = json.loads((job / 'completion-pending.json').read_text())
        assert (pending['kind'], pending['reason']) == ('blocked', 'admission_payload_mismatch')
        assert len(list_session_admissions(authority.persistence, session_id=ref.session_id, pending_only=False)) == 1
        (job / 'completion-payload.json').write_text(json.dumps(payload))
        pending['next_at'] = 0
        (job / 'completion-pending.json').write_text(json.dumps(pending))
        await asyncio.to_thread(ut.sweep_jobs)
        assert json.loads((job / 'completion-receipt.json').read_text()) == receipt
        missing = ut.create_job('true', 'missing fixture', str(tmp_path),
                                owner={'kind': 'session', 'session_id': 'missing-session'})
        ut._take_final(missing, {'status': 'ran', 'exit_code': 0})
        await asyncio.to_thread(ut.sweep_jobs)
        assert json.loads((missing / 'completion-receipt.json').read_text())['status'] == 'missing'
    finally:
        store.close_all_db_handles()