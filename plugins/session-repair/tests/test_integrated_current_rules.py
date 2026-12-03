"""Integrated scanner dispatch over actual authenticated canonical GET readers."""
import copy
import pytest
from sr_helpers import load, PLUGIN

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW
from test_current_scan import S, detail, iso, clock, run_scan


def test_all_committed_module_capabilities_are_visible_and_partial():
    row = card(status='todo')
    wanted = ['BS-ready-worker-free', 'BS-broken-chain', 'BS-long-wait',
              'BS-no-progress', 'BS-unexplained-wait']
    out = run_scan(row, detail(row), wanted)
    assert out['coverage'] == dict.fromkeys(wanted, 'partial')
    assert out['error_count'] == 5
    assert not out['findings']


def test_production_entry_dispatches_ready_observation_without_claim_authority():
    from test_current_ready_chain import admission
    row = card(status='ready', updated_at=iso(NOW-7200),
               admission_hold=admission('t_owned', NOW))
    out = run_scan(row, detail(row), ['BS-ready-worker-free'])
    f, = out['findings']
    assert f['variant'] == 'pending_claim_observation'
    assert f['evidence']['claim_eligibility'] == 'unknown'
    assert f['fix']['commands'] == []
    assert out['coverage']['BS-ready-worker-free'] == 'partial'


def test_production_entry_dispatches_bounded_dependency_cycle():
    rows = [card(id='t_a', status='blocked', block_kind='dependency', unmet_dependencies=1),
            card(id='t_b', status='blocked', block_kind='dependency', unmet_dependencies=1)]
    ds = {'t_a': detail(rows[0], dependencies=['t_b']),
          't_b': detail(rows[1], dependencies=['t_a'])}
    with wire(rows, details=ds) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            out = S.current_scan(rules=['BS-broken-chain'], source=src, now=NOW)
    assert len(out['findings']) == 2
    assert {f['variant'] for f in out['findings']} == {'cycle'}
    assert all(f['fix']['commands'] == [] for f in out['findings'])
    assert all(r[0]=='GET' for r in requests)


def test_production_entry_dispatches_typed_remote_backstop_not_completion():
    row, d = clock()
    w = row['waits'][0]
    w.update(kind='github_run', repo='example/repository', gh_run_id=42, target='example/repository:42')
    row['metadata']['wait'] = {'kind':'github_run', 'target':w['target']}
    d['events'][0]['payload'].update(kind='github_run', card_status='scheduled',
        target_card_id=None, repo=w['repo'], pr_number=None, git_sha=None,
        gh_run_id=42, probe_name=None)
    out = run_scan(row, d, ['BS-long-wait'])
    f, = out['findings']
    assert f['variant']=='producer_backstop_overdue'
    assert f['evidence']['producer_state']=='unobserved'
    assert f['fix']['commands']==[]


def test_missing_module_capability_is_unavailable_even_on_empty_inventory(monkeypatch):
    import sys
    cs = sys.modules.get('_session_repair_current_scan')
    if cs is None:
        cs = load('_session_repair_current_scan', PLUGIN / 'current_scan.py')
    module = cs.rule_module('ready_rules')
    monkeypatch.setattr(module, 'CAPABILITIES', {})
    with wire([]) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            out = S.current_scan(rules=['BS-ready-worker-free'], source=src, now=NOW)
    assert out['coverage']=={'BS-ready-worker-free':'unavailable'}
    assert out['errors'] and not out['findings']


@pytest.mark.parametrize('reverse', [False, True])
def test_parent_wait_deadline_uses_validated_instant_not_json_precision(reverse):
    from test_current_card_wait import case, run_case
    rows, ds = case()
    exact = iso(NOW+3600+0.1)
    short = exact.replace('.100000', '.1')
    row_deadline, event_deadline = (short, exact) if reverse else (exact, short)
    rows[0]['waits'][0]['wake_deadline_at'] = row_deadline
    rows[0]['metadata']['scheduled_until'] = row_deadline
    ds['t_owned']['events'][0]['payload']['wake_deadline_at'] = event_deadline
    out = run_case(rows, ds)
    assert len(out['findings']) == 1
    assert out['findings'][0]['variant'] == 'awaited_done'
    assert out['findings'][0]['fix']['commands'] == []


def test_later_rule_failure_discards_earlier_clock_observation():
    first, d1 = clock()
    second = copy.deepcopy(first)
    second['id']='t_second'
    second['waits'][0]['card_id']='t_second'
    second['waits'][0]['id']='second-wait'
    d2 = detail(second, events=copy.deepcopy(d1['events']))
    d2['events'][0]['payload']['wait_id']='wrong-episode'
    with wire([first,second], details={'t_owned':d1,'t_second':d2}) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            out = S.current_scan(rules=['BS-overdue-wake'], source=src, now=NOW)
    assert out['findings']==[]
    assert out['coverage']=={'BS-overdue-wake':'unavailable'}
    assert any('wait episode' in e['error'] for e in out['errors'])
