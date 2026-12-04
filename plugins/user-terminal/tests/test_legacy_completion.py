"""Real-core trusted legacy ingress and authenticated adoption boundaries.

No viewer prompt is submitted, no legacy injector is called, and no model is run.
The native actor below models core's authenticated adoption prerequisite, not an
identity a plugin is allowed to manufacture in production.
"""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable
from test_closed_asks import ut
from cp_fixture import cp_service, cp_home


@pytest.fixture
def legacy_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    monkeypatch.setattr(ut, 'max_wait_minutes', lambda: 120)
    monkeypatch.setattr(ut, 'reattach_grace_minutes', lambda: 10)
    return tmp_path


async def make_owner(home, monkeypatch, surface='tui'):
    from gateway import run
    from persistence_assembly import store_location
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    from hermes_cli import plugins

    monkeypatch.setattr(run, '_load_gateway_config', lambda: {'platform_toolsets': {'tui': [], 'cli': []}})
    store = SessionStore(home / 'sessions', GatewayConfig())
    assert str(store_location(store.persistence.scope)).startswith(str(home))
    runner = SimpleNamespace(session_store=store, _session_db=store.persistence, persistence=store.persistence, adapters={}, _draining=False,
        _running=True, _gateway_loop=asyncio.get_running_loop(), _cached_agent_for=lambda route: None)
    runner._adapter_for_source = lambda source: runner.adapters.get(source.platform)
    authority = await initialize_session_authority(runner, profile_id=str(home), instance_id='fixture')
    monkeypatch.setattr(authority, '_schedule_admitted', lambda *args: None)
    @asynccontextmanager
    async def scope(source, home=None):
        assert home.resolve() == legacy_home_path.resolve()
        yield
    legacy_home_path = home
    runner._plugin_injection_scope = scope
    monkeypatch.setattr(plugins, '_published_gateway_message_injector', (runner, None))
    sid = '20260101_120000_abcdef'
    from persistence.conversation.sessions import NewSession
    from persistence.conversation.messages import NewMessage
    authority.persistence.sessions.create(NewSession(session_id=sid, source=surface, model='saved-model', cwd=str(home)))
    authority.persistence.messages.append(sid, NewMessage(role='user', content='original request'))
    authority.persistence.messages.append(sid, NewMessage(role='assistant', content='original response'))
    return store, authority, sid


def native_actor(authority):
    from gateway.session_contract import SessionActor
    from gateway.session_local_migration import bind_native_transport
    actor = SessionActor('uid:1000', authority.profile_id,
                      frozenset({'session:read', 'session:create'}), 'fixture-native')
    bind_native_transport(authority, actor, {'provider': 'local', 'profile_id': authority.profile_id,
                                            'instance_id': authority.instance_id})
    return actor


@pytest.mark.parametrize('surface', ['tui', 'cli'])
def test_previously_adopted_legacy_completion_is_durable_and_cold_restorable(legacy_home, monkeypatch, surface):
    async def scenario():
        from gateway.session_local_migration import resolve_local_target, unbind_native_transport
        from typed_storage import list_session_admissions
        store, authority, sid = await make_owner(legacy_home, monkeypatch, surface)
        try:
            actor = native_actor(authority)
            ref = resolve_local_target(authority, actor, sid)
            assert ref.session_id == sid  # adoption retains historical FIFO identity
            unbind_native_transport(authority, actor)  # delivery needs no connected viewer
            authority.sessions.clear()
            job = ut.create_job('true', 'legacy fixture', str(legacy_home),
                                owner={'kind': 'session', 'session_id': sid})
            (job / 'output.log').write_text('legacy result')
            ut._take_final(job, {'status': 'ran', 'exit_code': 0})
            await asyncio.to_thread(ut.sweep_jobs)
            receipt = json.loads((job / 'completion-receipt.json').read_text())
            assert receipt['status'] == 'admitted'
            rows = list_session_admissions(authority.persistence, session_id=sid, pending_only=False)
            assert len(rows) == 1
            assert rows[0]['principal_id'].startswith('automation:')
            assert rows[0]['payload']['local_automation_v1']
            assert rows[0]['payload']['text'].endswith('legacy result')
            assert rows[0]['request_id'] == json.dumps(['user-terminal', job.name, 'final'], separators=(',', ':'))
            (job / 'completion-receipt.json').unlink()
            authority.sessions.clear()
            await asyncio.to_thread(ut.sweep_jobs)
            assert json.loads((job / 'completion-receipt.json').read_text()) == receipt
            assert len(list_session_admissions(authority.persistence, session_id=sid, pending_only=False)) == 1
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


