"""Completion grace uses producer completion, never the age of the park."""
import pytest
from sr_helpers import load, PLUGIN
pytest.importorskip('hermes_cli.kanban_db')
from test_patterns import env, F

@pytest.mark.parametrize('age', [0, 211, 438, 599, -1])
def test_completed_producer_gets_two_watcher_intervals(age):
    from sr_helpers import unavailable_live_contract, current_wire_scan
    from test_current_card_wait import case
    from test_current_scan import NOW
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_completed_producer_gets_two_watcher_intervals', parameters=dict(age=age))
    # Independent current typed-card grace, NOT a CI completion substitute.
    rows, ds = case(done_s=age)
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW)
    if age < 0:
        assert out['findings'] == [] and out['coverage']['BS-long-wait'] == 'unavailable'
    else:
        assert bool(out['findings']) is (age >= 600)
        if out['findings']:
            f, = out['findings']
            assert f['variant'] == 'card_condition_observed'
            assert f['fix']['commands'] == []

@pytest.mark.parametrize('age', [600, 601, 3600])
def test_unwoken_completion_after_grace_is_still_detected(age):
    from sr_helpers import unavailable_live_contract, current_wire_scan
    from test_current_card_wait import case
    from test_current_scan import NOW
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_unwoken_completion_after_grace_is_still_detected', parameters=dict(age=age))
    # Independent current typed-card grace, NOT a CI completion substitute.
    rows, ds = case(done_s=age)
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW)
    if age < 0:
        assert out['findings'] == [] and out['coverage']['BS-long-wait'] == 'unavailable'
    else:
        assert bool(out['findings']) is (age >= 600)
        if out['findings']:
            f, = out['findings']
            assert f['variant'] == 'card_condition_observed'
            assert f['fix']['commands'] == []

def test_completion_without_timestamp_is_not_invented():
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_current_card_wait import case
    from test_current_scan import NOW
    rows, ds = case()
    rows[1]['completed_at'] = None
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW)
    assert out['findings'] == [] and out['error_count']
    assert out['coverage']['BS-long-wait'] == 'unavailable'
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_completion_without_timestamp_is_not_invented')

def test_producer_requests_timestamp_and_exposes_epoch():
    import json, subprocess
    p = load('_grace_producer', PLUGIN/'producer.py')
    def runner(argv, **kw):
        assert 'updatedAt' in argv[-1]
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({
            'status':'completed', 'updatedAt':'2026-01-01T00:00:00Z'}))
    assert p.read_github('ci', 'https://github.com/example/project/actions/runs/123', runner)['happened_at'] == 1767225600
