"""Block carry must skip per-row checks, not skip any inventory semantics."""
from copy import deepcopy
import pytest

pytestmark = pytest.mark.usefixtures("runners_cp")
from plugins.runners import service as S
from test_inventory_memo import env, svc, comparable


def fleet(cfg, path):
    snap = deepcopy(svc(cfg, path, 1001)._snapshot())
    row = snap['runners'][0]
    state = snap['states'][row['id']]
    snap['runners'] = [dict(row, id=f'runner_{i:016x}') for i in range(128)]
    snap['states'] = {r['id']: deepcopy(state) for r in snap['runners']}
    return snap


def test_unchanged_blocks_avoid_per_row_carry_checks(env, monkeypatch):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    first, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    for state in newer['states'].values():
        state.update(cycle='collection_new', processed_at=1002, healthy_cycles=9)
    calls = []
    same = S._same_state
    monkeypatch.setattr(S, '_same_state', lambda *a: calls.append(1) or same(*a))
    actual, built = service._inventory(newer, None, copy_rows=False, carry=carry, now=1002)
    expected = service._inventory(newer, None)
    assert comparable(actual) == comparable(expected)
    assert built.computed == 0
    assert calls == [], 'unchanged blocks must avoid Python per-row carry checks'


def test_unchanged_blocks_reuse_materialized_provenance(env):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    first, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    actual, built = service._inventory(newer, None, copy_rows=False, carry=carry, now=1001)
    assert comparable(actual) == comparable(service._inventory(newer, None))
    ids = {row['id'] for row in snap['runners']}
    old = {p['source_id']: p for p in first['meta']['provenance'] if p['source_id'] in ids}
    carried = [p for p in actual['meta']['provenance'] if p['source_id'] in ids]
    assert len(carried) == len(ids)
    assert all(p is old[p['source_id']] for p in carried), 'unchanged blocks must not materialize provenance again'


def test_fragment_dirty_cycle_mix_matches_cold_and_preserves_previous(env):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    first, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    preserved = deepcopy(first)
    newer = deepcopy(snap)
    for state in newer['states'].values():
        state['cycle'] = 'collection_new'
    for row in newer['runners'][::17]:
        newer['states'][row['id']]['source_error'] = 'temporary failure'
    actual, built = service._inventory(newer, None, copy_rows=False, carry=carry, now=1001)
    assert 0 < built.computed < len(newer['runners'])
    assert comparable(actual) == comparable(service._inventory(newer, None))
    assert first == preserved
    # A stale metadata overlay must not mutate the retained fragment's provenance.
    service.clock = lambda: 100000
    service._inventory(newer, None, copy_rows=False, carry=built, now=1001)
    assert first == preserved
    service.clock = lambda: 1001
    again, _ = service._inventory(newer, None, copy_rows=False, carry=built, now=1001)
    assert comparable(again) == comparable(actual)


def test_cycle_only_blocks_skip_row_reductions(env, monkeypatch):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    for state in newer['states'].values():
        state['cycle'] = 'collection_new'
    calls = []
    original = S._row_counts
    monkeypatch.setattr(S, '_row_counts', lambda rows, *args: calls.append(len(rows)) or original(rows, *args))
    actual, built = service._inventory(newer, None, copy_rows=False, carry=carry, now=1001)
    assert calls == [], 'clean blocks must reuse count reductions even when cycles change'
    assert built.computed == 0
    assert comparable(actual) == comparable(service._inventory(newer, None))


def test_scattered_changes_compare_each_state_only_once(env, monkeypatch):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    for state in newer['states'].values():
        state.update(cycle='collection_new', processed_at=1002)
    for row in newer['runners'][::20]:
        row['labels'] = ['changed']
    calls = []
    reductions = []
    original_counts = S._row_counts
    monkeypatch.setattr(S, '_row_counts',
                        lambda rows, *args: reductions.append(len(rows)) or original_counts(rows, *args))
    same = S._same_state
    monkeypatch.setattr(S, '_same_state', lambda *a: calls.append(1) or same(*a))
    actual, built = service._inventory(newer, None, copy_rows=False, carry=carry, now=1002)
    reduced_rows = sum(reductions)
    assert comparable(actual) == comparable(service._inventory(newer, None))
    assert built.computed == len(newer['runners'][::20])
    assert calls == [], 'dirty blocks must not repeat normalized state comparisons'
    assert reduced_rows <= 2 * built.computed, 'sparse refresh must reduce only changed old/new rows'


