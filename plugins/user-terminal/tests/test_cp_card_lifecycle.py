"""Real public core -> authenticated CP -> disposable PG card lifetime proofs.

No window, command, worker execution, or hold release is performed. SQL only
seeds/corrupts isolated test records; authority always uses the public repository.
"""
import importlib.util
import json
import os
from pathlib import Path
import time
import uuid

import pytest
from cp_fixture import cp_home, cp_service

pytestmark = pytest.mark.requires_core
spec = importlib.util.spec_from_file_location('ut_cp_lifetime', Path(__file__).resolve().parents[1] / '__init__.py')
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)


@pytest.fixture
def live(cp_home, cp_service, monkeypatch):
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope
    sid = 'ut-live-' + uuid.uuid4().hex
    with open_persistence(profile_scope(home=cp_home)) as store:
        store.sessions.create(NewSession(session_id=sid, source='cli'))
    card, run, token = 'ut-card-' + uuid.uuid4().hex, str(uuid.uuid4()), str(uuid.uuid4())
    cp_service.sql(f"""INSERT INTO cards(id,title,lane,status,version,current_run_id,lease_token,lease_owner,lease_expires_at,owning_session_id)
      VALUES ('{card}','Lifecycle proof','default','running',10,'{run}','{token}','test-worker',now()+interval '1 hour','{sid}');
      INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at)
      VALUES ('{run}','{card}','test-worker','{token}','running','{sid}',now()+interval '1 hour',now()+interval '1 hour',now()-interval '1 minute');""")
    monkeypatch.setenv('HERMES_KANBAN_TASK', card)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_CARD_ID', card)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', run)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', token)
    monkeypatch.setenv('HERMES_SESSION_ID', sid)
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    # Test process is the embedding caller, not a descendant runner.
    owner = ut.job_owner(sid)
    job = ut.create_job('true', 'staged only, never executed', str(cp_home), owner=owner)
    return cp_home, cp_service, job, sid, card, run, token


def test_scoped_snapshot_and_authenticated_attachment_without_execution(live):
    home, service, job, sid, card, run, token = live
    meta, owner = ut._job_meta_owner(job)
    assert owner['board_backend'] == 'cp' and meta['board_db'] is None
    lifecycle = ut._card_lifecycle_module()
    before = service.sql(f"select row_to_json(r) from card_runs r where id='{run}'")
    snap = lifecycle.capture(owner, home)
    assert snap.runs_complete and snap.events_complete and snap.session_id == sid
    assert all('lease_token' not in row for row in snap.runs)
    assert ut._board_check(owner, meta['created']) is None
    assert ut.attach_job(job, sid)['attached']
    assert ut.attach_job(job, sid)['attached']
    record = ut.read_attachment(job, owner)
    assert record['run_id'] == run and record['store_id'] == owner['store_id']
    assert service.sql(f"select row_to_json(r) from card_runs r where id='{run}'") == before
    assert token not in (job / 'attachment.json').read_text()
    assert token not in (job / 'meta.json').read_text()
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '1'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


@pytest.mark.parametrize('fault', ['token', 'expired_run', 'expired_card', 'runtime', 'session', 'card', 'run'])
def test_attachment_fences_keep_local_and_remote_unmodified(live, monkeypatch, fault):
    home, service, job, sid, card, run, token = live
    if fault == 'token':
        monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', str(uuid.uuid4()))
    elif fault in ('expired_run', 'runtime'):
        field = 'lease_expires_at' if fault == 'expired_run' else 'max_runtime_at'
        service.sql(f"update card_runs set {field}=now()-interval '1 second' where id='{run}'")
    elif fault == 'expired_card':
        service.sql(f"update cards set lease_expires_at=now()-interval '1 second' where id='{card}'")
    elif fault == 'session':
        monkeypatch.setenv('HERMES_SESSION_ID', 'foreign')
        sid = 'foreign'
    elif fault == 'card':
        monkeypatch.setenv('HERMES_KANBAN_TASK', 'foreign')
        monkeypatch.setenv('HERMES_CONTROL_PLANE_CARD_ID', 'foreign')
    else:
        monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', str(uuid.uuid4()))
    before = service.sql(f"select row_to_json(r) from card_runs r where id='{run}'")
    assert not ut.attach_job(job, sid)['attached']
    assert not (job / 'attachment.json').exists()
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '0'
    assert service.sql(f"select row_to_json(r) from card_runs r where id='{run}'") == before


