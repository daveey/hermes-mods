"""Pre-run diagnostics use current core's real task-scoped producer."""
import copy

import pytest

from test_model import NOW, bundle, model


@pytest.fixture
def ready(monkeypatch):
    producer = pytest.importorskip('hermes_cli.aurora_kanban_panel')
    monkeypatch.setattr(producer.time, 'time', lambda: NOW)
    row = {'id': 'card', 'status': 'ready', 'source': 'aurora',
           'gateway': 'fixture', 'profile': 'default', 'board': 'lane', 'current_run_id': None}
    hold = {'code': 'capacity', 'family': 'capacity', 'disposition': 'waiting',
            'actor': 'dispatcher', 'summary': 'Capacity pending', 'next_action': 'Wait for admission',
            'source_revision': 'v1', 'evidence_ref': 'hold:1', 'freshness': 'current',
            'observed_at': NOW - 5, 'valid_until': NOW + 10}
    producer._attach_ready_admission_observation({'admission_hold': hold}, row,
                                               gateway='fixture', profile='default')
    assert 'run_id' not in row['execution_observations'][0]['identity']
    assert 'generation' not in row['execution_observations'][0]['identity']
    return row


def test_real_core_task_diagnostic_without_execution_authority(ready):
    before = copy.deepcopy(ready)
    reason = ready['execution_observations'][0]['non_running_reason']
    assert model.diagnostic(ready, NOW) == reason
    assert model.observation(ready, NOW, 'card')['unknown_reason'] == 'no_run_identity'
    assert ready == before
    panel = model.reduce_panel(bundle(ready), now=NOW)
    painted = next(r for rows in panel['sections'].values() for r in rows)
    assert painted['non_running_reason'] == reason
    assert 'Next actor: dispatcher' in painted['details']


@pytest.mark.parametrize('field,value', [
    ('status', 'running'), ('status', 'triage'), ('stale', True),
    ('partial_source_unknown', True), ('remote', True), ('replica', True),
    ('source', 'replica'), ('source', 'local-board'), ('ownership_state', 'unknown'),
    ('current_run_id', 'run-1'), ('current_run_id', ''),
    ('gateway', 'foreign'), ('profile', 'foreign'), ('board', 'foreign'), ('id', 'foreign'),
])
def test_task_diagnostic_row_guards(ready, field, value):
    ready[field] = value
    assert model.diagnostic(ready, NOW) is None


@pytest.mark.parametrize('path,value', [
    (('identity', 'gateway'), 'foreign'), (('identity', 'profile'), 'foreign'),
    (('identity', 'board'), 'foreign'), (('identity', 'work_id'), 'foreign'),
    (('identity', 'kind'), 'turn'), (('identity', 'run_id'), 'run-1'),
    (('identity', 'generation'), 1), (('owner', 'gateway'), 'foreign'),
    (('owner', 'profile'), 'foreign'), (('source',), 'other'),
    (('version',), 2), (('state',), 'running'), (('source_revision',), ''),
    (('evidence_refs',), []), (('observed_at',), NOW + 121),
    (('valid_until',), NOW), (('required_sources',), [{'observed_at': NOW - 20, 'valid_until': NOW}]),
    (('non_running_reason', 'scope'), 'run'), (('non_running_reason', 'scope'), ''),
    (('non_running_reason', 'observer'), 'foreign'),
    (('non_running_reason', 'freshness'), 'unknown'),
    (('non_running_reason', 'valid_until'), NOW),
    (('non_running_reason', 'observed_at'), NOW + 121),
    (('non_running_reason', 'summary'), ''),
    (('non_running_reason', 'source_revision'), 'foreign'),
    (('non_running_reason', 'evidence_ref'), 'foreign'),
    (('unknown_reason',), 'source_expired'), (('observed_at',), True),
    (('valid_until',), float('nan')), (('required_sources',), None),
    (('required_sources',), [{'observed_at': NOW - 1, 'valid_until': NOW + 10, 'source_class': 'invalid'}]),
    (('identity', 'gateway'), ''), (('owner', 'profile'), ''),
])
def test_task_diagnostic_observation_guards(ready, path, value):
    record = ready['execution_observations'][0]
    target = record
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    assert model.diagnostic(ready, NOW) is None


def test_task_diagnostic_expiry_is_exclusive_and_never_extended(ready):
    assert model.diagnostic(ready, NOW + 9)
    assert model.diagnostic(ready, NOW + 10) is None
    record = ready['execution_observations'][0]
    record['valid_until'] = NOW + 999
    record['non_running_reason']['valid_until'] = NOW + 999
    assert model.diagnostic(ready, NOW + 175) is None


def test_conflicting_task_evidence_is_not_selected_by_list_order(ready):
    other = copy.deepcopy(ready['execution_observations'][0])
    other['non_running_reason']['summary'] = 'Different cause'
    ready['execution_observations'].append(other)
    assert model.diagnostic(ready, NOW) is None
    ready['execution_observations'].reverse()
    assert model.diagnostic(ready, NOW) is None
