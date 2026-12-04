"""Current structural block observations are not hold-release authority.

CP aef6f070 state_projection.build_card_view projects all active holds and
waiting waits, blocked_at and last_error. leases.block_run creates structural
holds for human/owning-session blocks, not an agent-owned unblock permit.
"""
import copy
import pytest

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW
from test_current_scan import S, detail, iso

RULE = 'BS-unexplained-wait'


def case(*, age=3600, **changes):
    row = card(status='blocked', block_kind='dependency', blocked_at=iso(NOW-age), last_error=None,
               updated_at=iso(NOW-age))
    row.update(changes)
    return row, detail(row)


def run_case(row, data, *, at=NOW):
    before = copy.deepcopy((row, data))
    # Keep inventory independent of detail so changed-record tests cross the
    # actual list/detail source fence rather than mutating aliased fixture rows.
    with wire(copy.deepcopy([row]), data) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: at) as src:
            out = S.current_scan(rules=[RULE], source=src, now=at)
        assert requests and all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)
    assert (row, data) == before
    return out


def test_orphan_dependency_block_is_manual_diagnosis_with_partial_coverage():
    out = run_case(*case())
    f, = out['findings']
    assert f['id'] == RULE and f['variant'] == 'orphan_dependency'
    assert f['evidence']['waiting_s'] == 3600
    assert f['evidence']['blocked_at'] == iso(NOW-3600)
    assert f['evidence']['source'] == 'canonical_cp'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    assert out['coverage'][RULE] == 'partial'
    assert out['error_count'] and 'partial' in out['errors'][0]['error']


@pytest.mark.parametrize('age,expected', [(1799,False),(1800,True),(1801,True)])
def test_no_reason_preserves_own_30_minute_threshold(age, expected):
    out = run_case(*case(age=age))
    assert bool(out['findings']) is expected
    assert not out['refusals']


@pytest.mark.parametrize('kind,authority', [
    ('human_decision','human'), ('shared_wall','owning_session'),
    ('spend','human'), ('circuit_breaker','owning_session'),
    ('transient','owning_session'), ('future_unknown','system_watcher'),
])
def test_any_structural_hold_preserves_custody_even_when_old(kind, authority):
    row, data = case(age=30*3600)
    row['holds'] = [{'id':'hold-current','card_id':row['id'],'state':'active',
                     'kind':kind,'clear_authority':authority,'ask_id':'ask-current',
                     'details':{},'created_at':row['blocked_at']}]
    out = run_case(row, data)
    assert not out['findings'] and out['refusals'][row['id']] == 'held'


@pytest.mark.parametrize('changes', [
    {'budget':{'exceeded':True}}, {'circuit_breaker':{'tripped':True}},
    {'unmet_dependencies':1}, {'admission_hold':{'reason':'quota'}},
    {'blocking_question':'approve?'}, {'blocking_choices':[{'id':'yes'}]},
    {'current_run_id':'run-current'}, {'lease_owner':'worker-current'},
    {'lease_expires_at':iso(NOW-1)},
    {'metadata':{'aurora_native':True,'no_followup':True}},
    {'metadata':{'aurora_native':True,'spend':{'approved':False}}},
    {'metadata':{'aurora_native':False}},
    {'metadata':{'aurora_native':True,'human_request':{'action':'incomplete ask'}}},
    {'block_kind':'human'}, {'block_kind':'owning_session'},
    {'block_kind':'transient'}, {'block_kind':'future_unknown'},
    {'waits':[{'id':'wait-current','kind':'clock','state':'waiting'}]},
])
def test_no_reason_never_erases_authority_or_unknown_ownership(changes):
    out = run_case(*case(age=30*3600, **changes))
    assert not out['findings'] and out['refusals']


@pytest.mark.parametrize('value', [None, 'diagnostic error', '  refusal in error  '])
def test_error_is_a_reason_and_null_is_explicit_no_error(value):
    out = run_case(*case(last_error=value))
    assert bool(out['findings']) is (value is None)


