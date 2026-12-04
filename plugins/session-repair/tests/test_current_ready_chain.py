"""Finite current GET contracts; no legacy stores or worker authority."""
import importlib.util
import sys
from pathlib import Path
import pytest
from sr_helpers import load, PLUGIN

R = load('_sr_ready_rules_test', PLUGIN / 'ready_rules.py')


def test_import_does_not_load_scanner_or_core():
    # Exercise a genuinely fresh module, independent of collection order.
    import subprocess
    code = f"""import importlib.util,sys
s=importlib.util.spec_from_file_location('fresh_ready', {str(PLUGIN / 'ready_rules.py')!r})
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
assert '_session_repair_current_scan' not in sys.modules
assert 'scan' not in sys.modules
assert 'hermes_cli.control_plane' not in sys.modules
assert set(m.CAPABILITIES)=={{'BS-ready-worker-free','BS-broken-chain'}}
assert all(set(v)=={{'coverage','reason'}} and v['coverage']=='partial' and v['reason'] for v in m.CAPABILITIES.values())
"""
    subprocess.run([sys.executable, '-I', '-c', code], check=True)


@pytest.fixture
def api():
    pytest.importorskip('hermes_cli.control_plane')
    from test_canonical_sources import C, card, wire, NOW
    from test_current_scan import detail, iso
    return C, card, wire, NOW, detail, iso


def admission(cid, now):
    return {'code': 'pending_worker_claim', 'family': 'capacity', 'disposition': 'waiting',
            'actor': 'dispatcher', 'summary': 'Queued for next worker claim (1 free slot on example)',
            'next_action': 'Wait for next worker claim poll; inspect worker logs if card stays unclaimed',
            'freshness': 'current', 'observed_at': now, 'valid_until': now + 180,
            'source_revision': f'aurora/cp/admission/{cid}/{int(now)}',
            'evidence_ref': f'aurora/cp/admission/{cid}/pending_worker_claim', 'scope': 'task'}


def run(api, rows, deps=None, *, wanted=None, bounds=None, clock=None, mutate=None):
    C, _, wire, now, detail, _ = api
    ds = {r['id']: detail(r, dependencies=(deps or {}).get(r['id'], [])) for r in rows}
    if mutate:
        mutate(ds)
    with wire(rows, details=ds) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: now, **(bounds or {})) as src:
            src.load()
            root = src.detail(rows[0]['id'])
            if root is None:
                return [], 'source_unavailable', requests
            result = R.diagnose(root, src, set(wanted or R.CAPABILITIES), now, clock=clock)
            assert all(q[0] == 'GET' for q in requests)
            return *result, requests


def ready(api, age=600):
    _, card, _, now, _, iso = api
    return card(status='ready', updated_at=iso(now-age), admission_hold=admission('t_owned', now))


def chain(api, n=2):
    _, card, _, now, _, iso = api
    rows = [card(id=f't_{i}', status='blocked', block_kind='dependency', unmet_dependencies=1,
                 updated_at=iso(now-7200)) for i in range(n)]
    return rows, {f't_{i}': [f't_{(i+1)%n}'] for i in range(n)}


def test_pending_diagnostic_is_not_free_capacity_or_claim_authority(api):
    fs, why, requests = run(api, [ready(api)])
    assert why is None
    f, = fs
    assert f['id'] == 'BS-ready-worker-free' and f['variant'] == 'pending_claim_observation'
    assert f['evidence']['claim_eligibility'] == 'unknown'
    assert f['evidence']['next_poll'] == 'unknown'
    assert f['fix']['commands'] == [] and f['fix']['kind'] == 'card'
    assert [r[1] for r in requests] == ['/v1/cards', '/v1/cards/t_owned']


@pytest.mark.parametrize('age,hit', [(599, False), (600, True), (601, True)])
def test_ready_conservative_activity_grace(api, age, hit):
    fs, why, _ = run(api, [ready(api, age)])
    assert why is None and bool(fs) is hit


@pytest.mark.parametrize('change', ['hold','budget','breaker','dependency','decision','lease','expiry',
    'wait','metadata','admission','stale_admission','future_admission','revision','ref','fields','no_admission'])