@pytest.mark.parametrize('surface', ['tui', 'cli'])
@pytest.mark.parametrize('reconnect', [False, True])
@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('entry', ['sweep', 'watch_once'])
def test_unadopted_legacy_queues_trusted_notice(cp_home, cp_service, monkeypatch, surface, reconnect, active, entry):
    """CP ownership, not a local lease/viewer, authorizes durable machine results."""
    import uuid
    from hermes_cli import plugins
    from hermes_cli.active_sessions import try_acquire_active_session, release_active_session
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope

    monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    sid = 'ut-inline-' + uuid.uuid4().hex
    lease = None
    deliveries = []
    journal = cp_home / 'inline-journal.json'
    with open_persistence(profile_scope(home=cp_home)) as store:
        store.sessions.create(NewSession(session_id=sid, source=surface))
        original = store.sessions.get(sid)
        messages = cp_service.sql('select count(*) from messages')
        epochs = cp_service.sql('select count(*) from runtime_epochs')
        try:
            if active:
                lease, refusal = try_acquire_active_session(session_id=sid, surface=surface,
                    registry_home=cp_home, config={})
                assert lease is not None, refusal
            job = legacy_job(cp_home, sid)
            # A local viewer/lease and history alone must NEVER manufacture ownership.
            ut.sweep_jobs()
            assert not (job / 'completion-receipt.json').exists()
            pending = json.loads((job / 'completion-pending.json').read_text())
            assert pending['reason'] == 'store_inline_owner_missing_or_expired'
            assert pending['kind'] == 'blocked'
            assert store.completions.get_owner(session_id=sid) is None
            assert store.sessions.get(sid) == original
            payload = json.loads((job / 'completion-payload.json').read_text())
            assert store.completions.get(producer_id=payload['identity']) is None
            expire_backoff(job)
            with InlineCompletionConsumer(store, session_id=sid, deliver=deliveries.append,
                                           journal=journal) as consumer:
                consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
                owner = store.completions.get_owner(session_id=sid)
                if entry == 'watch_once':
                    ut.watch_once(job, {})
                else:
                    ut.sweep_jobs()
                receipt = json.loads((job / 'completion-receipt.json').read_text())
                assert receipt['status'] == 'admitted'
                observed = store.completions.get(producer_id=payload['identity'])
                assert observed.state == 'queued'
                assert observed.receipt.receipt_id == receipt['admission_id']
                assert observed.receipt.session_id == sid
                assert store.completions.get_owner(session_id=sid) == owner
                assert not deliveries  # sweep/watchdog is not a runtime turn executor
                # Lost local acknowledgment recovers the exact CP receipt, not a new admission.
                (job / 'completion-receipt.json').unlink()
                (job / 'output.log').write_text('changed after admission')
                ut.sweep_jobs()
                assert json.loads((job / 'completion-receipt.json').read_text()) == receipt
                if not reconnect:
                    assert consumer.poll() == 1
                    assert consumer.poll() == 0
            if reconnect:
                with InlineCompletionConsumer(store, session_id=sid, deliver=deliveries.append,
                                               journal=journal) as recovered:
                    assert recovered.poll() == 1
                    assert recovered.poll() == 0
            assert len(deliveries) == 1
            assert deliveries[0].payload == payload
            assert deliveries[0].receipt.receipt_id == receipt['admission_id']
            assert store.completions.get(producer_id=payload['identity']).state == 'acked'
            assert cp_service.sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '1'
            assert cp_service.sql('select count(*) from messages') == messages
            assert cp_service.sql('select count(*) from runtime_epochs') == epochs
            assert store.sessions.get(sid) == original
            assert not (cp_home / 'state.db').exists()
            assert not (job / 'opened').exists()
        finally:
            if lease is not None:
                release_active_session(lease)


