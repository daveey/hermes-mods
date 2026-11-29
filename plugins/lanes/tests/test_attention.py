"""Lanes consumes canonical publications, not model.py or raw board asks."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_api as fixtures

api = fixtures.api


def card(gateway='edge', profile='default', board='default', tid='ask'):
    target = dict(id=tid, gateway=gateway, profile=profile, board=board)
    key = '/'.join((gateway, profile, board, tid))
    return key, dict(id=tid, gateway=gateway, board=board, section='needs_you',
                     red=True, linked=False, view=dict(key=':'.join((gateway, profile, board, tid)),
                     title='Published choice', actions=[dict(kind='open_card', target=target)]))


def inventory(*entries):
    return dict(version=2, kind='card_inventory', coverage='known', rev=7,
                identity=dict(gateway='edge', profile='default'), cards=dict(entries))


def state(entry, gateway='edge', profile='default', tip='chat'):
    key, row = deepcopy(entry)
    row['linked'] = True
    return dict(version=2, identity=dict(gateway=gateway, profile=profile, tip=tip), cards={key: row})


def test_never_linked_card_attention_without_any_session_or_flow_card(api):
    result = api._attention_module().project(inventory=inventory(card()), sessions=[])
    assert result['available'] and result['inventory_rev'] == 7
    row, = result['rows']
    assert row['title'] == 'Published choice'
    assert row['links'] == []
    # Inventory is not a negative membership census.
    assert row['unlinked'] is None and row['links_coverage'] == 'unknown'
    assert row['target'] == dict(id='ask', gateway='edge', profile='default', board='default')


def test_owner_collisions_and_duplicate_memberships(api):
    a, b, c = card(), card('remote'), card(profile='other')
    result = api._attention_module().project(
        inventory=inventory(a, b, c), sessions=[state(a), state(a), state(b, 'remote'), state(c, profile='other')])
    rows = result['rows']
    assert len({r['key'] for r in rows}) == 3
    assert [r['target']['gateway'] for r in rows] == ['edge', 'remote', 'edge']
    assert [r['target']['profile'] for r in rows] == ['default', 'default', 'other']
    assert all(len(r['links']) == 1 and r['unlinked'] is False for r in rows)
    assert rows[1]['links'][0]['chat_gateway'] == 'remote'
    assert rows[2]['links'][0]['chat_profile'] == 'other'


def test_unknown_is_not_known_empty(api):
    module = api._attention_module()
    known = module.project(inventory=inventory(), sessions=[])
    assert known['available'] and known['coverage'] == 'known' and known['rows'] == []
    unknown = module.project(inventory={**inventory(), 'coverage': 'unknown'}, sessions=[])
    assert not unknown['available'] and unknown['coverage'] == 'unknown'
    requests_unknown = module.project(inventory={**inventory(card()), 'errors': {
        'requests:inventory': 'provider unavailable'}}, sessions=[])
    assert not requests_unknown['available'] and requests_unknown['rows'] == []


def test_missing_publications_are_unknown_and_never_read_raw_evidence(api, monkeypatch):
    module = api._attention_module()
    monkeypatch.setattr(module, 'persisted', lambda: (None, []))
    result = module.project([dict(id='ask', reason='you', attention={'human_request': 'invented'})],
                            SimpleNamespace(connection=lambda _: pytest.fail('raw board read')))
    assert not result['available'] and result['coverage'] == 'unknown'


def test_persisted_store_reads_only(api, monkeypatch):
    module = api._attention_module()
    entry = card()
    monkeypatch.setattr(module, 'persisted', lambda: (inventory(entry), [state(entry)]))
    result = module.project([dict(id='ask', lane='work', reason='agent')], board='default')
    row, = result['rows']
    assert row['lane'] == 'work' and row['links'][0]['chat_session'] == 'chat'
    assert module.project(board='another')['rows'] == []


def test_no_reclassification_of_stuck_retired_or_unknown_card(api):
    entries = []
    for section, red in [('stuck', True), ('needs_you', False), ('waiting', False)]:
        key, row = card(tid=section + str(red))
        row.update(section=section, red=red)
        entries.append((key, row))
    assert api._attention_module().project(inventory=inventory(*entries), sessions=[])['rows'] == []


def test_missing_exact_navigation_withdraws_authority(api):
    key, row = card()
    row['view']['actions'] = []
    result = api._attention_module().project(inventory=inventory((key, row)), sessions=[])
    assert not result['available'] and result['coverage'] == 'unknown'