def test_ready_preserves_all_guards(api, change):
    r = ready(api)
    if change == 'hold': r['holds'] = [{'kind': 'approval'}]
    if change == 'budget': r['budget']['exceeded'] = True
    if change == 'breaker': r['circuit_breaker']['tripped'] = True
    if change == 'dependency': r['unmet_dependencies'] = 1
    if change == 'decision': r['blocking_question'] = 'Approval?'
    if change == 'lease': r['lease_owner'] = 'example'
    if change == 'expiry': r['lease_expires_at'] = api[-1](api[3]-1)
    if change == 'wait': r['waits'] = [{'kind': 'clock'}]
    if change == 'metadata': r['metadata']['spend'] = False
    if change == 'admission': r['admission_hold']['code'] = 'at_capacity'
    if change == 'stale_admission': r['admission_hold']['valid_until'] = api[3]-1
    if change == 'future_admission': r['admission_hold']['observed_at'] = api[3]+1
    if change == 'revision': r['admission_hold']['source_revision'] += 'other'
    if change == 'ref': r['admission_hold']['evidence_ref'] += 'other'
    if change == 'fields': r['admission_hold']['unknown_stop'] = True
    if change == 'no_admission': del r['admission_hold']
    fs, why, _ = run(api, [r])
    assert not fs and why


def test_recent_comment_resets_ready_grace(api):
    def change(ds):
        ds['t_owned']['comments'] = [{'id': 1, 'author': 'agent', 'author_kind': 'agent',
            'body': 'report', 'created_at': api[-1](api[3]-10)}]
    fs, why, _ = run(api, [ready(api)], mutate=change)
    assert fs == [] and why is None


def test_cycle_is_qualified_closed_path_not_unlink_authority(api):
    rows, deps = chain(api, 3)
    fs, why, _ = run(api, rows, deps)
    assert why is None
    f, = fs
    assert f['id'] == 'BS-broken-chain' and f['variant'] == 'cycle'
    assert f['evidence']['cycle'] == ['t_0','t_1','t_2','t_0']
    assert f['fix']['commands'] == []


@pytest.mark.parametrize('change', ['missing','foreign','malformed','held','budget','breaker','decision',
    'admission','lease','expiry','wait','metadata','future','read_budget','elapsed','node_bound'])
def test_cycle_unknown_or_guarded_target_never_means_missing(api, change):
    rows, deps = chain(api, 3)
    bounds = None
    clock = None
    if change == 'missing': rows.pop()
    if change == 'foreign': rows[-1]['owning_session_id'] = 'foreign'
    if change == 'held': rows[-1]['holds'] = [{'kind': 'approval'}]
    if change == 'budget': rows[-1]['budget']['exceeded'] = True
    if change == 'breaker': rows[-1]['circuit_breaker']['tripped'] = True
    if change == 'decision': rows[-1]['blocking_question'] = 'Approval?'
    if change == 'admission': rows[-1]['admission_hold'] = {'code': 'quota'}
    if change == 'lease': rows[-1]['current_run_id'] = 'r'
    if change == 'expiry': rows[-1]['lease_expires_at'] = api[-1](api[3]-1)
    if change == 'wait': rows[-1]['waits'] = [{'kind': 'card'}]
    if change == 'metadata': rows[-1]['metadata']['spend'] = False
    if change == 'future': rows[-1]['updated_at'] = api[-1](api[3]+1)
    if change == 'read_budget': bounds = {'detail_budget': 2}
    if change == 'elapsed': clock = lambda: api[3]+31
    if change == 'node_bound': rows, deps = chain(api, 33)
    def mutate(ds):
        if change == 'malformed': ds['t_2']['events'] = [{'id': 1}]
    fs, why, _ = run(api, rows, deps, bounds=bounds, clock=clock, mutate=mutate)
    assert not fs and why


def test_cycle_with_unknown_other_branch_discards_positive_path(api):
    rows, deps = chain(api)
    deps['t_0'].append('t_unknown')
    fs, why, _ = run(api, rows, deps)
    assert not fs and why


def test_acyclic_graph_is_not_broken_or_missing(api):
    rows, deps = chain(api)
    rows[-1]['unmet_dependencies'] = 0
    deps['t_1'] = []
    fs, why, _ = run(api, rows, deps)
    assert fs == [] and why is None


def test_cycle_not_containing_root_is_not_attributed_to_root(api):
    rows, deps = chain(api, 3)
    deps['t_2'] = ['t_1']
    fs, why, _ = run(api, rows, deps)
    assert fs == [] and why is None


@pytest.mark.parametrize('path', ['leftover_claim','pool_could_run','free_slot','free_worker',
                                  'missing_parent','missing_awaited'])
def test_old_variants_never_gain_current_authority(api, path):
    # These labels are NOT retired wholesale: their current producer limits are
    # explicit. A legacy metadata flag cannot revive removed SQLite semantics.
    r = ready(api)
    r['metadata'][path] = True
    fs, why, requests = run(api, [r])
    assert not fs and why == 'metadata_uninterpreted'
    assert all(q[0] == 'GET' for q in requests)