@pytest.mark.parametrize('surface', ['tui', 'cli'])
@pytest.mark.parametrize('published', [False, True])
@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('entry', ['sweep', 'watch_once'])
def test_sqlite_inline_is_unsupported_without_manufactured_authority(legacy_home, monkeypatch, surface, published, active, entry):
    """Retain the old matrix as negative SQLite controls, not CP equivalence."""
    async def scenario():
        from hermes_cli import plugins
        from hermes_cli.active_sessions import try_acquire_active_session, release_active_session
        from typed_storage import list_session_admissions
        from persistence import CapabilityUnsupported
        store, authority, sid = await make_owner(legacy_home, monkeypatch, surface)
        lease = None
        try:
            if not published:
                monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
            if active:
                lease, refusal = try_acquire_active_session(session_id=sid, surface=surface,
                    registry_home=legacy_home, config={})
                assert lease is not None, refusal
            original = authority.persistence.sessions.get(sid)
            with pytest.raises(CapabilityUnsupported):
                authority.persistence.completions.capabilities()
            job = legacy_job(legacy_home, sid)
            if entry == 'watch_once':
                await asyncio.to_thread(ut.watch_once, job, {})
            else:
                await asyncio.to_thread(ut.sweep_jobs)
            assert not (job / 'completion-receipt.json').exists()
            pending = json.loads((job / 'completion-pending.json').read_text())
            assert pending['reason'] == 'producer_ingress_unavailable'
            assert pending['kind'] == 'blocked'
            assert authority.persistence.sessions.get(sid) == original
            assert list_session_admissions(authority.persistence, session_id=sid, pending_only=False) == []
            assert not (job / 'opened').exists()
        finally:
            if lease is not None:
                release_active_session(lease)
            store.close_all_db_handles()
    asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['before_commit', 'lost_readback', 'conflicting_readback'])
def test_cp_inline_retry_keeps_frozen_payload_and_one_server_receipt(cp_home, cp_service, monkeypatch, failure):
    import uuid
    from dataclasses import replace
    from hermes_cli import plugins
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence.aurora._completions import AuroraCompletions
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope
    monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    sid = 'ut-retry-' + uuid.uuid4().hex
    with open_persistence(profile_scope(home=cp_home)) as store:
        store.sessions.create(NewSession(session_id=sid, source='cli'))
        delivered = []
        before_messages = cp_service.sql('select count(*) from messages')
        before_epochs = cp_service.sql('select count(*) from runtime_epochs')
        with InlineCompletionConsumer(store, session_id=sid, deliver=delivered.append,
                                       journal=cp_home / 'journal') as consumer:
            consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
            job = legacy_job(cp_home, sid)
            real_get = AuroraCompletions.get
            def unavailable(*args, **kwargs):
                raise TimeoutError('injected unavailable completion transport')
            def conflict(*args, **kwargs):
                status = real_get(*args, **kwargs)
                return replace(status, receipt=replace(status.receipt, payload_digest='0' * 64))
            with monkeypatch.context() as patcher:
                if failure == 'before_commit':
                    patcher.setattr(AuroraCompletions, 'admit', unavailable)
                elif failure == 'lost_readback':
                    patcher.setattr(AuroraCompletions, 'get', unavailable)
                else:
                    patcher.setattr(AuroraCompletions, 'get', conflict)
                ut.sweep_jobs()
            assert not (job / 'completion-receipt.json').exists()
            assert not delivered
            pending = json.loads((job / 'completion-pending.json').read_text())
            assert pending['kind'] in ('transient', 'blocked')
            payload = json.loads((job / 'completion-payload.json').read_text())
            observed = store.completions.get(producer_id=payload['identity'])
            assert (observed is None) == (failure == 'before_commit')
            (job / 'output.log').write_text('must not replace frozen payload')
            expire_backoff(job)
            ut.sweep_jobs()
            receipt = json.loads((job / 'completion-receipt.json').read_text())
            assert receipt['status'] == 'admitted'
            if observed is not None:
                assert receipt['admission_id'] == observed.receipt.receipt_id
            assert not delivered
            assert consumer.poll() == 1
            assert consumer.poll() == 0
            assert len(delivered) == 1 and delivered[0].payload == payload
            assert cp_service.sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '1'
            assert cp_service.sql('select count(*) from messages') == before_messages
            assert cp_service.sql('select count(*) from runtime_epochs') == before_epochs