@pytest.mark.parametrize('field', ['store_id', 'session_id', 'profile_home', 'profile_name'])
def test_scope_change_refuses_complete_snapshot_not_empty(live, field):
    home, service, job, sid, card, run, token = live
    meta, owner = ut._job_meta_owner(job)
    changed = {**owner, field: str(uuid.uuid4())}
    with pytest.raises(Exception):
        ut._card_lifecycle_module().capture(changed, home)
    assert not (job / 'opened').exists()


def test_lost_local_attachment_write_replays_exact_server_binding(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    comp = ut._completion_module()
    real = comp.save
    def lose(path, value):
        if path.name == 'attachment.json':
            raise OSError('injected local write loss')
        return real(path, value)
    monkeypatch.setattr(comp, 'save', lose)
    monkeypatch.setattr(ut, '_completion_module', lambda: comp)
    assert not ut.attach_job(job, sid)['attached']
    assert not (job / 'attachment.json').exists()
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '1'
    monkeypatch.setattr(comp, 'save', real)
    assert ut.attach_job(job, sid)['attached']
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '1'


def test_pending_job_transfers_current_lease_preserving_immutable_origin(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    before = (job / 'attachment.json').read_bytes()
    later, later_token = str(uuid.uuid4()), str(uuid.uuid4())
    service.sql(f"""update card_runs set status='failed',outcome='failed',ended_at=now() where id='{run}';
        insert into card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at)
        values ('{later}','{card}','test-worker','{later_token}','running','{sid}',now()+interval '1 hour',now()+interval '1 hour',now());
        update cards set current_run_id='{later}',lease_token='{later_token}' where id='{card}';""")
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', later)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', later_token)
    assert ut.attach_job(job, sid)['attached']
    after = json.loads((job / 'attachment.json').read_text())
    original = json.loads(before)
    assert after['lease']['origin'] == original['lease']['origin']
    assert after['run_id'] == later and after['lease']['current']['run_id'] == later
    assert after['lease']['attachment_id'] != original['lease']['attachment_id']
    assert service.sql(f"select run_id from current_run_terminal_attachments where job_id='{job.name}'") == run
    assert service.sql(f"select count(*) from current_run_terminal_leases where job_id='{job.name}'") == '2'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


@pytest.mark.parametrize('status', ['done', 'archived', 'cancelled'])
def test_complete_snapshot_terminal_card_withdrawal_reason(live, status):
    home, service, job, sid, card, run, token = live
    service.sql(f"update cards set status='{status}' where id='{card}'")
    meta, owner = ut._job_meta_owner(job)
    assert ut._board_check(owner, meta['created']) == f'card {card} is {status}'


def test_later_uuid_run_uses_earliest_start_grace_not_uuid_order(live):
    home, service, job, sid, card, run, token = live
    later = str(uuid.uuid4())
    service.sql(f"""insert into card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at)
        values ('{later}','{card}','test-worker','{uuid.uuid4()}','running','{sid}',now()+interval '1 hour',now()+interval '1 hour',now());""")
    meta, owner = ut._job_meta_owner(job)
    assert ut._board_check(owner, meta['created'], now=time.time()) is None
    why = ut._board_check(owner, meta['created'], now=time.time()+601)
    assert later in why and '10 min grace' in why
    assert ut._board_check(owner, meta['created'], now=time.time()+601) == why


def test_missing_acknowledged_run_refuses_instead_of_healthy_empty(live):
    home, service, job, sid, card, run, token = live
    meta, owner = ut._job_meta_owner(job)
    owner = {**owner, 'run_id': str(uuid.uuid4())}
    with pytest.raises(PermissionError, match='originating run/session missing'):
        ut._card_lifecycle_module().capture(owner, home)
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut._board_check(owner, meta['created'])


def test_lifecycle_to_real_structural_ask_explicit_enrollment_and_result(live, monkeypatch):
    from urllib.request import Request, urlopen
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    request = Request(service.url + f'/v1/cards/{card}/holds', method='POST',
        headers={'Authorization': 'Bearer ' + service.token, 'Content-Type': 'application/json'},
        data=json.dumps({'kind': 'human_physical_step', 'clear_authority': 'human',
            'expected_run_id': run, 'lease_token': token, 'session_id': sid,
            'ask': {'ask_kind': 'user_terminal', 'question': 'Complete staged terminal job ' + job.name,
                    'situation': 'Test only', 'why_human': 'Needs interactive terminal',
                    'tried': 'Nothing executed', 'context': {'job_id': job.name}}}).encode())
    with urlopen(request, timeout=10) as response:
        hold = json.load(response)
    meta, owner = ut._job_meta_owner(job)
    cut = ut._card_lifecycle_module().capture(owner, home)
    assert cut.card['status'] == 'blocked' and cut.card['current_run_id'] is None
    assert len([r for r in cut.runs if r['id'] == run and r['ended_at']]) == 1
    assert any(a['id'] == hold['ask_id'] and a['ask_kind'] == 'user_terminal' for a in cut.asks)
    enrollment = dict(card_id=card, job_id=job.name, hold_id=hold['hold']['id'],
        originating_run_id=run, expected_card_version=cut.revision, expected_current_run_id=None)
    # Host explicitly attaches the returned hold. No prose/old-job inference.
    for key in ('HERMES_KANBAN_TASK', 'HERMES_CONTROL_PLANE_CARD_ID',
                'HERMES_CONTROL_PLANE_RUN_ID', 'HERMES_CONTROL_PLANE_LEASE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    ut.enroll_terminal_job(job, enrollment)
    result = {'status': 'ran', 'exit_code': 0}
    assert ut._take_final(job, result)  # no runner or command execution
    assert ut._reconcile_terminal(job, result)
    assert ut._reconcile_terminal(job, result)
    final = ut._card_lifecycle_module().capture(owner, home)
    assert len([h for h in final.holds if h['id'] == enrollment['hold_id'] and h['state'] == 'cleared']) == 1
    assert len([a for a in final.asks if a['id'] == hold['ask_id'] and a['state'] == 'released']) == 1
    assert service.sql(f"select count(*) from card_comments where card_id='{card}'") == '1'
    assert not (job / 'opened').exists()


@pytest.mark.parametrize('remove_marker', [False, True])
def test_cp_staged_runner_cannot_execute_without_supervised_admission(live, remove_marker):
    import subprocess
    import shlex
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    sentinel = home / 'MUST-NOT-EXECUTE'
    (job / 'cmd.sh').write_text('touch ' + shlex.quote(str(sentinel)) + '\n')
    if remove_marker:
        (job / 'cp-execution-unavailable').unlink()
    result = subprocess.run(['/bin/bash', str(job / 'runner.sh'), str(job)],
        capture_output=True, text=True, timeout=5)
    assert result.returncode == 78 and 'live supervision handshake required' in result.stderr
    assert not sentinel.exists()
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()
    assert not (job / 'watchdog.lock').exists()


def test_local_cp_new_prompt_refuses_before_staging_or_opening(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    # Raw snapshot/attachment availability is not a new tool invocation lease.
    # The actual valid-lease path has a separate structural/supervisor positive.
    monkeypatch.delenv('HERMES_CONTROL_PLANE_LEASE_TOKEN')
    calls = []
    monkeypatch.setattr(ut, 'create_job', lambda *a, **kw: calls.append('staging'))
    monkeypatch.setattr(ut, 'spawn_watchdog', lambda *a, **kw: calls.append('watchdog'))
    monkeypatch.setattr(ut, '_signed_opener_python', lambda *a, **kw: calls.append('opener'))
    result = json.loads(ut.handle({'command': 'true', 'cwd': str(home)}, session_id=sid))
    assert result['ok'] is False and 'live runner supervision required' in result['error']
    assert calls == []


def test_expired_authority_cannot_reopen_even_with_saved_attachment(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    service.sql(f"update card_runs set lease_expires_at=now()-interval '1 second' where id='{run}'")
    opened = []
    monkeypatch.setattr(ut, '_signed_opener_python', lambda: opened.append('opened'))
    with pytest.raises(RuntimeError, match='CP terminal execution unavailable'):
        ut.open_window(job)
    assert opened == []
    assert not (job / 'opened').exists()


def test_revision_advanced_same_lease_replay_keeps_original_witness(live):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    original = json.loads((job / 'attachment.json').read_text())['lease']
    service.sql(f"update cards set version=version+1 where id='{card}'")
    assert ut.attach_job(job, sid)['attached']
    after = json.loads((job / 'attachment.json').read_text())['lease']
    assert after == original
    assert service.sql(f"select count(*) from current_run_terminal_leases where job_id='{job.name}'") == '1'


def test_lost_transfer_response_recovers_without_duplicate_lease(live, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    original = (job / 'attachment.json').read_bytes()
    later, later_token = str(uuid.uuid4()), str(uuid.uuid4())
    service.sql(f"""update card_runs set status='failed',outcome='failed',ended_at=now() where id='{run}';
        insert into card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at)
        values ('{later}','{card}','test-worker','{later_token}','running','{sid}',now()+interval '1 hour',now()+interval '1 hour',now());
        update cards set current_run_id='{later}',lease_token='{later_token}',version=version+1 where id='{card}';""")
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', later)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', later_token)
    transfer = AuroraCompletions.transfer_current_run
    def lose(self, **kwargs):
        transfer(self, **kwargs)
        raise TimeoutError('injected committed-transfer response loss')
    with monkeypatch.context() as patch:
        patch.setattr(AuroraCompletions, 'transfer_current_run', lose)
        assert not ut.attach_job(job, sid)['attached']
    assert (job / 'attachment.json').read_bytes() == original
    assert (job / 'attachment-observation.json').is_file()
    # A committed server acknowledgement survives response loss and a retry
    # after grace; only its durably recorded pre-mutation event cut can recover.
    later_now = time.time() + 601
    monkeypatch.setattr(ut.time, 'time', lambda: later_now)
    assert ut.attach_job(job, sid)['attached']
    record = json.loads((job / 'attachment.json').read_text())
    assert record['run_id'] == later and record['lease']['origin']['run_id'] == run
    assert service.sql(f"select count(*) from current_run_terminal_leases where job_id='{job.name}'") == '2'
    assert token not in json.dumps(record) and later_token not in json.dumps(record)


def test_stale_prior_witness_interleaving_refuses_without_local_publication(live, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    from persistence.authority.completions import CurrentRunCredential
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    original = (job / 'attachment.json').read_bytes()
    # Rotate only the private lease token: public run/worker/revision projection
    # is unchanged. Server CAS must still distinguish this ABA witness.
    rotated = str(uuid.uuid4())
    service.sql(f"update cards set lease_token='{rotated}' where id='{card}'; update card_runs set lease_token='{rotated}' where id='{run}'")
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', rotated)
    transfer = AuroraCompletions.transfer_current_run
    calls = []
    def interleave(self, **kwargs):
        calls.append(transfer(self, **kwargs))
        # The caller still supplies the earlier exact opaque identity.
        return transfer(self, **kwargs)
    monkeypatch.setattr(AuroraCompletions, 'transfer_current_run', interleave)
    assert not ut.attach_job(job, sid)['attached']
    assert len(calls) == 1
    assert (job / 'attachment.json').read_bytes() == original
    assert service.sql(f"select count(*) from current_run_terminal_leases where job_id='{job.name}'") == '2'
    monkeypatch.setattr(AuroraCompletions, 'transfer_current_run', transfer)
    assert ut.attach_job(job, sid)['attached']


def test_missing_transfer_observation_never_becomes_initial_absence(live, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    home, service, job, sid, card, run, token = live
    def unavailable(*args, **kwargs):
        raise RuntimeError('current_run_transfer_unavailable')
    monkeypatch.setattr(AuroraCompletions, 'current_run_attachment', unavailable)
    assert not ut.attach_job(job, sid)['attached']
    assert not (job / 'attachment.json').exists()
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '0'
    assert not (job / 'start.lock').exists()


@pytest.mark.parametrize('mode', ['contextvar', 'subprocess'])
def test_public_child_guard_refuses_attachment_before_authority_mutation(live, monkeypatch, mode):
    from contextlib import nullcontext
    from agent.delegation_context import delegated_child_context
    from hermes_cli.plugin_session import in_delegated_child
    home, service, job, sid, card, run, token = live
    if mode == 'subprocess':
        monkeypatch.setenv('HERMES_DELEGATED_CHILD_CONTEXT', '1')
    before = service.sql(f"select row_to_json(r) from card_runs r where id='{run}'")
    with delegated_child_context() if mode == 'contextvar' else nullcontext():
        assert in_delegated_child(include_subprocesses=True)
        assert not ut.attach_job(job, sid)['attached']
    assert not (job / 'attachment.json').exists()
    assert service.sql(f"select count(*) from current_run_terminal_attachments where job_id='{job.name}'") == '0'
    assert service.sql(f"select row_to_json(r) from card_runs r where id='{run}'") == before
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()