@pytest.mark.parametrize('change', ['source', 'state', 'host', 'order', 'remove', 'add', 'rewind', 'expiry', 'ceiling', 'maintenance'])
def test_block_carry_matches_full_build(env, change):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    at, overlay = 1002, None
    rid = newer['runners'][64]['id']
    if change == 'source': newer['runners'][64]['labels'] = ['changed']
    if change == 'state': newer['states'][rid]['activity'] = 'busy'
    if change == 'host':
        hid = newer['runners'][64]['host_id']
        newer.setdefault('host_results', {})[hid] = dict(at=999, management='unreachable', facts={})
    if change == 'order': newer['runners'].reverse()
    if change == 'remove': newer['runners'].pop(64)
    if change == 'add':
        row = dict(newer['runners'][0], id='runner_added')
        newer['runners'].append(row)
        newer['states'][row['id']] = deepcopy(newer['states'][rid])
    if change == 'rewind': at = 999
    if change == 'expiry': at = 1000 + cfg['thresholds']['inventory_stale_seconds'] + .5
    if change == 'ceiling': at = 1301
    if change == 'maintenance':
        import json
        overlay = [(cfg['hosts'][0]['resource_id'], json.dumps(dict(state='active', reason='test', expires_at='1970-01-01T00:20:00Z')))]
    service = svc(cfg, path, at)
    actual, built = service._inventory(newer, overlay, copy_rows=False, carry=carry, now=at)
    assert comparable(actual) == comparable(service._inventory(newer, overlay))
    if change in ('rewind', 'ceiling'): assert built.computed == len(newer['runners'])


def test_count_reduction_visits_projections_once(env):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    entries = list(carry.rows.values())
    rows = [entry[2] for entry in entries]

    class Visits(list):
        visits = 0

        def __iter__(self):
            for value in super().__iter__():
                self.visits += 1
                yield value

    projections = Visits(entry[3] for entry in entries)
    counts, hosts = S._row_counts(rows, projections, snap['states'])
    expected = service._inventory(snap, None)['data']['counts']
    assert counts == {key: expected[key] for key in counts}
    assert counts['registrations'] == len(rows)
    assert hosts == {row['host_id'] for row in rows if row['host_id']}
    assert projections.visits == len(rows), 'dirty blocks must reduce projections in one pass'


@pytest.mark.parametrize('change', ['source_error', 'host', 'stale', 'remove_observation'])
def test_aligned_carry_branches_do_not_mutate_parent(env, change):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    first, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    preserved = deepcopy(first)
    reductions = deepcopy(carry.reduction)
    for index in (0, 17):
        newer = deepcopy(snap)
        row = newer['runners'][index]
        state = newer['states'][row['id']]
        if change == 'source_error': state['source_error'] = 'forbidden'
        if change == 'host': row['host_id'] = cfg['hosts'][0]['id']
        if change == 'stale': state['at'] = 1
        if change == 'remove_observation': state['at'] = None
        for state in newer['states'].values(): state['cycle'] = f'branch_{index}'
        actual, child = service._inventory(newer, None, copy_rows=False, carry=carry, now=1001)
        assert comparable(actual) == comparable(service._inventory(newer, None))
        assert child.computed == 1
        assert first == preserved
        assert carry.reduction == reductions
    again, built = service._inventory(snap, None, copy_rows=False, carry=carry, now=1001)
    assert comparable(again) == comparable(first)
    assert built.computed == 0


def test_empty_inventory_carry_remains_loading(env):
    cfg, path, *_ = env
    service = svc(cfg, path, 1001)
    first, carry = service._inventory(None, None, copy_rows=False, carry=None, now=1001)
    actual, _ = service._inventory(None, None, copy_rows=False, carry=carry, now=1002)
    assert comparable(actual) == comparable(first)
    assert actual['data']['state'] == 'loading'


def test_public_memo_cannot_extend_original_row_ceiling(env):
    cfg, path, *_ = env
    svc(cfg, path, 2000).inventory()
    svc(cfg, path, 2289).inventory()
    assert S._RESULTS[str(path)].carry.computed == 0
    svc(cfg, path, 2300).inventory()
    assert S._RESULTS[str(path)].carry.computed > 0


def test_multigeneration_mixed_age_blocks_keep_original_deadlines(env):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 2000)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=2000)
    for at in (2100, 2200, 2299, 2300):
        newer = deepcopy(snap)
        if at >= 2200: newer['runners'][0]['labels'] = ['changed']
        for state in newer['states'].values(): state['cycle'] = f'cycle_{at}'
        service = svc(cfg, path, at)
        actual, carry = service._inventory(newer, None, copy_rows=False, carry=carry, now=at)
        assert comparable(actual) == comparable(service._inventory(newer, None))
        if at == 2300: assert carry.computed == 127


@pytest.mark.parametrize('change', ['missing', 'unknown', 'replacement', 'liveness_replacement', 'duplicate'])
def test_state_shape_and_duplicate_fallback(env, change):
    cfg, path, *_ = env
    snap = fleet(cfg, path)
    service = svc(cfg, path, 1001)
    _, carry = service._inventory(snap, None, copy_rows=False, carry=None, now=1001)
    newer = deepcopy(snap)
    state = newer['states'][newer['runners'][64]['id']]
    if change == 'missing': state.pop('offline_count')
    if change == 'unknown': state['unknown_field'] = True
    if change in ('replacement', 'liveness_replacement'):
        state['unknown_field'] = state.pop('offline_count' if change == 'replacement' else 'healthy_cycles')
    if change == 'duplicate': newer['runners'].insert(63, deepcopy(newer['runners'][64]))
    if change in ('unknown', 'replacement', 'liveness_replacement'):
        with pytest.raises(TypeError):
            service._inventory(newer, None, copy_rows=False, carry=carry, now=1002)
        return
    actual, _ = service._inventory(newer, None, copy_rows=False, carry=carry, now=1002)
    assert comparable(actual) == comparable(service._inventory(newer, None))