def legacy_job(home, sid):
    job = ut.create_job('true', 'legacy fixture', str(home),
                        owner={'kind': 'session', 'session_id': sid})
    (job / 'output.log').write_text('legacy result')
    ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    return job


def expire_backoff(job):
    path = job / 'completion-pending.json'
    state = json.loads(path.read_text())
    state['next_at'] = 0
    path.write_text(json.dumps(state))


@pytest.mark.parametrize('failure', ['lost_reply', 'retry'])
def test_legacy_retry_recovers_one_frozen_core_notice(legacy_home, monkeypatch, failure):
    async def scenario():
        from hermes_cli import plugins
        from gateway.session_local_migration import resolve_local_target
        from typed_storage import list_session_admissions
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        resolve_local_target(authority, native_actor(authority), sid)
        real = authority.admit_automation
        calls = []
        async def flaky(*args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                if failure == 'retry':
                    raise TimeoutError('retry before commit')
                await real(*args, **kwargs)
                raise TimeoutError('reply lost after commit')
            return await real(*args, **kwargs)
        monkeypatch.setattr(authority, 'admit_automation', flaky)
        try:
            job = legacy_job(legacy_home, sid)
            await asyncio.to_thread(ut.sweep_jobs)
            assert not (job / 'completion-receipt.json').exists()
            pending = json.loads((job / 'completion-pending.json').read_text())
            assert pending['kind'] == 'transient'
            assert len(list_session_admissions(authority.persistence, session_id=sid, pending_only=False)) == (failure == 'lost_reply')
            await asyncio.to_thread(ut.sweep_jobs)
            assert len(calls) == 1
            (job / 'output.log').write_text('changed after first attempt')
            expire_backoff(job)
            await asyncio.to_thread(ut.sweep_jobs)
            assert json.loads((job / 'completion-receipt.json').read_text())['status'] == 'admitted'
            rows = list_session_admissions(authority.persistence, session_id=sid, pending_only=False)
            assert len(rows) == 1 and rows[0]['payload']['text'].endswith('legacy result')
            assert not (job / 'completion-pending.json').exists()
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


def test_missing_legacy_without_gateway_is_terminal(legacy_home, monkeypatch):
    async def scenario():
        from hermes_cli import plugins
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
        try:
            job = legacy_job(legacy_home, 'missing-session')
            await asyncio.to_thread(ut.sweep_jobs)
            receipt = json.loads((job / 'completion-receipt.json').read_text())
            assert receipt['status'] == 'missing'
            assert authority.persistence.admissions.list(session_id=sid, pending_only=False) == []
            await asyncio.to_thread(ut.sweep_jobs)
            assert json.loads((job / 'completion-receipt.json').read_text()) == receipt
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())



