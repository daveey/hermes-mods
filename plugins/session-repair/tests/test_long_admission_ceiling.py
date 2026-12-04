"""Known long model holds must not become immediate worker-claim predictions."""
import pytest
from test_evidence_boundaries import env, tick, hits, F


def paced(env, source, *, until=None, observed=None):
    tid = F.card(env.conn, 'Ready behind a long recorded route hold', status='ready')
    F.age_all_events(env.conn, tid, env.now-3600)
    observed = int(env.now-30) if observed is None else observed
    until = observed+40*3600 if until is None else until
    payload = ({'reason': 'llm_pacing', 'until': until} if source == 'dispatch_skipped' else
               {'admission': {'reason': 'llm_pacing', 'status': 'held',
                              'providers': [{'state': 'held', 'until': until}]}})
    F.event(env.conn, tid, source, payload, at=observed)
    task, conn = env.sources().task('default', tid)
    return env.scan_mod.Card(tid, 'default', F.CHAT, task, conn, None), observed


@pytest.mark.parametrize('source', ['chat_wait_unclaimed', 'dispatch_skipped'])
def test_long_recorded_hold_is_clamped_not_discarded(env, source):
    card, observed = paced(env, source)
    ceiling = observed+24*3600
    assert env.scan_mod.ready_admission_until(card, env.now) == ceiling
    assert env.scan_mod.ready_admission_until(card, ceiling-1) == ceiling
    assert env.scan_mod.ready_admission_until(card, ceiling) is None
    assert env.scan_mod.ready_admission_until(card, ceiling+3600) is None


@pytest.mark.parametrize('source', ['chat_wait_unclaimed', 'dispatch_skipped'])
def test_long_hold_prevents_repeated_missed_claims_before_ceiling(source):
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    until = NOW+8*3600
    row = card(status='ready', updated_at=iso(NOW-3600),
               admission_hold={'code':'llm_pacing','until':iso(until)})
    for minutes in (31,62,121,240,479):
        out = current_wire_scan([row], {row['id']:detail(row)},
            ['BS-ready-worker-free','BS-no-progress'], now=NOW+minutes*60)
        assert out['findings'] == [] and out['refusals'][row['id']]
        assert out['_progress_snapshots'] == {}
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_long_hold_prevents_repeated_missed_claims_before_ceiling',
                              parameters=dict(source=source))


@pytest.mark.parametrize('status', ['eligible', 'unknown'])
def test_newer_admission_supersedes_long_hold(env, status):
    card, _ = paced(env, 'chat_wait_unclaimed')
    F.event(env.conn, card.id, 'chat_wait_unclaimed',
            {'admission': {'reason': None, 'status': status}}, at=env.now-10)
    assert env.scan_mod.ready_admission_until(card, env.now) is None
