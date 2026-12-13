"""Canonical CP-only identity must never fall through to a session-owned prompt."""
import importlib.util
import json
from pathlib import Path
import uuid

import pytest
from cp_fixture import cp_home, cp_service

spec = importlib.util.spec_from_file_location('ut_worker_identity', Path(__file__).resolve().parents[1] / '__init__.py')
assert spec is not None and spec.loader is not None
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)


@pytest.fixture
def identity(tmp_path, monkeypatch):
    for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK', 'HERMES_KANBAN_RUN_ID',
                'HERMES_CONTROL_PLANE_CARD_ID', 'HERMES_CONTROL_PLANE_RUN_ID'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_CONTROL_PLANE_CARD_ID', 'cp-only-card')
    run = str(uuid.uuid4())
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', run)
    return tmp_path, run


def test_cp_only_identity_is_a_card(identity):
    home, run = identity
    owner = ut.job_owner('exact-session')
    assert owner['kind'] == 'card'
    assert owner['task_id'] == 'cp-only-card'
    assert owner['run_id'] == run and owner['session_id'] == 'exact-session'


def test_cp_identity_allows_worker_daemon_boolean_flag(identity, monkeypatch):
    home, run = identity
    monkeypatch.setenv('HERMES_KANBAN_WORKER_TASK', '1')
    owner = ut.job_owner('exact-session')
    assert owner['kind'] == 'card'
    assert owner['task_id'] == 'cp-only-card'
    assert owner['run_id'] == run and owner['session_id'] == 'exact-session'


@pytest.mark.parametrize('alias', ['HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK', 'HERMES_KANBAN_RUN_ID'])
@pytest.mark.parametrize('remote', [False, True])
def test_conflicting_aliases_refuse_before_staging_or_relay(identity, monkeypatch, alias, remote):
    home, run = identity
    monkeypatch.setenv(alias, str(uuid.uuid4()))
    calls = []
    monkeypatch.setattr(ut, 'owner_refusal', lambda *a, **kw: None)
    for name in ('create_job', 'spawn_watchdog', 'pick_courier', '_signed_opener_python'):
        monkeypatch.setattr(ut, name, lambda *a, **kw: calls.append('side effect'))
    handler = ut.handle_remote if remote else ut.handle
    result = json.loads(handler({'command': 'true', 'cwd': str(home)}, session_id='exact-session'))
    assert result['ok'] is False and 'conflicting' in result['error']
    assert calls == []
    assert not list((home / 'jobs').glob('*'))


@pytest.mark.requires_core
@pytest.mark.parametrize('remote', [False, True])
def test_cp_only_handler_reaches_card_refusal_not_session_execution(cp_home, identity, monkeypatch, remote):
    home, run = identity
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    calls = []
    monkeypatch.setattr(ut, 'owner_refusal', lambda *a, **kw: None)
    for name in ('create_job', 'spawn_watchdog', 'pick_courier', '_signed_opener_python'):
        monkeypatch.setattr(ut, name, lambda *a, **kw: calls.append('side effect'))
    handler = ut.handle_remote if remote else ut.handle
    result = json.loads(handler({'command': 'true', 'cwd': str(home)}, session_id='exact-session'))
    assert result['ok'] is False and 'CP card lifecycle unavailable' in result['error']
    assert calls == []
    assert not list((home / 'jobs').glob('*'))
