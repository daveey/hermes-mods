"""Finite progress contract on qualified CP evidence, never legacy SQL.

The current module must not confuse board reports with session/process progress.
Wire controls use the real core HTTP client and real canonical acquisition.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_rules():
    spec = importlib.util.spec_from_file_location('_sr_current_semantic_progress', ROOT / 'progress_rules.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_contract_is_exact_and_import_has_no_core_or_legacy_producer_dependency():
    module = load_rules()
    assert set(module.CAPABILITIES) == {'BS-no-progress'}
    cap = module.CAPABILITIES['BS-no-progress']
    assert set(cap) == {'coverage', 'reason'}
    assert cap['coverage'] == 'partial'
    assert 'process.list' in cap['reason'] and 'unavailable' in cap['reason']


def test_unselected_rule_does_not_resolve_helpers_or_touch_source(monkeypatch):
    module = load_rules()
    monkeypatch.delitem(sys.modules, '_session_repair_current_scan', raising=False)
    assert module.diagnose(None, None, {'BS-stuck-run'}, 0) == ([], None)


def test_missing_canonical_helper_is_visible_refusal_not_empty_healthy(monkeypatch):
    module = load_rules()
    monkeypatch.delitem(sys.modules, '_session_repair_current_scan', raising=False)
    assert module.diagnose(None, None, {'BS-no-progress'}, 0) == ([], 'canonical_progress_helpers_unavailable')


@pytest.fixture
def current():
    pytest.importorskip('hermes_cli.control_plane')
    from test_current_progress import C, S, wire, live, comment, NOW, iso
    # Load the actual production helper under the production canonical name.
    from sr_helpers import load
    load('_session_repair_current_scan', ROOT / 'current_scan.py')
    return load_rules(), C, wire, live, comment, NOW, iso


def acquire(current, row=None, data=None):
    from contextlib import contextmanager
    module, C, wire, live, comment, now, iso = current
    if row is None:
        row, data = live()
    @contextmanager
    def scope():
        with wire([row], data) as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: now) as src:
            assert src.load()
            evidence = src.detail(row['id'])
            assert evidence is not None, src.errors
            yield module, evidence, src, requests
            assert all(request[0] == 'GET' for request in requests)
    return scope()


def test_current_observation_separates_reports_liveness_and_semantic_sources(current):
    with acquire(current) as (module, e, src, requests):
        observation = module.observe_card(e, current[5])
        assert observation['card'] == e.card['id']
        assert observation['run_id'] == 'r1'
        assert observation['last_board_report_at'] == current[5] - 4 * 3600
        assert observation['comments'] == () and observation['events'] == ()
        assert observation['runtime_liveness_at'] == current[5] - 30
        assert observation['session_progress'] == 'unavailable'
        assert observation['process_progress'] == 'unavailable'
        assert observation['prediction'] == 'unavailable'
        assert 'comment_count' not in observation
        assert 'last_message_id' not in observation


def test_existing_exact_run_visibility_finding_is_preserved(current):
    with acquire(current) as (module, e, src, requests):
        found, refusal = module.diagnose(e, src, {'BS-no-progress'}, current[5])
        assert refusal is None and len(found) == 1
        f = found[0]
        assert f['variant'] == 'runtime_unverified'
        assert f['evidence']['runtime_progress'] == 'unknown'
        assert f['fix']['commands'] == []
        assert not {'snapshot', 'misses', 'rearm_at'} & f['evidence'].keys()
        helper = sys.modules['_session_repair_current_scan']
        assert (found, refusal) == helper.diagnose(e, src, {'BS-no-progress'}, current[5])


@pytest.mark.parametrize('report', ['comment', 'own_comment', 'system_comment', 'phase', 'credit', 'unknown', 'bare_update'])
def test_board_reports_are_not_semantic_session_progress_or_breaker_counts(current, report):
    module, C, wire, live, comment, now, iso = current
    row, data = live(8 * 3600)
    row['circuit_breaker']['comment_count'] = 19
    if 'comment' in report:
        data['comments'] = [comment(now - 90, cid=7, body='[session-repair] observation' if report == 'own_comment' else 'report',
                                    author_kind='system' if report == 'system_comment' else 'agent')]
    elif report == 'bare_update':
        row['updated_at'] = iso(now - 90)
    else:
        kind = {'phase': 'run.phase_changed', 'credit': 'card.progress_credit', 'unknown': 'unknown.producer'}[report]
        data['events'] = [{'id': 9, 'run_id': 'r1', 'kind': kind, 'actor': 'worker', 'payload': {}, 'created_at': iso(now - 90)}]
    with acquire(current, row, data) as (module, e, src, requests):
        observation = module.observe_card(e, now)
        assert observation['last_board_report_at'] == now - 90
        assert observation['session_progress'] == 'unavailable'
        assert observation['process_progress'] == 'unavailable'
        assert 'comment_count' not in observation
        assert module.diagnose(e, src, {'BS-no-progress'}, now) == ([], None)
        assert e.circuit_breaker['comment_count'] == 19


@pytest.mark.parametrize('changes,reason', [
    ({'holds': [{'kind': 'spend'}]}, 'held'),
    ({'budget': {'exceeded': True}}, 'budget'),
    ({'circuit_breaker': {'tripped': True}}, 'circuit_breaker'),
    ({'unmet_dependencies': 1}, 'dependency'),
    ({'admission_hold': {'reason': 'quota'}}, 'admission_hold'),
    ({'metadata': {'no_followup': True}}, 'metadata_uninterpreted'),
    ({'blocking_question': 'approve'}, 'decision'),
])
def test_current_diagnosis_preserves_all_actionability_refusals(current, changes, reason):
    row, data = current[3]()
    row.update(changes)
    with acquire(current, row, data) as (module, e, src, requests):
        assert module.diagnose(e, src, {'BS-no-progress'}, current[5]) == ([], reason)


@pytest.mark.parametrize('change', ['run', 'worker', 'lease', 'heartbeat', 'stale', 'wait'])
def test_current_run_custody_fences_are_not_bypassed_by_progress_module(current, change):
    row, data = current[3]()
    run = data['runs'][0]
    if change == 'run': run['id'] = 'other'
    if change == 'worker': run['worker_id'] = 'other'
    if change == 'lease': run['lease_expires_at'] = current[6](current[5] + 61)
    if change == 'heartbeat': row['last_heartbeat_at'] = current[6](current[5] - 31)
    if change == 'wait': row['waits'] = [{'kind': 'ci'}]
    with acquire(current, row, data) as (module, e, src, requests):
        now = current[5] + (31 if change == 'stale' else 0)
        found, refusal = module.diagnose(e, src, {'BS-no-progress'}, now)
        assert not found and refusal


@pytest.mark.parametrize('status', ['ready', 'todo', 'review', 'scheduled', 'triage'])
def test_no_session_reader_is_not_empty_healthy_nonrunning_input(current, status):
    from test_canonical_sources import card
    from test_current_scan import detail
    row = card(status=status)
    with acquire(current, row, detail(row)) as (module, e, src, requests):
        assert module.diagnose(e, src, {'BS-no-progress'}, current[5]) == ([], 'semantic_progress_source_unavailable')
        observation = module.observe_card(e, current[5])
        assert observation['runtime_liveness_at'] is None
        assert observation['session_progress'] == 'unavailable'
        assert observation['process_progress'] == 'unavailable'


def test_source_failure_after_positive_observation_refuses_module_output(current):
    with acquire(current) as (module, e, src, requests):
        assert module.diagnose(e, src, {'BS-no-progress'}, current[5])[0]
        src.close()
        assert module.diagnose(e, src, {'BS-no-progress'}, current[5]) == ([], 'canonical_progress_source_unavailable')


def test_no_predictions_or_miss_rearm_from_legacy_snapshot(current, tmp_path):
    from sr_helpers import load
    old = load('_sr_legacy_progress_boundary', ROOT / 'progress.py')
    old.persist({'owned': {'version': old.VERSION, 'chat': 'owned', 'at': current[5],
                          'cards': {}, 'processes': {}, 'misses': 900}}, tmp_path, now=0)
    before = (tmp_path / 'state/session-progress/owned.json').read_bytes()
    with acquire(current) as (module, e, src, requests):
        assert module.diagnose(e, src, {'BS-no-progress'}, current[5])[0]
        assert module.observe_card(e, current[5])['prediction'] == 'unavailable'
    assert (tmp_path / 'state/session-progress/owned.json').read_bytes() == before