def test_rule_selection_and_irrelevant_status_are_no_io(api):
    r = ready(api)
    fs, why, requests = run(api, [r], wanted={'BS-broken-chain'})
    assert fs == [] and why is None and len(requests) == 2


@pytest.mark.parametrize('where', [0, 1])
@pytest.mark.parametrize('kind', ['human', 'needs_input', 'unknown'])
def test_zero_unmet_never_erases_blocked_custody(api, where, kind):
    rows, deps = chain(api)
    rows[where]['unmet_dependencies'] = 0
    rows[where]['block_kind'] = kind
    fs, why, _ = run(api, rows, deps)
    assert not fs and why == 'dependency_custody_uninterpreted'


def test_node_bound_inclusive_and_each_target_read_once(api):
    rows, deps = chain(api, 32)
    fs, why, requests = run(api, rows, deps, bounds={'detail_budget': 32})
    assert why is None and len(fs) == 1
    paths = [q[1] for q in requests if q[1] != '/v1/cards']
    assert len(paths) == len(set(paths)) == 32


@pytest.mark.parametrize('edges,hit', [(128, True), (129, False)])
def test_edge_bound_is_inclusive_and_witness_valid(api, edges, hit):
    rows, _ = chain(api, 16)
    deps = {r['id']: [] for r in rows}
    pairs = [(f't_{i}',f't_{j}') for i in range(16) for j in range(16) if i != j]
    # Include a root cycle before filling deterministic additional edges.
    selected = [('t_0','t_1'), ('t_1','t_0')]
    selected += [p for p in pairs if p not in selected][:edges-2]
    for parent, child in selected:
        deps[parent].append(child)
    fs, why, _ = run(api, rows, deps)
    assert bool(fs) is hit
    if hit:
        assert why is None
        cycle = fs[0]['evidence']['cycle']
        assert cycle[0] == cycle[-1] == 't_0'
        assert all(b in deps[a] for a,b in zip(cycle,cycle[1:]))
    else:
        assert why == 'dependency_edge_bound'


def test_later_read_expires_earlier_observation_before_publication(api):
    rows, deps = chain(api, 3)
    times = iter([api[3], api[3], api[3], api[3]+31])
    fs, why, requests = run(api, rows, deps, clock=lambda: next(times))
    assert not fs and why == 'source_stale'
    assert len(requests) == 4  # inventory + all three details, then final refusal


@pytest.mark.parametrize('change', ['duration','bool_time','nan','family','actor','scope','freshness',
                                  'summary','action','observation_boundary','expired_boundary'])
def test_pending_envelope_values_are_not_generic_admission_bypass(api, change):
    r = ready(api)
    h = r['admission_hold']
    if change == 'duration': h['valid_until'] += 1
    if change == 'bool_time': h['observed_at'] = True
    if change == 'nan': h['observed_at'] = float('nan')
    if change == 'family': h['family'] = 'hold'
    if change == 'actor': h['actor'] = 'human'
    if change == 'scope': h['scope'] = 'global'
    if change == 'freshness': h['freshness'] = 'stale'
    if change == 'summary': h['summary'] = None
    if change == 'action': h['next_action'] = ''
    clock = None
    if change == 'observation_boundary': clock = lambda: api[3]+30.001
    if change == 'expired_boundary': h['valid_until'] = api[3]
    fs, why, _ = run(api, [r], clock=clock)
    assert not fs and why


def test_current_schema_self_edge_is_not_a_supported_cycle(api):
    rows, deps = chain(api, 1)
    fs, why, _ = run(api, rows, deps)
    assert not fs and why == 'dependency_self_edge_unqualified'


def test_real_source_scope_close_never_leaves_usable_evidence(api):
    C, _, wire, now, detail, _ = api
    row = ready(api)
    with wire([row], detail(row)) as (client, requests):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: now)
        src.load()
        e = src.detail(row['id'])
        src.close()
        fs, why = R.diagnose(e, src, set(R.CAPABILITIES), now)
        assert not fs and why == 'source_unavailable' and len(requests) == 2


def test_timed_diagnostic_drift_retains_exact_source_equality_refusal(api):
    row = ready(api)
    def mutate(ds):
        import copy
        ds['t_owned']['card'] = copy.deepcopy(row)
        h = ds['t_owned']['card']['admission_hold']
        h['observed_at'] += 0.125
        h['valid_until'] += 0.125
    fs, why, _ = run(api, [row], mutate=mutate)
    assert not fs and why == 'source_unavailable'
