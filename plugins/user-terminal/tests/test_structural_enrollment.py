"""Actual public structural ask and typed enrollment against disposable CP/PG."""
import importlib.util
import json
import os
from pathlib import Path

import pytest
from cp_fixture import cp_home, cp_service
from test_cp_card_lifecycle import live, ut

pytestmark = pytest.mark.requires_core
spec = importlib.util.spec_from_file_location('ut_structural_enrollment',
    Path(__file__).resolve().parents[1] / 'structural_enrollment.py')
structural = importlib.util.module_from_spec(spec)
spec.loader.exec_module(structural)


def stage(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    save = ut._completion_module().save
    capture = ut._card_lifecycle_module().capture
    witness = structural.request_ask(job, home, cli=ControlPlaneClient(), env=dict(os.environ),
        save=save, capture=capture)
    return home, service, job, witness, save, capture


def enroll(job, home, save, capture):
    return structural.enroll_when_settled(job, home, save=save, capture=capture,
        enroll=ut._terminal_reconcile_module().enroll)


def test_public_structural_ask_exact_witness_and_enrollment(live, monkeypatch):
    home, service, job, witness, save, capture = stage(live, monkeypatch)
    _, _, _, sid, card, run, token = live
    assert witness == json.loads((job / structural.WITNESS).read_text())
    assert witness['identity']['job_id'] == job.name
    assert token not in (job / structural.WITNESS).read_text()
    owner = json.loads((job / 'meta.json').read_text())['owner']
    ask = next(a for a in capture(owner, home).asks if a['id'] == witness['ask_id'])
    assert ask['ask_kind'] == 'user_terminal' and ask['context']['job_id'] == job.name
    # Creating a hold may park the card before the worker ends; either way,
    # origin settlement is a distinct prerequisite and commands stay unstarted.
    service.sql(f"update card_runs set status='running',ended_at=NULL where id='{run}'")
    assert enroll(job, home, save, capture) is None
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()
    service.sql(f"update card_runs set status='blocked',outcome='blocked',ended_at=now() where id='{run}'; "
                f"update cards set current_run_id=NULL,status='blocked',version=version+1 where id='{card}'")
    binding = enroll(job, home, save, capture)
    assert binding['ask_id'] == witness['ask_id'] and binding['hold_id'] == witness['hold_id']
    assert binding['originating_run_id'] == run
    assert enroll(job, home, save, capture) == binding
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '1'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


def test_witness_saved_before_exit_envelope_and_no_duplicate_hold(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    seen = []
    real = ControlPlaneClient.request
    def wire(self, method, path, **options):
        if method == 'POST' and path.endswith('/structural-ask-requests'):
            frozen = json.loads((job / structural.REQUEST).read_text())
            assert frozen['payload_json'] == options['body']['payload_json']
            assert frozen['request_key'] == options['body']['request_key']
            assert not (job / structural.WITNESS).exists()
        value = real(self, method, path, **options)
        if method == 'POST' and path.endswith('/structural-ask-requests'):
            # The public API commits the server witness, not the worker's exit.
            # Parking the run is not a worker exit envelope or execution receipt.
            assert service.sql(f"select exit_envelope is null from card_runs where id='{run}'") == 't'
            assert service.sql(f"select status from card_runs where id='{run}'") == 'blocked'
            seen.append(value)
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', wire)
    real_save = ut._completion_module().save
    saved = []
    def save(path, value):
        if path.name == structural.WITNESS:
            assert seen and value['public_witness'] == seen[0]
            saved.append(value)
        return real_save(path, value)
    kwargs = dict(env=dict(os.environ), save=save, capture=ut._card_lifecycle_module().capture)
    witness = structural.request_ask(job, home, **kwargs)
    assert seen == [witness['public_witness']] and saved == [witness]
    assert json.loads((job / structural.WITNESS).read_text()) == witness
    assert structural.request_ask(job, home, **kwargs) == witness
    assert len(seen) == 1
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '1'
    assert service.sql(f"select count(*) from structural_ask_requests where card_id='{card}'") == '1'
    from test_structural_witness_api import no_execution
    no_execution(live)


@pytest.mark.parametrize('fault', ['final', 'missing_witness', 'wrong_job', 'closed_hold'])
def test_no_retrospective_or_foreign_binding(live, monkeypatch, fault):
    home, service, job, witness, save, capture = stage(live, monkeypatch)
    run, card = live[5], live[4]
    service.sql(f"update card_runs set status='blocked',outcome='blocked',ended_at=now() where id='{run}'; "
                f"update cards set current_run_id=NULL,status='blocked',version=version+1 where id='{card}'")
    if fault == 'final':
        assert ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    elif fault == 'missing_witness':
        (job / structural.WITNESS).unlink()
    elif fault == 'wrong_job':
        witness['identity']['job_id'] = 'foreign-job'
        save(job / structural.WITNESS, witness)
    else:
        service.sql(f"update card_holds set cleared_at=now() where id='{witness['hold_id']}'")
    with pytest.raises((PermissionError, FileNotFoundError)):
        enroll(job, home, save, capture)
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'


def test_lost_ask_response_never_scans_or_creates_second_hold(live, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient
    from test_structural_witness_api import cold, no_execution
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    real = ControlPlaneClient.request
    posts = []
    def lose(self, method, path, **options):
        # Historical hold-list scans are never an exact recovery API.
        assert not path.endswith('/holds')
        value = real(self, method, path, **options)
        if method == 'POST' and path.endswith('/structural-ask-requests'):
            posts.append(value)
            raise TimeoutError('injected post-commit response loss')
        return value
    monkeypatch.setattr(ControlPlaneClient, 'request', lose)
    kwargs = dict(env=dict(os.environ), save=ut._completion_module().save,
                  capture=ut._card_lifecycle_module().capture)
    with pytest.raises(TimeoutError):
        structural.request_ask(job, home, **kwargs)
    assert not (job / structural.WITNESS).exists()
    frozen = (job / structural.REQUEST).read_bytes()
    recovered = structural.request_ask(job, home, **{**kwargs, 'env': {},
        'capture': lambda *_: pytest.fail('recovery must not scan card history')})
    assert len(posts) == 1 and recovered['public_witness'] == posts[0]
    assert cold(job, home, 'read') == recovered
    assert (job / structural.REQUEST).read_bytes() == frozen
    assert service.sql(f"select count(*) from card_holds where card_id='{card}'") == '1'
    assert service.sql(f"select count(*) from structural_ask_requests where card_id='{card}'") == '1'
    no_execution(live)
