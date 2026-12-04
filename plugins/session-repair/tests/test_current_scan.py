"""Production current-source rule entry, authenticated wire, and fail-closed coverage."""
import copy
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from sr_helpers import load, PLUGIN

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW

S = load('_sr_current_entry_test', PLUGIN / 'scan.py')


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def detail(row, *, runs=None, events=None, dependencies=None, comments=None):
    return {'card': row, 'actionability_fence_version': 1, 'runs_complete': True,
            'runs': runs or [], 'events': events or [], 'dependencies': dependencies or [],
            'comments': [] if comments is None else comments}


def clock():
    w = {'id': 'clock-episode', 'card_id': 't_owned', 'state': 'waiting', 'kind': 'clock',
         'target': None, 'wake_deadline_at': iso(NOW - 3600), 'target_card_id': None,
         'repo': None, 'pr_number': None, 'git_sha': None, 'gh_run_id': None,
         'probe_name': None, 'predicate': {}, 'note': 'wait until deadline', 'created_at': iso(NOW - 7200)}
    row = card(waits=[w], updated_at=iso(NOW - 7200), metadata={
        'aurora_native': True, 'scheduled_until': w['wake_deadline_at'],
        'schedule_reason': w['note'], 'wait': {'kind': 'clock'}})
    event = {'id': 20, 'run_id': None, 'kind': 'card.wait_created', 'actor': 'agent',
             'payload': {'wait_id': w['id'], 'kind': 'clock', 'wake_deadline_at': w['wake_deadline_at']},
             'created_at': w['created_at']}
    return row, detail(row, events=[event])


def run_scan(row, d, rules, **kwargs):
    with wire([row], d, **kwargs) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            result = S.current_scan(rules=rules, source=src, now=NOW)
        assert all(r[0] == 'GET' for r in requests)
        return result


def test_typed_clock_deadline_is_investigation_not_wake_authority():
    row, d = clock()
    result = run_scan(row, d, ['BS-overdue-wake'])
    assert result['error_count'] == 0 and not result['refusals']
    f, = result['findings']
    assert f['id'] == 'BS-overdue-wake' and f['evidence']['wait_id'] == 'clock-episode'
    assert f['fix']['kind'] == 'card' and not f['fix']['commands']
    assert f['evidence']['source'] == 'canonical_cp'
    assert f['fingerprint'] == S.Finding('BS-overdue-wake', row['id'], 'default',
        row['owning_session_id'], '', '', {}, {}).fingerprint


@pytest.mark.parametrize('change', ['hold', 'budget', 'breaker', 'dependency', 'decision', 'lease', 'spend_metadata', 'stop_metadata'])
def test_canonical_clock_retains_every_authority_refusal(change):
    row, d = clock()
    if change == 'hold': row['holds'] = [{'kind': 'human_decision', 'clear_authority': 'human'}]
    if change == 'budget': row['budget']['exceeded'] = True
    if change == 'breaker': row['circuit_breaker']['tripped'] = True
    if change == 'dependency': row['unmet_dependencies'] = 1
    if change == 'decision': row['blocking_question'] = 'approve?'
    if change == 'lease': row['current_run_id'] = 'active-run'
    if change == 'spend_metadata': row['metadata']['spend'] = {'approved': False}
    if change == 'stop_metadata': row['metadata']['no_followup'] = True
    result = run_scan(row, d, ['BS-overdue-wake'])
    assert not result['findings'] and result['refusals']


@pytest.mark.parametrize('change', ['predicate', 'kind', 'target', 'event_id', 'event_kind', 'event_deadline', 'future', 'new_lease', 'metadata_deadline', 'metadata_wait', 'metadata_native'])
def test_clock_never_reinterprets_producer_or_malformed_episode(change):
    row, d = clock()
    w, ev = row['waits'][0], d['events'][0]
    if change == 'predicate': w['predicate'] = {'wake_check': 'do-not-execute'}
    if change == 'kind': w['kind'] = 'ci'
    if change == 'target': w['target'] = 'owner-target:job'
    if change == 'event_id': ev['payload']['wait_id'] = 'other-episode'
    if change == 'event_kind': ev['payload']['kind'] = 'ci'
    if change == 'event_deadline': ev['payload']['wake_deadline_at'] = iso(NOW - 3601)
    if change == 'future': ev['created_at'] = iso(NOW + 1)
    if change == 'new_lease': d['events'].append({'id': 21, 'kind': 'lease.claimed', 'payload': {}, 'created_at': iso(NOW-100)})
    if change == 'metadata_deadline': row['metadata']['scheduled_until'] = iso(NOW-9999)
    if change == 'metadata_wait': row['metadata']['wait']['kind'] = 'ci'
    if change == 'metadata_native': row['metadata']['aurora_native'] = False
    result = run_scan(row, d, ['BS-overdue-wake'])
    assert not result['findings']
    assert result['error_count'] or result['refusals']


@pytest.mark.parametrize('age,expected', [(1799, False), (1800, True), (1801, True)])
def test_clock_deadline_boundary(age, expected):
    row, d = clock()
    row['waits'][0]['wake_deadline_at'] = iso(NOW-age)
    row['metadata']['scheduled_until'] = iso(NOW-age)
    d['events'][0]['payload']['wake_deadline_at'] = iso(NOW-age)
    result = run_scan(row, d, ['BS-overdue-wake'])
    assert bool(result['findings']) is expected


