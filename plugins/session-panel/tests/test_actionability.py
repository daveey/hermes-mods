"""Detached legacy diagnostic payload compatibility, NOT a current-core producer.

Local production absence/refusal is covered by test_current_core_compat.
"""
import copy
import pytest
from test_model import NOW, model, task
from actionability_fixtures import rows

@pytest.fixture
def state():
    return (None, None, None, None, None, 't_fixture')

def bundle(values, *, replica=False):
    tid = values[-1]
    row = task(tid, status='triage', gateway='owner' if replica else 'local', profile='default')
    row.update(board='default', source='replica' if replica else 'local-board', remote=replica)
    diagnostic = {'version': 1, 'task_id': tid, 'status': 'triage',
        'evidence_state': 'unknown', 'owner': {'kind': 'agent', 'refs': ['executor']},
        'escalation': {'at': None}, 'action': 'decide', 'instruction': 'Legacy bounded decision',
        'contract_key': 'fixture', 'violations': [], 'source_refs': []}
    return {'session': 'chat', 'gateway': 'local', 'profile': 'default', 'computed_at': NOW,
        'tasks': [row], 'done': [], 'cards': {tid: {'detail': {'task': copy.deepcopy(row),
        'source': 'replica' if replica else 'live', 'owner': 'owner' if replica else None,
        'actionability': diagnostic}, 'board': 'default', 'gateway': row['gateway'], 'profile': 'default'}}}

def view(state, b=None, now=NOW):
    return model.reduce_panel(bundle(state) if b is None else b, now=now, wire=True)

def diagnostic(state, *, replica=False):
    return bundle(state, replica=replica)['cards'][state[-1]]['detail']['actionability']

@pytest.mark.parametrize('mutation', ['diagnostic_id','detail_id','board','gateway','profile','owner','version','shape','deadline'])
def test_wrong_identity_or_malformed_diagnostic_is_unavailable(state, mutation):
    b = bundle(state, replica=True)
    rec = b['cards'][state[5]]
    # Baseline must fail for missing carriage, not an import/setup failure.
    assert isinstance(rec['detail'].get('actionability'), dict)
    if mutation == 'diagnostic_id': rec['detail']['actionability']['task_id'] = 't_other'
    if mutation == 'detail_id': rec['detail']['task']['id'] = 't_other'
    if mutation in ('board','gateway','profile'): rec[mutation] = 'other'
    if mutation == 'owner': rec['detail']['owner'] = 'someone-else'
    if mutation == 'version': rec['detail']['actionability']['version'] = 999
    if mutation == 'shape': rec['detail']['actionability'] = {'version':1,'task_id':state[5]}
    if mutation == 'deadline': rec['detail']['actionability']['escalation']['at'] = float('nan')
    row = rows(view(state,b))[0]
    assert row['actionability']['evidence_state'] == 'unknown'
    assert 'unavailable' in '\n'.join(row['details']).lower()
    assert row['gateway'] == 'owner'

def test_replica_and_foreign_unhydrated_remain_unknown(state):
    assert diagnostic(state, replica=True)['evidence_state'] == 'unknown'
    b = bundle(state, replica=True)
    assert rows(view(state,b))[0]['actionability']['evidence_state'] == 'unknown'
    b['cards'] = {}
    row = rows(view(state,b))[0]
    assert row['actionability']['evidence_state'] == 'unknown'
    assert 'unavailable' in '\n'.join(row['details']).lower()

def test_terminal_omitted_and_stale_terminal_na_not_owner_violation(state):
    b = bundle(state)
    b['tasks'][0]['status'] = 'done'
    assert rows(view(state,b)) == []
    b['tasks'][0]['stale'] = True
    row = rows(view(state,b))[0]
    assert 'n/a' in '\n'.join(row['details']).lower()
    assert 'owner_missing' not in '\n'.join(row['details'])

def test_additive_behavior_invariance_including_human_asks(state):
    from test_model import human
    for ask in (False,True):
        b = bundle(state)
        if ask: b['tasks'][0].update(status='blocked',human_request=human(),wait={'wait_state':'human'})
        before = copy.deepcopy(b)
        actual = view(state,b)
        assert b == before
        assert 'actionability' in rows(actual)[0]
        b['cards'][state[5]]['detail'].pop('actionability',None)
        control = view(state,b)
        def strip(m):
            m.pop('revision',None)
            for row in rows(m):
                row.pop('actionability',None)
                row['details'] = [s for s in row['details'] if not s.startswith('Actionability')]
            return m
        assert strip(actual) == strip(control)
