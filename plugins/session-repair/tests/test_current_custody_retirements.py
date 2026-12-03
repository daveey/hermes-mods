"""Finite unexplained-custody slice; current observations never confer authority.

Wire controls use the real core HTTP client against disposable loopback only.
Retirement and lazy-loading controls run without core as well.
"""
import copy
import sys
from types import SimpleNamespace

import pytest
from sr_helpers import PLUGIN, load

RULE = 'BS-unexplained-wait'


def rules():
    return load('_sr_custody_rules_test', PLUGIN / 'unexplained_rules.py')


def test_capabilities_name_exact_rule_and_preserve_unavailable_not_retired():
    cap = rules().CAPABILITIES
    assert set(cap) == {RULE}
    assert cap[RULE]['status'] == 'partial'
    assert cap[RULE]['supported'] == ('orphan_dependency',)
    assert set(cap[RULE]['unavailable']) == {
        'no_reason', 'invalid_human_request', 'agent_owned_stalled', 'triage'}
    assert set(cap[RULE]['retired']) == {
        'outcome_live_work', 'board_replica_reassessment',
        'session_state_v2_obligation_rehome'}
    assert all(cap[RULE]['reasons'].get(k) for k in (
        *cap[RULE]['unavailable'], *cap[RULE]['retired']))


def test_module_import_does_not_load_current_helpers_or_open_sources(monkeypatch):
    monkeypatch.delitem(sys.modules, '_session_repair_current_scan', raising=False)
    rules()
    assert '_session_repair_current_scan' not in sys.modules


@pytest.fixture
def current():
    pytest.importorskip('hermes_cli.control_plane')
    from test_canonical_sources import C, card, wire, NOW
    from test_current_scan import detail, iso
    module = rules()

    def run(*, changes=None, histories=None, at=None, clock=None, wanted=None,
            source_change=None):
        row = card(status='blocked', block_kind='dependency',
                   blocked_at=iso(NOW-7200), last_error=None,
                   updated_at=iso(NOW-7200))
        row.update(changes or {})
        data = detail(row, **(histories or {}))
        initial = copy.deepcopy(row)
        before = copy.deepcopy((row, data))
        with wire([initial], data) as (client, requests):
            with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
                loaded = src.load()
                e = src.detail(row['id']) if loaded else None
                if e is None:
                    assert src.errors
                    result = ([], 'source_unavailable')
                else:
                    if source_change:
                        source_change(src)
                    result = module.diagnose(e, src, {RULE} if wanted is None else wanted,
                                             NOW if at is None else at, clock=clock)
                assert all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)
        assert (row, data) == before
        return result
    return SimpleNamespace(run=run, now=NOW, iso=iso, module=module)


def test_orphan_dependency_is_distinct_from_historical_no_reason(current):
    found, why = current.run()
    f, = found
    assert why is None and f['variant'] == 'orphan_dependency'
    assert f['fingerprint'] == RULE + ':default/t_owned'
    assert f['evidence']['source'] == 'canonical_cp'
    assert f['fix']['commands'] == [] and f['fix']['kind'] == 'card'
    assert 'release' in f['fix']['why']


@pytest.mark.parametrize('changes,reason', [
    ({'block_kind':'human'}, 'block_kind_owned_or_uninterpreted'),
    ({'block_kind':'owning_session'}, 'block_kind_owned_or_uninterpreted'),
    ({'status':'triage'}, 'triage_custody_unavailable'),
    ({'block_kind':'human','blocking_question':'','blocking_choices':[]},
     'block_kind_owned_or_uninterpreted'),
    ({'block_kind':'human','metadata':{'aurora_native':True,'human_request':{'broken':True}}},
     'metadata_uninterpreted'),
    ({'blocking_question':'Needs human', 'blocking_choices':[]}, 'decision'),
    ({'blocking_question':'', 'blocking_choices':[{'malformed':True}]}, 'decision'),
    ({'holds':[{'kind':'human_decision','clear_authority':'human'}]}, 'held'),
    ({'holds':[{'kind':'transient','clear_authority':'owning_session'}]}, 'held'),
    ({'budget':{'exceeded':True}}, 'budget'),
    ({'circuit_breaker':{'tripped':True}}, 'circuit_breaker'),
    ({'unmet_dependencies':1}, 'dependency'),
    ({'admission_hold':{'reason':'quota'}}, 'admission_hold'),
    ({'metadata':{'aurora_native':True,'spend':{'approved':False}}}, 'metadata_uninterpreted'),
    ({'metadata':{'aurora_native':True,'no_followup':True}}, 'metadata_uninterpreted'),
    ({'current_run_id':'run-new'}, 'execution_owned'),
    ({'lease_owner':'worker-new'}, 'execution_owned'),
    ({'lease_expires_at':'2033-05-18T03:33:19+00:00'}, 'lease_snapshot_unowned'),
    ({'waits':[{'id':'waiting','state':'waiting','kind':'ci'}]}, 'wait_present'),
])
def test_current_custody_refusals_do_not_expire_with_old_block(current, changes, reason):
    assert current.run(changes=changes) == ([], reason)


def test_projected_null_is_not_a_canonical_no_reason_positive(current):
    # Actual CP _card_to_dict maps raw NULL+unmet=0 to human (prior projection
    # witness is retained in evidence76). NULL here is corruption injection,
    # never a claim that the canonical producer emits an unowned NULL block.
    assert current.run(changes={'block_kind':None}) == ([], 'source_unavailable')


@pytest.mark.parametrize('reason', ['documented producer refusal', '   '])
def test_reason_uses_current_last_error_not_legacy_park_payload(current, reason):
    found, why = current.run(changes={'last_error':reason})
    assert why is None
    assert bool(found) is (not reason.strip())


