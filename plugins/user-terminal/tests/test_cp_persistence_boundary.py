"""Offline negative controls using core's real provider and rollback selectors."""
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

pytestmark = pytest.mark.requires_core


def load(name):
    path = Path(__file__).resolve().parents[1] / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=['local', 'rollback-env', 'rollback-profile-file'])
def refused_home(request, tmp_path, monkeypatch):
    import persistence_assembly
    from hermes_cli import plugin_completions

    for name in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_SESSIONS',
                 'HERMES_AURORA_PHYSICAL_OWNER', 'HERMES_DELEGATED_CHILD',
                 'HERMES_DELEGATE_DEPTH', 'HERMES_SUBPROCESS_RUNTIME'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    provider = 'sqlite' if request.param == 'local' else 'aurora'
    (tmp_path / 'config.yaml').write_text(f'persistence:\n  provider: {provider}\n')
    if request.param == 'rollback-env':
        monkeypatch.setenv('HERMES_AURORA_PHYSICAL_OWNER', 'off')
    if request.param == 'rollback-profile-file':
        (tmp_path / 'aurora-cp.env').write_text('HERMES_AURORA_PHYSICAL_OWNER=no\n')

    def veto(*args, **kwargs):
        pytest.fail('persistence open attempted before CP-only admission')

    for module, names in (
        (persistence_assembly, ('open_persistence', 'open_persistence_reader', '_assemble')),
        (plugin_completions, ('open_persistence_reader',)),
        (sqlite3, ('connect',)),
    ):
        for name in names:
            monkeypatch.setattr(module, name, veto)
    return tmp_path


@pytest.mark.parametrize('entry', ['admit', 'deliver'])
def test_completion_refuses_before_open(refused_home, entry):
    completion = load('completion')
    with pytest.raises(completion.Blocked, match='physical-owner CP'):
        if entry == 'admit':
            completion.admit_producer({'session_id': 'session',
                'identity': '["user-terminal","job","final"]', 'text': 'result'}, refused_home)
        else:
            job = refused_home / 'job'
            job.mkdir()
            completion.deliver(job, {'status': 'ran'},
                {'kind': 'session', 'session_id': 'session'}, refused_home, str)
    assert not (refused_home / 'job' / 'completion-receipt.json').exists()


@pytest.mark.parametrize('entry', ['enroll', 'reconcile'])
def test_terminal_authority_refuses_before_open(refused_home, entry):
    from persistence import CapabilityUnsupported
    from persistence_assembly import profile_scope

    reconcile = load('terminal_reconcile')
    job = refused_home / 'job'
    job.mkdir()
    scope = profile_scope(home=refused_home)
    owner = {'kind': 'card', 'board_backend': 'cp', 'profile_home': str(scope.profile_dir),
             'profile_name': scope.name, 'store_id': 'store', 'session_id': 'session',
             'task_id': 'card', 'run_id': 'run'}
    enrollment = dict(card_id='card', job_id=job.name, hold_id='hold', originating_run_id='run',
                      expected_card_version=1, expected_current_run_id=None)
    (job / 'meta.json').write_text(json.dumps({'home': str(refused_home), 'owner': owner}))

    def veto_save(*args):
        pytest.fail('persisted authority intent before CP-only admission')

    with pytest.raises(CapabilityUnsupported, match='physical_owner_cp_required'):
        if entry == 'enroll':
            reconcile.enroll(job, refused_home, enrollment, veto_save)
        else:
            (job / reconcile.BINDING).write_text(json.dumps({
                'home': str(scope.profile_dir), 'profile_name': scope.name,
                'store_id': 'store', 'session_id': 'session', 'enrollment': enrollment,
            }))
            final = job / 'final.lock'
            final.mkdir()
            status = {'status': 'ran', 'exit_code': 0}
            (final / 'result.json').write_text(json.dumps(status))
            reconcile.reconcile(job, refused_home, status, veto_save)


def test_healthy_selector_preserves_core_routed_receipt_readback(tmp_path, monkeypatch):
    """Real core routing with a repository double, not a CP integration test."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from hermes_cli import plugin_completions
    import persistence_assembly

    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PHYSICAL_OWNER', 'on')
    (tmp_path / 'config.yaml').write_text('persistence:\n  provider: aurora\n')
    completion = load('completion')
    identity = '["user-terminal","job","final"]'
    reads = []

    def admissions(*, session_id, pending_only):
        assert pending_only is False
        reads.append(session_id)
        return [SimpleNamespace(request_id=identity, principal_id='automation:fixture',
                                payload={'text': 'result'}, admission_id='receipt')] if session_id == 'owner' else []

    @contextmanager
    def reader(home):
        assert home == tmp_path
        yield SimpleNamespace(scope=persistence_assembly.profile_scope(home=home),
            sessions=SimpleNamespace(get=lambda sid: object() if sid == 'tip' else None),
            lineage=SimpleNamespace(lineage=lambda _: ('root', 'tip')),
            bindings=SimpleNamespace(lineage_owner=lambda sid: 'owner' if sid == 'root' else sid),
            admissions=SimpleNamespace(list=admissions))

    monkeypatch.setattr(plugin_completions, 'open_persistence_reader', reader)
    assert completion.admit_producer({'session_id': 'tip', 'identity': identity, 'text': 'result'},
                                     tmp_path) == {
        'status': 'admitted', 'session_id': 'owner', 'admission_id': 'receipt',
    }
    assert reads == ['root', 'owner']
