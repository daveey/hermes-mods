"""Current typed CI/deploy wait diagnosis is never a producer success/wake.

Wire fields follow CP state_projection.build_card_view_select's waiting-wait
projection, not the fuller structural_state.serialize_wait_row result.
"""
import copy
import pytest
from sr_helpers import PLUGIN, load
pytest.importorskip('hermes_cli.control_plane')
from test_current_scan import iso, detail, run_scan, NOW
from test_canonical_sources import card


def producer(kind='ci'):
    wait = {'id': 'producer-episode', 'card_id': 't_owned', 'state': 'waiting',
            'kind': kind, 'target': 'example-job:build', 'wake_deadline_at': iso(NOW-3600),
            'target_card_id': None, 'repo': None, 'pr_number': None, 'git_sha': None,
            'gh_run_id': None, 'probe_name': None, 'predicate': {}, 'note': 'wait for producer',
            'created_at': iso(NOW-7200)}
    row = card(waits=[wait], updated_at=iso(NOW-7200), metadata={
        'aurora_native': True, 'scheduled_until': wait['wake_deadline_at'],
        'schedule_reason': wait['note'], 'wait': {'kind': kind, 'target': wait['target']}})
    event = {'id': 20, 'run_id': None, 'kind': 'card.wait_created', 'actor': 'agent',
             'created_at': wait['created_at'], 'payload': {
                 'wait_id': wait['id'], 'kind': kind, 'wake_deadline_at': wait['wake_deadline_at'],
                 'target_card_id': None, 'repo': None, 'pr_number': None, 'git_sha': None,
                 'gh_run_id': None, 'probe_name': None, 'card_status': 'scheduled'}}
    return row, detail(row, events=[event])


@pytest.mark.parametrize('kind', ['ci', 'deploy'])
def test_typed_producer_backstop_is_manual_investigation_only(kind):
    row, d = producer(kind)
    out = run_scan(row, d, ['BS-long-wait', 'BS-overdue-wake'])
    assert out['error_count'] == 1 and not out['refusals']
    assert out['coverage']['BS-long-wait'] == 'partial'
    f, = out['findings']
    assert f['id'] == 'BS-long-wait' and f['variant'] == 'producer_backstop_overdue'
    assert f['evidence']['wait_id'] == 'producer-episode'
    assert f['evidence']['target'] == 'example-job:build'
    assert f['evidence']['producer_state'] == 'unobserved'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


@pytest.mark.parametrize('change', ['hold', 'budget', 'breaker', 'dependency', 'decision', 'lease',
    'spend', 'stop', 'foreign', 'kind', 'target', 'predicate', 'missing_field', 'satisfied',
    'wrong_episode', 'event_kind', 'event_time', 'new_lease', 'new_run', 'second_wait',
    'future_created', 'deadline_before_created', 'metadata_deadline', 'metadata_target',
    'event_target_field', 'typed_target', 'recent_event', 'recent_update', 'deadline_not_due'])
def test_uncertain_guarded_or_recent_producer_never_mints_finding(change):
    row, d = producer()
    w, ev = row['waits'][0], d['events'][0]
    if change == 'hold': row['holds'] = [{'kind': 'human_decision'}]
    if change == 'budget': row['budget']['exceeded'] = True
    if change == 'breaker': row['circuit_breaker']['tripped'] = True
    if change == 'dependency': row['unmet_dependencies'] = 1
    if change == 'decision': row['blocking_question'] = 'approval'
    if change == 'lease': row['current_run_id'] = 'live'
    if change == 'spend': row['metadata']['spend'] = {'approved': False}
    if change == 'stop': row['metadata']['no_followup'] = True
    if change == 'foreign': row['owning_session_id'] = 'foreign'
    if change == 'kind': w['kind'] = 'named_probe'
    if change == 'target': w['target'] = ''
    if change == 'predicate': w['predicate']['wake_check'] = 'must-not-run'
    if change == 'missing_field': del w['target_card_id']
    if change == 'satisfied': w['satisfied_at'] = iso(NOW-100)
    if change == 'wrong_episode': ev['payload']['wait_id'] = 'old-episode'
    if change == 'event_kind': ev['payload']['kind'] = 'deploy'
    if change == 'event_time': ev['created_at'] = iso(NOW+1)  # future is invalid; PostgreSQL txn-start before Python is valid
    if change == 'new_lease': d['events'].append({'id': 21, 'kind': 'lease.claimed', 'payload': {}, 'created_at': iso(NOW-3000)})
    if change == 'new_run': d['runs'].append({'id': 'new', 'status': 'done', 'started_at': iso(NOW-6000), 'ended_at': iso(NOW-5000),
        'last_heartbeat_at': iso(NOW-5100), 'lease_expires_at': iso(NOW-5010)})
    if change == 'second_wait': row['waits'].append(copy.deepcopy(w))
    if change == 'future_created': w['created_at'] = iso(NOW+1)
    if change == 'deadline_before_created': w['wake_deadline_at'] = iso(NOW-8000)
    if change == 'metadata_deadline': row['metadata']['scheduled_until'] = iso(NOW-3601)
    if change == 'metadata_target': row['metadata']['wait']['target'] = 'other'
    if change == 'event_target_field': ev['payload']['repo'] = 'other/repo'
    if change == 'typed_target': w['repo'] = 'other/repo'
    if change == 'recent_event': d['events'].append({'id': 21, 'kind': 'card.updated', 'payload': {}, 'created_at': iso(NOW-1)})
    if change == 'recent_update': row['updated_at'] = iso(NOW-1)
    if change == 'deadline_not_due':
        w['wake_deadline_at'] = row['metadata']['scheduled_until'] = ev['payload']['wake_deadline_at'] = iso(NOW+100)
    out = run_scan(row, d, ['BS-long-wait'])
    assert not out['findings']


@pytest.mark.parametrize('age,expected', [(2699, False), (2700, True), (2701, True)])
def test_producer_silence_threshold_is_not_replaced_by_deadline_alone(age, expected):
    row, d = producer()
    row['updated_at'] = iso(NOW-age)
    out = run_scan(row, d, ['BS-long-wait'])
    assert bool(out['findings']) is expected


def test_pure_clock_stays_owned_by_overdue_rule():
    from test_current_scan import clock
    row, d = clock()
    out = run_scan(row, d, ['BS-long-wait'])
    assert not out['findings'] and out['error_count'] == 1
    assert out['coverage']['BS-long-wait'] == 'partial'
