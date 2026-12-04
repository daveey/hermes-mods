"""Dependency waits on an Aurora-primary board, through the real reducer.

Shape copied from a live hub bundle (panel freshness C, 2026-11-30): the
Aurora adapter lists rows without `upstream`/`wait` and hydrates cards as
`{task, runs, comments, events, parents, links, source: 'aurora'}` with no
`link_tasks`. The board is the serving gateway's own authoritative store.
"""
from test_model import NOW, model, project


def aurora_task(tid, status, title, **kw):
    return {'id': tid, 'title': title, 'status': status, 'lane': 'hermes', 'board': 'hermes',
            'source': 'aurora', 'current_run_id': None, **kw}


def aurora_card(row, parents=()):
    task = {k: v for k, v in row.items() if k not in ('board', 'source')}
    return {'detail': {'task': task, 'runs': [], 'comments': [], 'events': [],
                       'parents': [{'id': p} for p in parents], 'children': [], 'attachments': [],
                       'links': {'parents': list(parents), 'children': []}, 'source': 'aurora'},
            'board': 'hermes'}


def aurora_bundle(parent_status='running'):
    child = aurora_task('t_child01', 'todo', 'Acceptance owner', block_kind='dependency',
                        unmet_dependencies=1, link_counts={'parents': 1, 'children': 0})
    parent = aurora_task('t_parent01', parent_status, 'Live measurement')
    return {'computed_at': NOW, 'gateway': 'hub', 'profile': 'default', 'tasks': [child], 'done': [],
            'cards': {'t_child01': aurora_card(child, ['t_parent01']), 't_parent01': aurora_card(parent)}}


def reduce(b):
    return model.reduce_panel(b, now=NOW, projector=project)


def row(m, tid):
    return next((s, r) for s, rows in m['sections'].items() for r in rows if r['id'] == tid)


def test_todo_card_waiting_on_running_aurora_parent_renders_waiting_on_card():
    m = reduce(aurora_bundle())
    section, r = row(m, 't_child01')
    assert section == 'waiting', (section, r['detail'])
    assert r['detail'].startswith('waiting on: Live measurement (running)'), r['detail']
    assert 'Blocking card: t_parent01 (running)' in r['details']
    assert r['wait_kind'] == 'card'
    assert any(a.get('role') == 'dependency' and a['target']['id'] == 't_parent01' for a in r['actions'])
    assert m['header']['state'] == 'waiting'
    assert m['header']['label'] == 'waiting on card'
    assert m['header']['wait_kind'] == 'card'


def test_parked_aurora_parent_still_names_parent_without_card_header():
    m = reduce(aurora_bundle('scheduled'))
    section, r = row(m, 't_child01')
    assert section == 'waiting'
    assert r['detail'].startswith('waiting on: Live measurement (scheduled)'), r['detail']
    # Not a running dependency: the header does not claim the chat waits on running card work.
    assert m['header']['label'] == 'waiting'


def test_done_aurora_parent_does_not_invent_a_wait():
    m = reduce(aurora_bundle('done'))
    section, r = row(m, 't_child01')
    assert section == 'ready'
    assert 'waiting on' not in r['detail']


def test_unhydrated_aurora_parent_stays_queued_not_invented():
    b = aurora_bundle()
    del b['cards']['t_parent01']
    section, r = row(reduce(b), 't_child01')
    assert section == 'ready'
    assert 'waiting on' not in r['detail']


def test_foreign_owner_aurora_parent_is_not_equated():
    b = aurora_bundle()
    b['cards']['t_parent01']['detail']['task']['home_gateway'] = 'worker-a3'
    section, r = row(reduce(b), 't_child01')
    # The parent's own named home is kept, never replaced by the serving gateway.
    assert section == 'waiting'
    assert 'on worker-a3' in r['detail'], r['detail']


def test_revision_deterministic():
    assert reduce(aurora_bundle())['revision'] == reduce(aurora_bundle())['revision']
    assert reduce(aurora_bundle())['revision'] != reduce(aurora_bundle('scheduled'))['revision']


def test_cross_session_aurora_red_dependency_surfaces_your_check():
    b = aurora_bundle('blocked')
    b['cards']['t_parent01']['detail']['task'].update({
        'block_kind': 'human',
        'red': True,
        'owning_session_id': 'project_inbox_hermes',
    })
    m = reduce(b)
    section, r = row(m, 't_child01')
    assert section == 'waiting'
    assert r['detail'].startswith('waiting on: Live measurement (your check)'), r['detail']
