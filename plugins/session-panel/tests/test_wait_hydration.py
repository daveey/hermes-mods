"""Current Aurora wait projection -> CoreReaders -> reducer.

The fixture supplies CP snapshots to the real core translator; it is not a
producer-authority test. Authenticated wire coverage is separate.
Local awaiting/clock_only/retain and shell-SQL watcher inference were retired.
"""
import copy
import pytest
from test_waiting_blocker import hydrated
from test_core_readers import api
from test_model import NOW, model, task


def only(b):
    return next(r for rows in model.reduce_panel(b, now=NOW)['sections'].values() for r in rows)


@pytest.mark.parametrize('kind,ref,actor', [('clock', '', 'the clock'),
    ('ci', 'https://example.com/runs/123', 'CI'), ('deploy', 'service', 'deploy'),
    ('card', 't_abcdef123456', 'card t_abcdef123456')])
def test_named_producer_reason_survives_current_translation(hydrated, kind, ref, actor):
    make, capture = hydrated
    cid = make(on_kind=kind, ref=ref)
    b = capture(cid)
    expected = 'Release soak' if kind == 'clock' else 'release soak'
    assert b['tasks'][0]['wait']['prerequisite'] == expected
    row = only(b)
    assert row['wait_reason'] == expected
    assert row['wait_next_actor'] == actor
    assert f'Waiting reason: {expected}' in row['details']
    assert not model.reduce_panel(b, now=NOW)['sections']['needs_you']


@pytest.mark.parametrize('field,value', [('gateway', 'other-owner'), ('board', 'other-board'), ('profile', 'other-profile')])
def test_hydrated_wait_never_crosses_owner_coordinates(hydrated, field, value):
    make, capture = hydrated
    cid = make(on_kind='clock')
    b = capture(cid)
    b['tasks'][0].pop('wait', None)
    b['tasks'][0][field] = value
    assert 'release soak' not in str(only(b))


def test_same_id_different_owners_do_not_share_reason(hydrated):
    make, capture = hydrated
    cid = make(on_kind='clock')
    b = capture(cid)
    other = copy.deepcopy(b['tasks'][0])
    other.update(gateway='foreign', wait={'wait_state': 'waiting', 'waiting_on': 'the clock until 2026-12-05'})
    b['tasks'].append(other)
    rows = {r['gateway']: r for r in model.reduce_panel(b, now=NOW)['sections']['waiting']}
    assert rows['local']['wait_reason'] == 'Release soak'
    assert 'wait_reason' not in rows['foreign']


def test_serving_install_alias_can_read_its_own_wait(hydrated):
    make, capture = hydrated
    cid = make(on_kind='clock')
    b = capture(cid)
    b['gateway_aliases'] = ['install:fixture']
    b['tasks'][0].pop('wait', None)
    b['tasks'][0]['gateway'] = 'install:fixture'
    assert only(b)['wait_reason'] == 'Release soak'
