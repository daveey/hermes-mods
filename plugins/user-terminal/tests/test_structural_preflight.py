"""Missing public structural contracts must refuse before creating a real hold.

Positive structural-flow tests are deliberately retained unchanged: refusal is
containment, not behavior equivalence or a replacement for their qualification.
"""
import json
import os
import importlib.util
from pathlib import Path

import pytest
from cp_fixture import cp_home, cp_service
from test_cp_card_lifecycle import live, ut

pytestmark = pytest.mark.requires_core
spec = importlib.util.spec_from_file_location('ut_structural_preflight',
    Path(__file__).resolve().parents[1] / 'structural_enrollment.py')
structural = importlib.util.module_from_spec(spec)
spec.loader.exec_module(structural)


def _request(live):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    kwargs = dict(env=dict(os.environ), save=ut._completion_module().save,
                  capture=ut._card_lifecycle_module().capture)
    return home, service, job, card, run, token, kwargs


def _unchanged(service, job, card, run):
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '0'
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    assert service.sql(f"select status from card_runs where id='{run}'") == 'running'
    assert not any((job / name).exists() for name in
                   ('opened', 'start.lock', structural.WITNESS, structural.ATTEMPT))


def test_public_contract_refuses_before_create_and_cold_retry(live, monkeypatch):
    home, service, job, card, run, token, kwargs = _request(live)
    from hermes_cli.control_plane import ControlPlaneClient
    real = ControlPlaneClient.request
    attempts = []
    def unavailable(self, method, path, **options):
        if '/structural-ask-requests' in path:
            attempts.append((method, path))
            raise PermissionError('public structural request capability unavailable')
        return real(self, method, path, **options)
    monkeypatch.setattr(ControlPlaneClient, 'request', unavailable)
    with pytest.raises(PermissionError, match='capability unavailable'):
        structural.request_ask(job, home, **kwargs)
    frozen = (job / structural.REQUEST).read_bytes()
    request = json.loads(frozen)
    assert request['version'] == 1
    assert request['identity']['run_id'] == run
    assert request['identity']['task_id'] == card
    assert request['identity']['job_id'] == job.name
    assert len(request['request_key']) == 64
    assert token.encode() not in frozen
    spec.loader.exec_module(structural)
    with pytest.raises(PermissionError, match='capability unavailable'):
        structural.request_ask(job, home, **kwargs)
    assert [method for method, _ in attempts] == ['POST', 'GET']
    assert (job / structural.REQUEST).read_bytes() == frozen
    _unchanged(service, job, card, run)
    meta_path = job / 'meta.json'
    meta = json.loads(meta_path.read_text())
    meta['reason'] = 'changed payload'
    meta_path.write_text(json.dumps(meta))
    with pytest.raises(PermissionError, match='identity/payload changed'):
        structural.request_ask(job, home, **kwargs)
    assert (job / structural.REQUEST).read_bytes() == frozen
    assert len(attempts) == 2
    _unchanged(service, job, card, run)


def test_legacy_unknown_attempt_is_not_recreated_or_compensated(live):
    home, service, job, card, run, token, kwargs = _request(live)
    kwargs['save'](job / structural.ATTEMPT, {'state': 'unknown'})
    with pytest.raises(PermissionError, match='outcome unknown'):
        structural.request_ask(job, home, **kwargs)
    assert not (job / structural.REQUEST).exists()
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '0'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


def test_handler_refusal_fences_job_without_hold_receipt_or_execution(live, monkeypatch):
    import shlex
    import subprocess
    home, service, old_job, sid, card, run, token = live
    from hermes_cli.control_plane import ControlPlaneClient
    real = ControlPlaneClient.request
    def unavailable(self, method, path, **options):
        value = real(self, method, path, **options)
        if method == 'GET' and path == '/v1/completion-capabilities':
            value = {**value, 'structural_ask_requests_v1': False}
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', unavailable)
    marker = home / 'must-not-execute'
    before = set(ut.jobs_dir().iterdir())
    result = json.loads(ut.handle({'command': 'touch ' + shlex.quote(str(marker)),
        'reason': 'disposable nonexecution proof', 'cwd': str(home)}, session_id=sid))
    assert result['ok'] is False
    assert 'unsupported: structural_ask_requests_v1' in result['error']
    created = set(ut.jobs_dir().iterdir()) - before
    assert len(created) == 1
    job = created.pop()
    assert job != old_job
    assert not (job / structural.REQUEST).exists()
    assert ut.read_status(job)['status'] == 'failed'
    # fail_job claims the start/final gates to fence the refused job. That does
    # not mean a command ran; the original refusal-only runner remains intact.
    assert (job / 'final.lock').is_dir()
    assert not any((job / name).exists() for name in ('opened', 'cmd.pgid', 'supervision.json'))
    probe = subprocess.run(['/bin/bash', str(job / 'runner.sh'), str(job)],
                           input='\n', text=True, capture_output=True, timeout=10)
    assert probe.returncode != 0
    assert not marker.exists()
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '0'
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '0'
    assert service.sql(f"select status from card_runs where id='{run}'") == 'running'
    assert token not in ''.join(p.read_text(errors='replace') for p in job.rglob('*') if p.is_file())


@pytest.mark.parametrize('capability', ['coherent_card_snapshot_v1',
    'current_run_attachment_v1', 'current_run_transfer_v1', 'terminal_reconciliations_v1',
    'structural_ask_requests_v1'])
def test_downstream_capability_refused_before_structural_intent(live, monkeypatch, capability):
    from hermes_cli.control_plane import ControlPlaneClient
    home, service, job, card, run, token, kwargs = _request(live)
    real = ControlPlaneClient.request
    def omit(self, method, path, **options):
        value = real(self, method, path, **options)
        if method == 'GET' and path == '/v1/completion-capabilities':
            value = {**value, capability: False}
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', omit)
    with pytest.raises(PermissionError, match='unsupported: ' + capability):
        structural.request_ask(job, home, **kwargs)
    assert not (job / structural.REQUEST).exists()
    _unchanged(service, job, card, run)
