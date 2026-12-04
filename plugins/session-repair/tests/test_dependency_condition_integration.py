"""Manual dependency-held investigation never grants execution eligibility."""
import copy
import pytest
pytest.importorskip('hermes_cli.control_plane')
from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
from test_current_producer_wait import producer
from test_current_scan import NOW, iso, detail
from test_canonical_sources import card


def held_case(kind='ci', parent_status='running'):
    row, data = producer(kind)
    row['unmet_dependencies'] = 1
    data['dependencies'] = ['t_parent']
    parent = card(id='t_parent', status=parent_status, updated_at=iso(NOW-7200))
    if parent_status == 'archived':
        parent['completed_at'] = iso(NOW-7200)
        parent['holds'] = [{'kind': 'human_decision'}]
    return [row, parent], {row['id']: data, parent['id']: detail(parent)}


def investigation(rows, details, now=NOW):
    return current_wire_scan(rows, details, ['BS-long-wait'], now=now)


@pytest.mark.parametrize('kind', ['ci', 'deploy'])
@pytest.mark.parametrize('parent_status', ['running', 'archived'])
def test_dependency_held_backstop_is_manual_condition_investigation(kind, parent_status):
    rows, ds = held_case(kind, parent_status)
    before = copy.deepcopy((rows, ds))
    out = investigation(rows, ds)
    f, = out['findings']
    assert f['variant'] == 'dependency_condition_unverified'
    assert f['evidence']['dependency_held'] is True
    assert f['evidence']['unmet_dependencies'] == 1
    assert f['evidence']['producer_state'] == 'unobserved'
    assert out['refusals'] == {'t_owned': 'dependency'}
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    assert 'without resuming owner' in f['fix']['action']
    assert (rows, ds) == before
    assert_manual_nudge_refused(load('_sr_dep_nudge', PLUGIN/'nudge.py'), f)


@pytest.mark.parametrize('change', ['hold', 'budget', 'breaker', 'admission', 'decision',
    'choices', 'current_run', 'lease_owner', 'lease_expiry', 'spend', 'stop',
    'metadata_deadline', 'metadata_target', 'new_lease', 'new_run', 'recent',
    'future', 'predicate', 'missing_episode', 'retired_receipt', 'target_card'])
def test_dependency_never_hides_another_guard(change):
    rows, ds = held_case()
    row, data = rows[0], ds['t_owned']
    w, ev = row['waits'][0], data['events'][0]
    if change == 'hold': row['holds'] = [{'kind':'human_decision'}]
    if change == 'budget': row['budget']['exceeded'] = True
    if change == 'breaker': row['circuit_breaker']['tripped'] = True
    if change == 'admission': row['admission_hold'] = {'reason':'cooldown'}
    if change == 'decision': row['blocking_question'] = 'approval'
    if change == 'choices': row['blocking_choices'] = ['approve', 'deny']
    if change == 'current_run': row['current_run_id'] = 'live'
    if change == 'lease_owner': row['lease_owner'] = 'worker'
    if change == 'lease_expiry': row['lease_expires_at'] = iso(NOW+100)
    if change == 'spend': row['metadata']['spend'] = {'approved':False}
    if change == 'stop': row['metadata']['no_followup'] = True
    if change == 'metadata_deadline': row['metadata']['scheduled_until'] = iso(NOW-3601)
    if change == 'metadata_target': row['metadata']['wait']['target'] = 'other'
    if change == 'new_lease': data['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-3000)})
    if change == 'new_run': data['runs'].append({'id':'new','status':'done','started_at':iso(NOW-6000),'ended_at':iso(NOW-5000),'last_heartbeat_at':iso(NOW-5100),'lease_expires_at':iso(NOW-5010)})
    if change == 'recent': row['updated_at'] = iso(NOW-1)
    if change == 'future': row['updated_at'] = iso(NOW+1)
    if change == 'predicate': w['predicate']['wake_check'] = 'never_execute.py'
    if change == 'missing_episode': data['events'] = []
    if change == 'retired_receipt': data['events'].append({'id':21,'kind':'condition_met','payload':{},'created_at':iso(NOW-3000)})
    if change == 'target_card':
        # No reuse of the external branch to waive target-side custody.
        w['kind'] = ev['payload']['kind'] = 'card_state'
        w['target_card_id'] = ev['payload']['target_card_id'] = 't_parent'
        w['predicate'] = {'card_id':'t_parent'}
        row['metadata']['wait'] = {'kind':'card_state','target':w['target']}
        row['metadata']['wake_on_card'] = dict(w['predicate'])
    assert investigation(rows, ds)['findings'] == []


def test_later_acquisition_failure_clears_dependency_condition_finding():
    rows, ds = held_case()
    other, other_data = producer('deploy')
    other['id'] = 't_other'
    other['waits'][0]['card_id'] = other['id']
    rows.append(other)
    ds[other['id']] = other_data
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW,
                            failures={'/v1/cards/t_other':503})
    assert out['findings'] == []
    assert out['coverage']['BS-long-wait'] == 'unavailable'
    assert out['error_count']
