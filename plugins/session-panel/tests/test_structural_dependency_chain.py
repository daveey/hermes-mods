"""Aurora `block_kind=dependency` rows name their transitive root, never UNKNOWN.

Shape copied from the live `repopt: Babybear` bundle (2026-12-05): dependency
blocked rows carry the worker's free-text block note as `wait.waiting_on`, an
`upstream` graph ref, and no hydrated `cards` entry; the parents are ordinary
listed rows in the same bundle with their own canonical waits.
"""
import pytest

from test_model import NOW, model, project

DAY = 86400


def listed(tid, status, title, **kw):
    return {'id': tid, 'title': title, 'status': status, 'board': 'babybear', 'lane': 'babybear',
            'gateway': 'hub', 'home_gateway': 'hub', 'profile': 'default', 'source': 'aurora',
            'current_run_id': None, **kw}


def ref(row):
    return {k: row[k] for k in ('id', 'title', 'status', 'board', 'gateway', 'home_gateway', 'profile')}


def dependent(tid, parent, note, unmet=1):
    return listed(tid, 'blocked', f'Dependent {tid}', block_kind='dependency', unmet_dependencies=unmet,
                  link_counts={'parents': 1, 'children': 0}, upstream=ref(parent),
                  wait={'wait_state': 'waiting', 'waiting_on': note, 'waiting_since': NOW - 2 * DAY})


def clock_root(days):
    due = NOW + days * DAY
    from datetime import datetime, timezone
    stamp = datetime.fromtimestamp(due, timezone.utc).strftime('%Y-%m-%d %H:%M')
    return listed('t_clock01', 'scheduled', 'Room minis disk floor', wait={
        'wait_state': 'waiting', 'waiting_on': f'the clock until {stamp} UTC', 'waiting_since': NOW - 3600,
        'prerequisite': 'scheduled check', 'next_actor': 'the clock', 'wait_kind': 'clock'})


def ci_root():
    return listed('t_ci01', 'scheduled', 'Fixture composition', wait={
        'wait_state': 'external_unknown', 'waiting_on': 'CI softmax-universe/babybear#2317',
        'waiting_since': NOW - 6 * 3600, 'wait_kind': 'ci', 'expected_s': 1100,
        'external': {'service': 'GitHub Actions', 'adapter': 'github_pr_checks', 'job': 'unknown',
                     'health': 'ok', 'url': None, 'state': 'external_unknown'}})


def bundle(*tasks):
    return {'computed_at': NOW, 'gateway': 'hub', 'profile': 'default', 'tasks': list(tasks),
            'done': [], 'cards': {}}


def reduce(b, **kw):
    return model.reduce_panel(b, now=NOW, projector=project, **kw)


def row(m, tid):
    return next((s, r) for s, rows in m['sections'].items() for r in rows if r['id'] == tid)


def test_prose_note_does_not_hide_dependency_on_deferred_clock_root():
    root = clock_root(11)
    child = dependent('t_dep01', root, 'BB-1702 installed original-path acceptance PASS on hub2291.')
    m = reduce(bundle(child, root), wire=True)
    section, r = row(m, 't_dep01')
    assert section == 'waiting'
    b = r['blocker']
    assert b['kind'] == 'CARD', b
    assert b['target']['card']['id'] == 't_clock01'
    assert b['then']['kind'] == 'TIMER' and b['then']['status']['word'] == 'left'
    assert b['effectively_deferred'] is True
    # The note survives as context, not as the wait identity.
    assert any(d.startswith('Blocking card: t_clock01') for d in r['details'])


def test_near_clock_root_is_named_but_not_deferred():
    root = clock_root(1)
    child = dependent('t_dep01', root, 'free text')
    b = row(reduce(bundle(child, root), wire=True), 't_dep01')[1]['blocker']
    assert b['kind'] == 'CARD' and b['then']['kind'] == 'TIMER'
    assert 'effectively_deferred' not in b