@pytest.mark.parametrize('age,expected', [(3599, False), (3600, True), (7200, True)])
def test_review_is_current_idle_manual_diagnosis_without_dispatch_command(age, expected):
    row = card(status='review', updated_at=iso(NOW-age))
    result = run_scan(row, detail(row), ['BS-review-no-reviewer'])
    assert bool(result['findings']) is expected
    assert not result['error_count']
    if expected: assert not result['findings'][0]['fix']['commands']


def running():
    row = card(status='running', current_run_id='r1', lease_owner='worker',
               lease_expires_at=iso(NOW-400), last_heartbeat_at=iso(NOW-500), updated_at=iso(NOW-7200))
    run = {'id': 'r1', 'worker_id': 'worker', 'status': 'running', 'started_at': iso(NOW-7200),
           'last_heartbeat_at': iso(NOW-500), 'lease_expires_at': row['lease_expires_at'], 'ended_at': None}
    return row, detail(row, runs=[run])


def test_stuck_run_reads_exact_run_and_expired_lease_without_reclaim():
    row, d = running()
    result = run_scan(row, d, ['BS-stuck-run'])
    f, = result['findings']
    assert f['variant'] == 'lease_expired' and f['evidence']['run_id'] == 'r1'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


@pytest.mark.parametrize('change', ['run_id', 'worker', 'expiry', 'future_heartbeat', 'pre_admission_heartbeat', 'second_run', 'held', 'budget', 'metadata_native'])
def test_run_custody_uncertainty_never_authorizes_reclamation(change):
    row, d = running()
    if change == 'run_id': d['runs'][0]['id'] = 'foreign-run'
    if change == 'worker': d['runs'][0]['worker_id'] = 'foreign-worker'
    if change == 'expiry': d['runs'][0]['lease_expires_at'] = iso(NOW-401)
    if change == 'future_heartbeat': d['runs'][0]['last_heartbeat_at'] = iso(NOW+1)
    if change == 'pre_admission_heartbeat': d['runs'][0]['last_heartbeat_at'] = iso(NOW-7201)
    if change == 'metadata_native': row['metadata']['aurora_native'] = False
    if change == 'second_run': d['runs'].append({**d['runs'][0], 'id': 'r2'})
    if change == 'held': row['holds'] = [{'kind': 'human_decision'}]
    if change == 'budget': row['budget']['exceeded'] = True
    result = run_scan(row, d, ['BS-stuck-run'])
    assert not result['findings'] and (result['error_count'] or result['refusals'])


def test_all_parent_states_use_current_cp_terminal_semantics_including_cancelled():
    child = card(status='todo', updated_at=iso(NOW-7200))
    parent = card(id='t_parent', status='cancelled', completed_at=iso(NOW-700), updated_at=iso(NOW-700))
    ds = {'t_owned': detail(child, dependencies=['t_parent']), 't_parent': detail(parent)}
    with wire([child, parent], details=ds) as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        result = S.current_scan(rules=['BS-parent-done'], source=src, now=NOW)
        assert len(result['findings']) == 1 and not result['error_count']
        assert result['findings'][0]['evidence']['dependencies'] == ['t_parent']
        assert all(r[0] == 'GET' for r in requests)


def test_auth_failure_and_missing_history_are_visible_not_empty_success():
    row, d = clock()
    result = run_scan(row, d, ['BS-overdue-wake'], authorized=False)
    assert not result['findings'] and result['error_count']
    d['runs_complete'] = False
    result = run_scan(row, d, ['BS-overdue-wake'])
    assert not result['findings'] and result['error_count']


def test_default_scan_uses_current_entry_not_local_panel_or_sql(monkeypatch):
    monkeypatch.setattr(S, 'Sources', lambda *a, **k: pytest.fail('legacy source opened'))
    monkeypatch.setattr(S, 'current_scan', lambda **kw: {'current': kw})
    assert S.scan(rules=['BS-overdue-wake']) == {'current': {'rules': ['BS-overdue-wake']}}


def test_supported_guard_rules_not_blanket_retired_and_other_ports_visible_unavailable():
    row, d = clock()
    result = run_scan(row, d, S.RULES)
    assert result['coverage']['BS-overdue-wake'] == 'supported'
    assert result['coverage']['BS-long-wait'] == 'partial'
    assert result['coverage']['BS-quiet-chat'] == 'retired'
    assert result['error_count'] and any(x['where'] == 'BS-no-progress' for x in result['errors'])


@pytest.mark.parametrize('end_delta', [31, -1])
def test_findings_expire_before_scan_returns_even_when_diagnosis_was_fresh(end_delta):
    rules = load('_sr_current_freshness_test', PLUGIN / 'current_scan.py')
    row, d = clock()
    readings = iter((NOW, NOW, NOW + end_delta))
    with wire([row], d) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        result = rules.scan(C, ['BS-overdue-wake'], {}, source=src, clock=lambda: next(readings))
        assert not result['findings'] and result['error_count']
        assert 'stale before scan completion' in result['errors'][0]['error']


def test_canonical_findings_cannot_enter_legacy_revalidation_or_atomic_wake():
    n = load('_sr_current_nudge_boundary', PLUGIN / 'nudge.py')
    row, d = clock()
    f, = run_scan(row, d, ['BS-overdue-wake'])['findings']
    forbidden = SimpleNamespace(Sources=lambda: pytest.fail('legacy SQL scope opened'))
    assert n.fresh(forbidden, f) == (None, None)
    assert n.wake_owner(forbidden, None, f, {}, '')['outcome'] == 'wake_refused'
