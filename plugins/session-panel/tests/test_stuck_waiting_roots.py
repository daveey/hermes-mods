"""CP stuck evidence and snapshot-scoped, owner-fenced root counts."""
from test_cp_projections import _load


def test_stuck_roots_count_distinct_waiters_without_reclassifying():
    model = _load('_sp_stuck_roots', 'model.py')
    owner = dict(gateway='hub', profile='default', board='default', source='aurora')
    root = dict(owner, id='root', title='Jammed', status='blocked', panel_bucket='stuck')
    middle = dict(owner, id='middle', title='Middle', status='blocked', panel_bucket='waiting', transitively_stuck=True)
    child = dict(owner, id='child', title='Child', status='blocked', panel_bucket='waiting', transitively_stuck=True)
    healthy = dict(owner, id='healthy', title='Healthy', status='blocked', panel_bucket='waiting', transitively_stuck=False)
    unknown = dict(owner, id='unknown', title='Unknown', status='blocked', panel_bucket='waiting', transitively_stuck=True)
    deferred = dict(owner, id='deferred', title='Deferred', status='blocked', panel_bucket='waiting', transitively_stuck=True, effectively_deferred=True)
    def detail(task, parents):
        return dict(owner, detail=dict(task=task, links={'parents': [p['id'] for p in parents]}, link_tasks=parents))
    bundle = dict(session='s', gateway='hub', profile='default', tasks=[root, middle, child, healthy, unknown, deferred],
                  cards={'root': detail(root, []), 'middle': detail(middle, [root]),
                         'child': detail(child, [middle, root]), 'healthy': detail(healthy, [root]),
                         'deferred': detail(deferred, [root])}, requests=[])
    projected = model.stuck_waiting_roots(bundle['tasks'], bundle)
    roots = projected[model.key(child)]
    assert roots == [dict(id='root', gateway='hub', profile='default', board='default', title='Jammed', waiting_count=2, count_scope='panel_snapshot')]
    assert projected[model.key(middle)] == roots
    assert projected[model.key(unknown)] == []
    assert model.key(healthy) not in projected
    assert model.key(deferred) not in projected
    panel = model.reduce_panel(bundle, now=10000)
    views = [v for rows in panel['sections'].values() for v in rows] + panel.get('groups', [])
    waiting = [v for v in views if v.get('id') in ('child', 'middle')]
    assert waiting
    assert any(v.get('stuck_roots') == roots for v in waiting)


def test_stuck_root_cycle_missing_and_foreign_hydration_stay_unknown():
    model = _load('_sp_stuck_roots_fence', 'model.py')
    owner = dict(gateway='hub', profile='default', board='default', source='aurora')
    child = dict(owner, id='child', title='Child', status='blocked', panel_bucket='waiting', transitively_stuck=True)
    foreign = dict(owner, id='root', gateway='foreign', title='Wrong root', status='blocked', panel_bucket='stuck')
    bundle = dict(gateway='hub', profile='default', tasks=[child], cards={
        'child': dict(owner, detail=dict(task=child, links={'parents': ['root']})),
        'root': dict(owner, detail=dict(task=foreign))})
    assert model.stuck_waiting_roots([child], bundle)[model.key(child)] == []
    bundle['cards']['child']['detail']['links']['parents'] = ['child']
    assert model.stuck_waiting_roots([child], bundle)[model.key(child)] == []


def test_unreadable_dependent_intermediate_and_root_do_not_publish_counts():
    model = _load('_sp_stuck_readable', 'model.py')
    owner = dict(gateway='example', profile='default', board='default', source='aurora')
    for flag in ('stale', 'partial_source_unknown'):
        for unreadable in ('child', 'middle', 'root'):
            root = dict(owner, id='root', title='Root', status='blocked', panel_bucket='stuck')
            middle = dict(owner, id='middle', title='Middle', status='blocked', panel_bucket='waiting', transitively_stuck=True)
            child = dict(owner, id='child', title='Child', status='blocked', panel_bucket='waiting', transitively_stuck=True)
            rows = {'child': child, 'middle': middle, 'root': root}
            rows[unreadable][flag] = True
            cards = {r['id']: dict(owner, detail=dict(task=r, links={'parents': [p['id'] for p in parents]}, link_tasks=parents))
                     for r, parents in ((child, [middle]), (middle, [root]), (root, []))}
            bundle = dict(gateway='example', profile='default', tasks=list(rows.values()), cards=cards, requests=[])
            projected = model.stuck_waiting_roots(bundle['tasks'], bundle)
            assert not projected.get(model.key(child)), (flag, unreadable, projected)
            panel = model.reduce_panel(bundle, now=10000)
            views = [v for section in panel['sections'].values() for v in section]
            assert not any(v.get('id') == 'child' and v.get('stuck_roots') for v in views)


def test_trusted_gateway_alias_preserves_root_but_not_foreign_profile_or_board():
    model = _load('_sp_stuck_alias', 'model.py')
    owner = dict(gateway='example', profile='default', board='default', source='aurora')
    child = dict(owner, id='child', title='Child', status='blocked', panel_bucket='waiting', transitively_stuck=True)
    root = dict(owner, id='root', gateway='install:example', title='Root', status='blocked', panel_bucket='stuck')
    bundle = dict(gateway='example', gateway_aliases=['install:example'], profile='default', tasks=[child, root], cards={
        'child': dict(owner, detail=dict(task=child, links={'parents': ['root']}, link_tasks=[root])),
        'root': dict(owner, gateway='install:example', detail=dict(task=root))}, requests=[])
    roots = model.stuck_waiting_roots([child], bundle)[model.key(child)]
    assert len(roots) == 1 and roots[0]['id'] == 'root' and roots[0]['waiting_count'] == 1
    panel = model.reduce_panel(bundle, now=10000)
    assert any(v.get('stuck_roots') == roots for section in panel['sections'].values() for v in section)
    for coord in ('gateway', 'profile', 'board'):
        previous = root[coord]
        root[coord] = 'foreign'
        assert not model.stuck_waiting_roots([child], bundle)[model.key(child)]
        root[coord] = previous