def test_multi_hop_chain_reaches_ci_root_through_listed_rows():
    root = ci_root()
    mid = dependent('t_mid01', root, 'Full native QA remains OPEN; no partial completion.')
    leaf = dependent('t_leaf01', mid, 'Implementation source is PR1305 exact 6e968d3f, review APPROVED', unmet=2)
    m = reduce(bundle(leaf, mid, root), wire=True)
    for tid in ('t_mid01', 't_leaf01'):
        b = row(m, tid)[1]['blocker']
        assert b['kind'] == 'CARD', (tid, b)
        assert b['then']['kind'] == 'CI' and b['then']['label'].endswith('PR #2317'), (tid, b)
    # The immediate parent stays the CARD target; the leaf only rides in `then`.
    assert row(m, 't_leaf01')[1]['blocker']['target']['card']['id'] == 't_mid01'


def test_no_dependency_row_is_unknown_and_no_healthy_chain_is_stalled():
    root = ci_root()
    clock = clock_root(11)
    rows = [dependent('t_a', root, 'note a'), dependent('t_b', clock, 'note b'), root, clock]
    b = bundle(*rows)
    m = reduce(b, wire=True)
    kinds = {r['id']: r['blocker']['kind'] for rs in m['sections'].values() for r in rs if r.get('blocker')}
    assert 'UNKNOWN' not in kinds.values(), kinds
    ph = model.panel_health(b, m)
    assert ph['momentum']['stalled'] == 0
    assert {h['state'] for h in ph['rows'].values()} == {'ok'}


def test_canonical_clock_on_dependency_row_keeps_its_own_timer():
    root = ci_root()
    child = dependent('t_dep01', root, 'the clock until 2020-01-01 00:00 UTC')
    child['wait'].update(wait_kind='clock')
    b = row(reduce(bundle(child, root), wire=True), 't_dep01')[1]['blocker']
    assert b['kind'] == 'TIMER' and b['status']['word'] == 'overdue'


def test_satisfied_dependency_count_does_not_invent_a_card_wait():
    root = ci_root()
    child = dependent('t_dep01', root, 'free text note', unmet=0)
    b = row(reduce(bundle(child, root), wire=True), 't_dep01')[1]['blocker']
    assert b['kind'] != 'CARD'


def test_foreign_owner_listed_row_is_not_merged():
    root = ci_root()
    child = dependent('t_dep01', root, 'free text')
    child['upstream']['home_gateway'] = 'worker-a3'
    child['upstream']['gateway'] = 'worker-a3'
    b = row(reduce(bundle(child, root), wire=True), 't_dep01')[1]['blocker']
    # Named from the edge itself, but the same-id hub row's CI wait is not borrowed.
    assert b['kind'] == 'CARD'
    assert b['target']['card']['gateway'] == 'worker-a3'
    assert 'then' not in b


def test_hydrated_aurora_middle_parent_still_continues_the_chain():
    # Served shape: the middle parent is hydrated from Aurora, whose card detail
    # task carries no `upstream`/`block_kind` and no links; the listed row does.
    root = ci_root()
    mid = dependent('t_mid01', root, 'Full native QA remains OPEN; no partial completion.')
    leaf = dependent('t_leaf01', mid, 'Implementation source is PR1305, review APPROVED', unmet=2)
    b = bundle(leaf, mid, root)
    b['cards'] = {'t_mid01': {'detail': {'source': 'aurora', 'task': {
        'id': 't_mid01', 'title': mid['title'], 'status': 'blocked', 'wait': dict(mid['wait'])}}}}
    r = row(reduce(b, wire=True), 't_leaf01')[1]['blocker']
    assert r['kind'] == 'CARD' and r['target']['card']['id'] == 't_mid01'
    assert r.get('then', {}).get('kind') == 'CI', r