@pytest.mark.parametrize('field,value', [
    ('blocked_at',None),('blocked_at','not-a-timestamp'),('blocked_at',iso(NOW+1)),
    ('last_error',{}),('last_error',False),
])
def test_malformed_reason_or_age_is_visible_not_a_reasonless_finding(field, value):
    out = run_case(*case(**{field:value}))
    assert not out['findings'] and out['error_count']


@pytest.mark.parametrize('field', ['blocked_at','last_error'])
def test_omitted_reason_projection_is_not_proof_of_absence(field):
    row, data = case()
    del row[field]
    out = run_case(row, data)
    assert not out['findings'] and any('projection' in e['error'] for e in out['errors'])


@pytest.mark.parametrize('activity', ['event','run_start','run_end','heartbeat','updated_at'])
def test_recent_activity_or_admission_cannot_inherit_old_park_age(activity):
    row, data = case(age=26*3600)
    if activity == 'event':
        data['events'] = [{'id':100,'kind':'card.updated','payload':{},'created_at':iso(NOW-300)}]
    elif activity == 'updated_at':
        row['updated_at'] = iso(NOW-300)
    else:
        run = {'id':'run-ended','worker_id':'worker','status':'released',
               'started_at':iso(NOW-25*3600),'ended_at':iso(NOW-24*3600),
               'last_heartbeat_at':iso(NOW-25*3600+60),'lease_expires_at':iso(NOW-24*3600+60)}
        if activity == 'run_start':
            run.update(started_at=iso(NOW-600),ended_at=iso(NOW-300),
                       last_heartbeat_at=iso(NOW-400),lease_expires_at=iso(NOW-200))
        elif activity == 'run_end':
            run['ended_at'] = iso(NOW-300)
        else:
            run['last_heartbeat_at'] = iso(NOW-300)
        data['runs'] = [run]
    out = run_case(row, data)
    assert not out['findings']


def test_live_unterminated_run_without_card_lease_is_still_owned():
    row, data = case()
    data['runs'] = [{'id':'run-current','status':'running','started_at':iso(NOW-7200),
                     'last_heartbeat_at':iso(NOW-60),'lease_expires_at':iso(NOW+60)}]
    out = run_case(row, data)
    assert not out['findings'] and out['refusals'][row['id']] == 'history_execution_owned'


def test_known_dependency_even_if_finished_is_not_unexplained_block():
    row, data = case()
    data['dependencies'] = ['t_dependency']
    out = run_case(row, data)
    assert not out['findings'] and out['refusals'][row['id']] == 'dependency_workflow'


@pytest.mark.parametrize('failure', ['incomplete_history','changed_card','foreign_owner'])
def test_unqualified_source_cannot_publish_an_absence_diagnosis(failure):
    row, data = case()
    if failure == 'incomplete_history': data['runs_complete'] = False
    if failure == 'changed_card': data['card'] = {**row,'last_error':'new reason'}
    if failure == 'foreign_owner': row['owning_session_id'] = 'foreign'
    out = run_case(row, data)
    assert not out['findings']
    if failure != 'foreign_owner':
        assert out['coverage'][RULE] == 'unavailable' and out['error_count']


def test_raw_null_block_kind_is_not_a_canonical_unowned_projection():
    # Audited CP _card_to_dict normalizes raw NULL -> human when unmet=0.
    # The original tentative no_reason fixture was impossible on that wire.
    out = run_case(*case(block_kind=None))
    assert not out['findings'] and out['coverage'][RULE] == 'unavailable'
    assert any('custody projection' in e['error'] for e in out['errors'])


def test_projected_human_block_without_typed_hold_still_is_not_unowned():
    out = run_case(*case(block_kind='human', holds=[]))
    assert not out['findings'] and out['refusals']['t_owned'] == 'block_kind_owned_or_uninterpreted'


def test_new_triage_has_no_untyped_agent_owned_authority_port():
    # Current CP does not use SQLite wait-info's park-event vocabulary. No
    # guessing that a triage status means the agent owns or may release it.
    out = run_case(*case(status='triage', block_kind='transient'))
    assert not out['findings'] and out['coverage'][RULE] == 'partial'
