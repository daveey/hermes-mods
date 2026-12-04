"""Plugin -> published Core -> authenticated owned disposable CP/PostgreSQL.

Fault injection wraps the public HTTP client after the real commit, never a fake
witness or private backend. No product commands or native window claims.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cp_fixture import cp_home, cp_service
from test_cp_card_lifecycle import live, ut

pytestmark = pytest.mark.requires_core


def helpers(live):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    structural = ut._cp_flow_module().module('structural_enrollment')
    return structural, dict(env=dict(os.environ), save=ut._completion_module().save,
        capture=ut._card_lifecycle_module().capture)


def cold(job, home, action):
    module = Path(ut.__file__).with_name('structural_enrollment.py')
    code = '''import importlib.util,json,sys
from pathlib import Path
s=importlib.util.spec_from_file_location('cold_structural',sys.argv[1])
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
def save(path,value):
    path.write_text(json.dumps(value));path.chmod(0o600)
job,home=Path(sys.argv[2]),Path(sys.argv[3])
if sys.argv[4]=='compensate':
    value=m.compensate_setup(job,home,save=save)
else:
    value=m.request_ask(job,home,env={},save=save,capture=lambda *_: (_ for _ in ()).throw(AssertionError('historical recovery must not need live capture')))
print(json.dumps(value))
'''
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('HERMES_CONTROL_PLANE_CARD', 'HERMES_CONTROL_PLANE_RUN', 'HERMES_CONTROL_PLANE_LEASE', 'HERMES_KANBAN'))}
    result = subprocess.run([sys.executable, '-c', code, str(module), str(job), str(home), action],
        env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def no_execution(live):
    home, service, job, sid, card, run, token = live
    assert not any((job / name).exists() for name in ('opened', 'cmd.pgid', 'start.lock'))
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '0'
    assert service.sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '0'
    assert token not in ''.join(p.read_text(errors='replace') for p in job.rglob('*') if p.is_file())


def test_lost_committed_response_recovers_in_fresh_process_without_origin_lease(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    real = ControlPlaneClient.request
    seen = []
    def lose(self, method, path, **options):
        value = real(self, method, path, **options)
        if method == 'POST' and path.endswith('/structural-ask-requests'):
            frozen = json.loads((job / structural.REQUEST).read_text())
            assert frozen['payload_json'] == options['body']['payload_json']
            assert frozen['expected_card_version'] == options['body']['expected_card_version']
            seen.append(value)
            raise TimeoutError('lost actual committed response')
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', lose)
    with pytest.raises(TimeoutError):
        structural.request_ask(job, home, **kwargs)
    assert len(seen) == 1 and not (job / structural.WITNESS).exists()
    frozen = (job / structural.REQUEST).read_bytes()
    monkeypatch.setattr(ControlPlaneClient, 'request', real)
    recovered = cold(job, home, 'read')
    assert recovered['public_witness'] == seen[0]
    assert cold(job, home, 'read') == recovered
    assert (job / structural.REQUEST).read_bytes() == frozen
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '1'
    assert service.sql(f"select count(*) from structural_ask_requests where card_id='{card}'") == '1'
    no_execution(live)


def test_fatal_supervisor_setup_compensates_exact_pair_without_execution(live, monkeypatch):
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    flow = ut._cp_flow_module()
    def fail(*args, **kw):
        raise OSError('supervisor could not start')
    monkeypatch.setattr(flow.module('cp_supervision'), 'start_supervision', fail)
    with pytest.raises(OSError, match='supervisor'):
        flow.setup(SimpleNamespace(**vars(ut)), job, env=dict(os.environ))
    result = json.loads((job / structural.COMPENSATION).read_text())
    assert result['execution_authorized'] is False and result['state'] == 'compensated'
    assert cold(job, home, 'compensate') == result
    assert service.sql(f"select state from card_holds where id='{result['witness']['hold_id']}'") == 'cleared'
    assert service.sql(f"select state from session_asks where id='{result['witness']['ask_id']}'") == 'withdrawn'
    assert service.sql(f"select status||'|'||coalesce(current_run_id::text,'') from cards where id='{card}'") == 'blocked|'
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    # Final gates are claimed to fence a late opener, never a command dispatch.
    assert (job / 'final.lock').is_dir()
    assert not any((job / name).exists() for name in ('opened', 'cmd.pgid'))
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '0'
    assert token not in ''.join(p.read_text(errors='replace') for p in job.rglob('*') if p.is_file())


@pytest.mark.parametrize('mutation', ['payload', 'revision', 'successor'])
def test_compensation_refuses_changed_pair_or_successor(live, mutation):
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    witness = structural.request_ask(job, home, **kwargs)
    if mutation == 'payload':
        service.sql(f"update session_asks set question='successor payload' where id='{witness['ask_id']}'")
    elif mutation == 'revision':
        service.sql(f"update cards set version=version+1 where id='{card}'")
    else:
        import uuid
        successor = str(uuid.uuid4())
        service.sql(f"insert into card_runs(id,card_id,worker_id,lease_token,status,session_id,started_at,lease_expires_at,max_runtime_at) values ('{successor}','{card}','other','{uuid.uuid4()}','running','{sid}',now(),now()+interval '1 hour',now()+interval '1 hour'); update cards set current_run_id='{successor}' where id='{card}'")
    from persistence import AuthorityRefusal, Conflict
    with pytest.raises((AuthorityRefusal, Conflict)):
        structural.compensate_setup(job, home, save=kwargs['save'])
    assert service.sql(f"select state from card_holds where id='{witness['hold_id']}'") == 'active'
    assert service.sql(f"select count(*) from structural_ask_compensations where request_key='{witness['public_witness']['request_key']}'") == '0'
    assert not (job / structural.COMPENSATION).exists()
    no_execution(live)


def test_compensation_response_loss_cold_retry_is_idempotent(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    witness = structural.request_ask(job, home, **kwargs)
    real = ControlPlaneClient.request
    def lose(self, method, path, **options):
        value = real(self, method, path, **options)
        if method == 'POST' and path.endswith('/structural-ask-requests/compensate'):
            raise TimeoutError('lost committed compensation')
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', lose)
    with pytest.raises(TimeoutError):
        structural.compensate_setup(job, home, save=kwargs['save'])
    monkeypatch.setattr(ControlPlaneClient, 'request', real)
    result = cold(job, home, 'compensate')
    assert result['witness'] == witness['public_witness']
    assert cold(job, home, 'compensate') == result
    assert service.sql(f"select count(*) from structural_ask_compensations where request_key='{result['witness']['request_key']}'") == '1'
    no_execution(live)


@pytest.mark.parametrize('fault', ['reason', 'scope', 'witness', 'legacy'])
def test_cold_replay_refuses_mismatch_and_unknown_attempt(live, fault):
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    witness = structural.request_ask(job, home, **kwargs)
    if fault in ('reason', 'scope'):
        meta = json.loads((job / 'meta.json').read_text())
        if fault == 'reason': meta['reason'] = 'changed reason'
        else: meta['owner']['profile_name'] = 'other'
        kwargs['save'](job / 'meta.json', meta)
    elif fault == 'witness':
        witness['ask_id'] = 'another-ask'
        kwargs['save'](job / structural.WITNESS, witness)
    else:
        kwargs['save'](job / structural.ATTEMPT, {'state': 'unknown'})
    with pytest.raises(PermissionError):
        structural.request_ask(job, home, **kwargs)
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '1'
    no_execution(live)


def test_missing_new_capability_refuses_without_intent(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    real = ControlPlaneClient.request
    def omit(self, method, path, **options):
        value = real(self, method, path, **options)
        return {**value, 'structural_ask_requests_v1': False} if path == '/v1/completion-capabilities' else value
    monkeypatch.setattr(ControlPlaneClient, 'request', omit)
    with pytest.raises(PermissionError, match='unsupported: structural_ask_requests_v1'):
        structural.request_ask(job, home, **kwargs)
    assert not (job / structural.REQUEST).exists()
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '0'
    no_execution(live)

def test_real_concurrent_enrollment_and_compensation_conserve_one_authority(live):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from persistence import PersistenceError
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    witness = structural.request_ask(job, home, **kwargs)
    gate = threading.Barrier(2)
    def enroll():
        gate.wait(timeout=5)
        try:
            return ('enrolled', structural.enroll_when_settled(job, home,
                save=kwargs['save'], capture=kwargs['capture'], enroll=ut._terminal_reconcile_module().enroll))
        except (PersistenceError, PermissionError) as exc:
            return ('enroll_refused', type(exc).__name__)
    def cancel():
        gate.wait(timeout=5)
        try:
            return ('compensated', structural.compensate_setup(job, home, save=kwargs['save']))
        except (PersistenceError, PermissionError) as exc:
            return ('compensation_refused', type(exc).__name__)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(enroll), executor.submit(cancel)
        results = [first.result(timeout=30), second.result(timeout=30)]
    binding_count = int(service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'"))
    compensation_count = int(service.sql(f"select count(*) from structural_ask_compensations where request_key='{witness['public_witness']['request_key']}'"))
    assert binding_count + compensation_count <= 1, results
    state = service.sql(f"select state from card_holds where id='{witness['hold_id']}'")
    assert state == ('cleared' if compensation_count else 'active')
    no_execution(live)

@pytest.mark.parametrize('outage', [False, True])
def test_withdraw_after_lost_create_keeps_exact_cancellation_recoverable(live, monkeypatch, outage):
    from hermes_cli.control_plane import ControlPlaneClient
    structural, kwargs = helpers(live)
    home, service, job, sid, card, run, token = live
    flow = ut._cp_flow_module()
    real = ControlPlaneClient.request
    committed = []
    def lose(self, method, path, **options):
        value = real(self, method, path, **options)
        if method == 'POST' and path.endswith('/structural-ask-requests'):
            committed.append(value)
            raise TimeoutError('committed create response lost')
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', lose)
    with pytest.raises(flow.StructuralRequestPending):
        flow.setup(SimpleNamespace(**vars(ut)), job, env=dict(os.environ))
    def unavailable(self, method, path, **options):
        if '/structural-ask-requests/' in path:
            raise TimeoutError('disposable observation unavailable during withdrawal')
        return real(self, method, path, **options)
    monkeypatch.setattr(ControlPlaneClient, 'request', unavailable if outage else real)
    response = json.loads(ut.handle({'action': 'withdraw', 'job_id': job.name,
        'reason': 'cancel isolated pending setup'}, session_id=sid))
    assert response['status'] == 'withdrawn', response
    assert (job / 'final.lock').is_dir() and (job / structural.CANCEL).exists()
    if outage:
        assert not (job / structural.COMPENSATION).exists()
        assert service.sql(f"select state from card_holds where id='{committed[0]['hold_id']}'") == 'active'
    monkeypatch.setattr(ControlPlaneClient, 'request', real)
    result = cold(job, home, 'compensate')
    assert result['witness'] == committed[0]
    assert service.sql(f"select state from card_holds where id='{committed[0]['hold_id']}'") == 'cleared'
    assert service.sql(f"select state from session_asks where id='{committed[0]['ask_id']}'") == 'withdrawn'
    assert service.sql(f"select count(*) from structural_ask_compensations where request_key='{committed[0]['request_key']}'") == '1'
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '0'
    assert not any((job / name).exists() for name in ('opened', 'cmd.pgid'))
    assert token not in ''.join(p.read_text(errors='replace') for p in job.rglob('*') if p.is_file())