def test_hydrated_parent_from_foreign_owner_does_not_borrow_listed_edge():
    root = ci_root()
    mid = dependent('t_mid01', root, 'note')
    leaf = dependent('t_leaf01', mid, 'note')
    leaf['upstream'].update(gateway='worker-a3', home_gateway='worker-a3')
    b = bundle(leaf, mid, root)
    r = row(reduce(b, wire=True), 't_leaf01')[1]['blocker']
    assert r['kind'] == 'CARD' and 'then' not in r


def test_hydrated_links_path_reaches_listed_parents():
    # Served shape: a hydrated middle card publishes `links.parents` but no
    # `link_tasks`; its parent exists only as a listed row in the same bundle.
    root = listed('t_run01', 'running', 'Producer run', current_run_id='r1')
    mid = dependent('t_mid01', root, 'note')
    mid['wait'] = {'wait_state': 'waiting', 'waiting_since': NOW - DAY}  # no published note
    leaf = dependent('t_leaf01', mid, 'note')
    b = bundle(leaf, mid, root)
    b['cards'] = {'t_mid01': {'detail': {'source': 'aurora', 'links': {'parents': ['t_run01']}, 'task': {
        'id': 't_mid01', 'title': mid['title'], 'status': 'blocked'}}}}
    r = row(reduce(b, wire=True), 't_leaf01')[1]['blocker']
    assert r['kind'] == 'CARD' and r['target']['card']['id'] == 't_mid01'
    assert r.get('then', {}).get('kind') == 'RUNNING', r


def test_unprojectable_root_is_still_named_as_a_card():
    # The root's own wait is outside this bundle (another lane); name it anyway.
    mid = dependent('t_mid01', listed('t_far01', 'blocked', 'Factory C verifier'), 'note')
    leaf = dependent('t_leaf01', mid, 'note')
    b = bundle(leaf, mid)
    b['cards'] = {'t_far01': {'detail': {'source': 'aurora', 'task': {
        'id': 't_far01', 'title': 'Factory C verifier', 'status': 'blocked'}}}}
    r = row(reduce(b, wire=True), 't_leaf01')[1]['blocker']
    assert r['kind'] == 'CARD'
    assert r.get('then') == {'kind': 'CARD', 'label': 'Factory C verifier', 'status': {'word': 'blocked'}}, r


@pytest.mark.parametrize('coordinate', ['gateway', 'profile', 'board'])
def test_links_path_never_borrows_listed_wait_under_foreign_hydration(coordinate):
    # Reviewer reproducer (PR #902): hydrated parent owned elsewhere must not
    # inherit the same-id listed row's clock wait or deferral.
    root = clock_root(11)
    mid = dependent('t_mid01', root, 'note')
    mid['wait'] = {'wait_state': 'waiting'}
    leaf = dependent('t_leaf01', mid, 'note')
    b = bundle(leaf, mid, root)
    foreign = {k: root[k] for k in ('id', 'title', 'status', 'gateway', 'home_gateway', 'profile', 'board')}
    foreign[coordinate] = 'elsewhere'
    if coordinate == 'gateway':
        foreign['home_gateway'] = 'elsewhere'
    b['cards'] = {
        't_mid01': {'detail': {'source': 'aurora', 'links': {'parents': ['t_clock01']},
                               'task': {'id': 't_mid01', 'title': mid['title'], 'status': 'blocked'}}},
        't_clock01': {'detail': {'source': 'remote', 'task': foreign}}}
    for parent in model.wait_parents(mid, b):
        assert 'wait' not in parent, parent
    r = row(reduce(b, wire=True), 't_leaf01')[1]['blocker']
    assert 'effectively_deferred' not in r
    assert r.get('then', {}).get('kind') != 'TIMER', r


def test_revision_deterministic_and_sensitive():
    root = clock_root(11)
    a = reduce(bundle(dependent('t_dep01', root, 'x'), root), wire=True)
    b = reduce(bundle(dependent('t_dep01', root, 'x'), root), wire=True)
    assert a['revision'] == b['revision']
    c = reduce(bundle(dependent('t_dep01', root, 'x'), clock_root(12)), wire=True)
    assert a['revision'] != c['revision']