@pytest.mark.parametrize('age,positive', [(1799,False), (1800,True), (1801,True)])
def test_exact_orphan_grace_boundary(current, age, positive):
    stamp = current.iso(current.now-age)
    found, why = current.run(changes={'blocked_at':stamp,'updated_at':stamp})
    assert why is None and bool(found) is positive


def test_live_run_history_preserves_custody_without_card_lease(current):
    run = {'id':'live','status':'running','started_at':current.iso(current.now-600),
           'last_heartbeat_at':current.iso(current.now-60),
           'lease_expires_at':current.iso(current.now+60),'ended_at':None}
    assert current.run(histories={'runs':[run]}) == ([], 'history_execution_owned')


def test_recorded_dependency_never_becomes_orphan_even_when_unmet_is_zero(current):
    assert current.run(histories={'dependencies':['t_terminal']}) == ([], 'dependency_workflow')


@pytest.mark.parametrize('field', ['updated_at','blocked_at'])
def test_own_episode_not_older_park_dates_the_manual_diagnosis(current, field):
    assert current.run(changes={field:current.iso(current.now-1799)}) == ([], None)


@pytest.mark.parametrize('history', ['comments','events','runs'])
def test_new_activity_never_inherits_age_from_block(current, history):
    at = current.iso(current.now-60)
    if history == 'comments':
        value = [{'id':1, 'author':'owner', 'author_kind':'agent',
                  'body':'owner report', 'created_at':at}]
    elif history == 'events':
        value = [{'id':1,'kind':'card.updated','payload':{},'created_at':at}]
    else:
        value = [{'id':'r','status':'released','started_at':current.iso(current.now-600),
                  'ended_at':at,'last_heartbeat_at':at,
                  'lease_expires_at':current.iso(current.now+60)}]
    assert current.run(histories={history:value}) == ([], None)


@pytest.mark.parametrize('at_offset', [-1,31])
def test_stale_or_rollback_evidence_refuses(current, at_offset):
    assert current.run(at=current.now+at_offset) == ([], 'source_stale')


def test_post_diagnosis_clock_rechecks_observation_freshness(current):
    assert current.run(clock=lambda:current.now+31) == ([], 'source_stale')


@pytest.mark.parametrize('change', [
    lambda src: setattr(src, 'complete', False),
    lambda src: src.errors.append({'where':'later detail','error':'unavailable'}),
    lambda src: src.close(),
], ids=['incomplete','later-error','closed'])
def test_qualified_source_required_even_for_previously_valid_evidence(current, change):
    assert current.run(source_change=change) == ([], 'source_unavailable')


def test_unselected_rule_does_not_touch_evidence_or_source():
    class NoIO:
        def __getattr__(self, key):
            raise AssertionError(key)
    assert rules().diagnose(NoIO(), NoIO(), {'BS-parent-done'}, 0) == ([], None)


def test_nonblocked_status_does_not_emit_other_rules(current):
    assert current.run(changes={'status':'review'}) == ([], None)


class NoIO:
    def __getattr__(self, name):
        raise AssertionError('retired path touched ' + name)


def test_retired_outcome_live_work_is_no_io_no_obligation_or_authority():
    scan = load('_sr_custody_retired_outcome', PLUGIN / 'scan.py')
    src = scan.Sources.__new__(scan.Sources)
    src.readers = NoIO()
    assert src.outcome_rows() == []
    assert src.chat_obligations('retired-owner') is True
    assert scan.quiet_chat_findings(NoIO(), only='retired-owner') == []
    assert 'outcome_live_work' in scan.RETIRED_PATHS


def test_retired_board_replica_rehome_is_no_io_no_age_exemption():
    scan = load('_sr_custody_retired_board', PLUGIN / 'scan.py')
    assert scan.canonical_age_reassessment(NoIO(), NoIO(), {}, {}, {}) is False
    assert 'board_replica_reassessment' in scan.RETIRED_PATHS


def test_retired_session_state_v2_is_no_io_no_rehome_or_finding():
    scan = load('_sr_custody_retired_v2', PLUGIN / 'scan.py')
    assert scan.quiet_chat_findings(NoIO()) == []
    assert scan.canonical_age_reassessment(NoIO(), NoIO(), {}, {}, {}) is False
    assert 'session_state_v2_obligation_rehome' in scan.RETIRED_PATHS


def test_current_diagnosis_cannot_grant_atomic_nudge_release_or_receipt(current, tmp_path):
    f, = current.run()[0]
    nudge = load('_sr_custody_nudge', PLUGIN / 'nudge.py')
    assert nudge.fresh(NoIO(), f) == (None, None)
    result = nudge.wake_owner(NoIO(), NoIO(), f, NoIO(), 'no receipt')
    assert result == {'outcome':'wake_refused',
                      'reason':'canonical diagnostic has no atomic wake permit'}
    assert not {'comment_id','message_id','event_id','receipt'} & result.keys()
    assert f['fix']['commands'] == []
    tick = load('_sr_custody_tick_io', PLUGIN / 'run.py')
    (tmp_path / 'session-repair').mkdir()
    def no_exec(*args, **kwargs):
        pytest.fail('a current observation attempted product execution')
    actions, escalations, mode = nudge.process(
        [f], home=tmp_path, now=current.now, scan=NoIO(), runner=no_exec,
        argv=['never-execute'], read_json=tick._read_json,
        write_json=tick._write_json, append=tick._append, run_mode='live')
    assert mode == 'live' and not escalations
    assert actions == [{'fingerprint':f['fingerprint'], 'outcome':'moved_on', 'mode':'live'}]
    state = tick._read_json(tmp_path / 'session-repair' / 'nudges-live.json', None)
    assert state['sent'] == []
    assert state['fps'][f['fingerprint']] == {'times':[]}
