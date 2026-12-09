"""Current-core custody controls; real handles, gateway admission and durable rows."""
import asyncio
import json
import pytest
from test_closed_asks import ut
from test_legacy_completion import (make_owner, native_actor, legacy_job, expire_backoff)

from cp_fixture import cp_home, cp_service

pytestmark = pytest.mark.requires_core


def test_exact_receipt_survives_cold_unpublished_gateway_and_rejects_payload_rewrite(cp_home, monkeypatch):
    legacy_home = cp_home
    async def scenario():
        from gateway.session_local_migration import resolve_local_target
        from hermes_cli import plugins
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        try:
            resolve_local_target(authority, native_actor(authority), sid)
            job = legacy_job(legacy_home, sid)
            await asyncio.to_thread(ut.sweep_jobs)
            receipt_path = job / 'completion-receipt.json'
            receipt = json.loads(receipt_path.read_text())
            rows = authority.persistence.admissions.list(session_id=sid, pending_only=False)
            assert len(rows) == 1 and rows[0].status == 'queued'
            receipt_path.unlink()
            authority.sessions.clear()
            monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
            await asyncio.to_thread(ut.sweep_jobs)
            assert json.loads(receipt_path.read_text()) == receipt
            receipt_path.unlink()
            outbox = job / 'completion-payload.json'
            payload = json.loads(outbox.read_text())
            payload['text'] = 'rewritten payload under the same identity'
            outbox.write_text(json.dumps(payload))
            await asyncio.to_thread(ut.sweep_jobs)
            assert not receipt_path.exists()
            assert json.loads((job / 'completion-pending.json').read_text())['reason'] == 'admission_payload_mismatch'
            assert authority.persistence.admissions.list(session_id=sid, pending_only=False) == rows
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


def test_real_gateway_drain_gate_leaves_no_admission_then_retry_commits_once(cp_home, monkeypatch):
    legacy_home = cp_home
    async def scenario():
        from gateway.session_local_migration import resolve_local_target
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        try:
            resolve_local_target(authority, native_actor(authority), sid)
            job = legacy_job(legacy_home, sid)
            authority.runner._draining = True
            await asyncio.to_thread(ut.sweep_jobs)
            assert not (job / 'completion-receipt.json').exists()
            pending = json.loads((job / 'completion-pending.json').read_text())
            assert (pending['kind'], pending['reason']) == ('transient', 'store_runtime_draining')
            assert authority.persistence.admissions.list(session_id=sid, pending_only=False) == []
            authority.runner._draining = False
            expire_backoff(job)
            await asyncio.to_thread(ut.sweep_jobs)
            rows = authority.persistence.admissions.list(session_id=sid, pending_only=False)
            assert len(rows) == 1 and rows[0].status == 'queued'
            assert rows[0].payload['text'].endswith('legacy result')
            assert json.loads((job / 'completion-receipt.json').read_text())['admission_id'] == rows[0].admission_id
        finally:
            store.close_all_db_handles()
    asyncio.run(scenario())


def test_foreign_profile_same_session_id_never_receives_completion(cp_home, monkeypatch):
    legacy_home = cp_home
    async def scenario():
        from gateway.session_local_migration import resolve_local_target
        from persistence_assembly import open_persistence, profile_scope
        from persistence.conversation.sessions import NewSession
        store, authority, sid = await make_owner(legacy_home, monkeypatch)
        foreign = legacy_home / 'profiles' / 'other'
        foreign.mkdir(parents=True)
        with open_persistence(profile_scope(home=foreign), physical=True) as other:
            other.sessions.create(NewSession(session_id=sid, source='tui'))
            try:
                resolve_local_target(authority, native_actor(authority), sid)
                job = legacy_job(legacy_home, sid)
                # The job's explicit home selects another real store containing the same id.
                comp = ut._completion_module()
                status = json.loads((job / 'status.json').read_text())
                from persistence import AuthorityRefusal
                with pytest.raises(AuthorityRefusal, match='store_inline_owner_missing_or_expired'):
                    await asyncio.to_thread(comp.deliver, job, status, {'kind': 'session', 'session_id': sid}, foreign, ut.clean_output)
                assert not (job / 'completion-receipt.json').exists()
                assert other.admissions.list(session_id=sid, pending_only=False) == []
                assert authority.persistence.admissions.list(session_id=sid, pending_only=False) == []
            finally:
                store.close_all_db_handles()
    asyncio.run(scenario())