@pytest.mark.parametrize('fault', ['missing_api', 'readback_retry', 'payload_mismatch'])
def test_legacy_admission_fails_closed_until_recovered(legacy_home, monkeypatch, fault):
    async def scenario():
        import sys
        from dataclasses import replace
        from gateway.session_local_migration import resolve_local_target
        from typed_storage import list_session_admissions
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        resolve_local_target(authority, native_actor(authority), sid)
        comp = ut._completion_module()
        try:
            job = legacy_job(legacy_home, sid)
            real_read = comp._admitted_row
            calls = []
            def flaky_read(*args):
                calls.append(args)
                row = real_read(*args)
                if row is not None:
                    if fault == 'readback_retry':
                        raise TimeoutError('readback not available')
                    return replace(row, payload={**row.payload, 'text': 'wrong payload'})
                return row
            with monkeypatch.context() as patcher:
                if fault == 'missing_api':
                    async def unavailable(*args):
                        raise comp.Unavailable('producer_ingress_unavailable')
                    patcher.setattr(authority, 'admit_automation', unavailable)
                else:
                    patcher.setattr(comp, '_admitted_row', flaky_read)
                await asyncio.to_thread(ut.sweep_jobs)
            assert not (job / 'completion-receipt.json').exists()
            state = json.loads((job / 'completion-pending.json').read_text())
            assert state['reason'] == {'missing_api': 'producer_ingress_unavailable',
                'readback_retry': 'admission_timeout',
                'payload_mismatch': 'admission_payload_mismatch'}[fault]
            expire_backoff(job)
            await asyncio.to_thread(ut.sweep_jobs)
            assert json.loads((job / 'completion-receipt.json').read_text())['status'] == 'admitted'
            assert len(list_session_admissions(authority.persistence, session_id=sid, pending_only=False)) == 1

        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


def test_queued_legacy_reroutes_same_identity_after_adoption(legacy_home, monkeypatch):
    async def scenario():
        from gateway.session_local_migration import resolve_local_target
        from hermes_cli import plugins
        from typed_storage import list_session_admissions
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        try:
            job = legacy_job(legacy_home, sid)
            await asyncio.to_thread(ut.sweep_jobs)
            payload = json.loads((job / 'completion-payload.json').read_text())
            assert not (job / 'completion-receipt.json').exists()  # unsupported inline stays pending
            expire_backoff(job)
            resolve_local_target(authority, native_actor(authority), sid)
            with monkeypatch.context() as patcher:
                patcher.setattr(plugins, '_published_gateway_message_injector', None)
                await asyncio.to_thread(ut.sweep_jobs)
            assert not (job / 'completion-receipt.json').exists()
            assert list_session_admissions(authority.persistence, session_id=sid, pending_only=False) == []
            assert json.loads((job / 'completion-pending.json').read_text())['reason'] == 'gateway owner unavailable'
            expire_backoff(job)
            await asyncio.to_thread(ut.sweep_jobs)
            receipt = json.loads((job / 'completion-receipt.json').read_text())
            assert receipt['status'] == 'admitted'
            rows = list_session_admissions(authority.persistence, session_id=sid, pending_only=False)
            assert len(rows) == 1 and rows[0]['request_id'] == payload['identity']
            assert rows[0]['payload']['text'] == payload['text']
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


def test_existing_adoption_requires_authenticated_transport_and_refuses_live_inline_owner(legacy_home, monkeypatch):
    async def scenario():
        from gateway.session_contract import SessionActor
        from gateway.session_local_migration import resolve_local_target
        from hermes_cli.active_sessions import try_acquire_active_session, release_active_session
        from persistence import AuthorityRefusal as RuntimeStoreError
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        lease = None
        try:
            original = authority.persistence.sessions.get(sid)
            producer = SessionActor('automation:terminal', authority.profile_id,
                                 frozenset({'session:read', 'session:create'}), 'producer')
            with pytest.raises(RuntimeStoreError, match='not_found'):
                resolve_local_target(authority, producer, sid)
            actor = native_actor(authority)
            lease, refusal = try_acquire_active_session(session_id=sid, surface='tui',
                                                       registry_home=legacy_home, config={})
            assert lease is not None, refusal
            with pytest.raises(RuntimeStoreError, match='runtime_coordination_required'):
                resolve_local_target(authority, actor, sid)
            assert authority.persistence.sessions.get(sid) == original
            release_active_session(lease)
            lease = None
            assert resolve_local_target(authority, actor, sid).session_id == sid
        finally:
            if lease is not None:
                release_active_session(lease)
            store.close_all_db_handles()
    asyncio.run(scenario())