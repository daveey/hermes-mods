"""Count/digest authority is required even for empty profile scopes."""
import copy
import hashlib
import json
import sqlite3

import pytest
from conftest import NOW


def digest(rows):
    return hashlib.sha256(json.dumps(sorted(rows, key=lambda r: r['id']), sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def record(sid='tip', profile='default'):
    return {'id': sid, 'profile': profile, 'gateway': 'mini', 'source': 'desktop',
            'activity': NOW - 5, 'title': 'Canonical tip', 'archived': False,
            'outcome': {'status': {'status_version': 1, 'revision': 1, 'generation': 1,
                'identity': {'gateway': 'mini', 'profile': profile, 'session_id': sid, 'owner_epoch': 'lineage:root'},
                'kind': 'done', 'coverage': {'state': 'complete', 'reasons': []},
                'presentation': {'stripe': 'done', 'reason_codes': []}}}}


def scope(rows, profile='default', **changes):
    return {'profile': profile, 'state': 'complete', 'observed_at': NOW,
            'total': len(rows), 'emitted': len(rows), 'limit': 2000, 'digest': digest(rows), **changes}


def install(state, records, scopes=None, profiles=None, workers=0):
    profiles = profiles or ['default', 'empty']
    if scopes is None:
        scopes = [scope(records), scope([], 'empty')]
    info = {'gateway': 'mini', 'profiles': profiles,
            'session_inventory': {'version': 1, 'scope': 'user-facing', 'scopes': scopes}}
    with sqlite3.connect(state / 'hub.db') as db:
        revision = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM replica').fetchone()[0]
        db.execute("DELETE FROM replica WHERE gw='mini' AND coll IN ('sessions','gateway')")
        db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                   ('mini', 'gateway', 'info', 1, revision, json.dumps(info), int(NOW * 1000)))
        for i, value in enumerate(records):
            raw = {**value, 'session_inventory_record': value}
            db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                       ('mini', 'sessions', value['profile'] + '/' + value['id'], 1, revision + i + 2, json.dumps(raw), int(NOW * 1000)))
        for i in range(workers):
            raw = {'id': 'worker-' + str(i), 'profile': 'default', 'source': 'kanban', 'archived': True}
            db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                       ('mini', 'sessions', 'default/' + raw['id'], 1, revision + i + 100, json.dumps(raw), int(NOW * 1000)))


def test_complete_projection_ignores_legacy_saturation_and_retains_exact_tip(hub):
    hv, state = hub
    install(state, [record()], workers=2010)
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is False and data['total'] == 1
    assert data['sessions'][0]['id'] == 'tip'
    assert data['sessions'][0]['outcome'] == record()['outcome']
    assert [s['state'] for s in data['session_inventory']['scopes']] == ['complete', 'complete']


@pytest.mark.parametrize('reason', ['linked_ci_deploy_wait', 'linked_card_producer_wait'])
def test_canonical_external_wait_is_accepted_unchanged(hub, reason):
    hv, state = hub
    value = record()
    value['outcome']['status'].update(kind='waiting', presentation={'stripe':'external','reason_codes':[reason]})
    install(state, [value])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is False
    assert data['sessions'][0]['outcome'] == value['outcome']
    assert data['session_inventory']['scopes'][0]['status_unknown_ids'] == []


@pytest.mark.parametrize('state_name', ['producer_wait', 'external_running', 'external_unknown'])
def test_real_core_external_status_is_consumed_without_reduction(hub, state_name):
    core = pytest.importorskip('hermes_state_session_status')
    hv, state = hub
    value = record()
    identity = value['outcome']['status']['identity']
    snapshot = {'identity': identity, 'generation': 1,
                'sources': {name:{'identity':identity,'generation':1,'revision':'r1','current_revision':'r1','coverage':'complete'}
                            for name in core.REQUIRED_SOURCES},
                'turn': {'state':'succeeded','generation':1},
                'work': [{'kind':'card','id':'card:fixture','state':state_name}]}
    canonical = core.reduce_status(snapshot)
    assert canonical['coverage']['state'] == 'complete'
    assert canonical['kind'] == 'waiting' and canonical['presentation']['stripe'] == 'external'
    value['outcome']['status'] = canonical
    install(state, [value])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is False
    assert data['sessions'][0]['outcome']['status'] == canonical


@pytest.mark.parametrize('mutation', ['digest', 'count', 'stale', 'future', 'partial', 'unknown',
                                      'absent', 'duplicate', 'wrong_profile', 'overcap', 'bool_count'])
def test_manifest_refuses_skew_and_missing_or_failed_scopes(hub, mutation):
    hv, state = hub
    rows = [record()]
    scopes = [scope(rows), scope([], 'empty')]
    if mutation == 'digest': scopes[0]['digest'] = '0' * 64
    if mutation == 'count': scopes[0]['total'] = 2
    if mutation == 'stale': scopes[0]['observed_at'] = NOW - 451
    if mutation == 'future': scopes[0]['observed_at'] = NOW + 6
    if mutation in ('partial', 'unknown'): scopes[0]['state'] = mutation
    if mutation == 'absent': scopes.pop()
    if mutation == 'duplicate': scopes[1] = scopes[0]
    if mutation == 'wrong_profile': scopes[1]['profile'] = 'other'
    if mutation == 'overcap': scopes[0]['limit'] = 1
    if mutation == 'bool_count': scopes[0]['emitted'] = True
    install(state, rows, scopes=scopes)
    assert hv.sessions(gateway='mini', projection='orchestrator')['partial'] is True


@pytest.mark.parametrize('mutation', ['missing', 'malformed', 'ancestor', 'profile', 'gateway', 'coverage', 'foreign_stripe'])
def test_status_missing_malformed_or_wrong_identity_is_named_unknown(hub, mutation):
    hv, state = hub
    value = record()
    status = value['outcome']['status']
    if mutation == 'missing': value['outcome'] = {}
    if mutation == 'malformed': status['revision'] = '1'
    if mutation == 'ancestor': status['identity']['session_id'] = 'root'
    if mutation == 'profile': status['identity']['profile'] = 'other'
    if mutation == 'gateway': status['identity']['gateway'] = 'other'
    if mutation == 'coverage': status['coverage']['state'] = 'unknown'
    if mutation == 'foreign_stripe': status['presentation']['stripe'] = 'unsupported'
    install(state, [value])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is True
    assert data['session_inventory']['scopes'][0]['status_unknown_ids'] == ['tip']


def test_row_content_change_without_manifest_change_fails_closed(hub):
    hv, state = hub
    original = record()
    changed = copy.deepcopy(original)
    changed['outcome']['status']['revision'] = 2
    install(state, [changed], scopes=[scope([original]), scope([], 'empty')])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is True
    assert 'projection_digest_mismatch' in data['session_inventory']['scopes'][0]['reasons']


def test_digest_binds_liveness_as_well_as_substantive_content(hub):
    hv, state = hub
    original = record()
    moved = copy.deepcopy(original)
    moved['activity'] += 30
    moved['message_count'] = 9
    install(state, [moved], scopes=[scope([original]), scope([], 'empty')])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is True
    assert 'projection_digest_mismatch' in data['session_inventory']['scopes'][0]['reasons']
    changed = copy.deepcopy(moved)
    changed['title'] = 'Different'
    install(state, [changed], scopes=[scope([original]), scope([], 'empty')])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert 'projection_digest_mismatch' in data['session_inventory']['scopes'][0]['reasons']


def test_empty_profile_complete_distinct_from_failed_profile_and_absent_gateway(hub):
    hv, state = hub
    install(state, [])
    assert hv.sessions(gateway='mini', projection='orchestrator')['partial'] is False
    assert hv.sessions(gateway='missing', projection='orchestrator')['partial'] is True
    install(state, [], scopes=[scope([], state='unknown'), scope([], 'empty')])
    assert hv.sessions(gateway='mini', projection='orchestrator')['partial'] is True


def test_offline_source_does_not_certify_fresh_empty_scopes(hub):
    hv, state = hub
    install(state, [])
    with sqlite3.connect(state / 'hub.db') as db:
        db.execute("UPDATE meta SET v=? WHERE k='last_ok'", (str(NOW - 181),))
    assert hv.sessions(gateway='mini', projection='orchestrator')['partial'] is True


@pytest.mark.parametrize('failure', [RuntimeError, AssertionError, SyntaxError])
def test_validator_import_failure_is_cached_unknown(hub, monkeypatch, failure):
    hv, state = hub
    install(state, [record()])
    monkeypatch.setattr(hv, '_INVENTORY_STATUS_VALIDATOR', None)
    calls = []
    clock = [100.0]
    monkeypatch.setattr(hv.time, 'monotonic', lambda: clock[0])
    def broken(*args):
        calls.append(args)
        raise failure('broken sibling')
    monkeypatch.setattr(hv.importlib.util, 'spec_from_file_location', broken)
    for _ in range(2):
        data = hv.sessions(gateway='mini', projection='orchestrator')
        assert data['partial'] is True
        assert data['session_inventory']['scopes'][0]['status_unknown_ids'] == ['tip']
    assert len(calls) == 1
    assert hv._INVENTORY_STATUS_RETRY_AT == 130.0
    clock[0] = 129.999
    hv.sessions(gateway='mini', projection='orchestrator')
    assert len(calls) == 1
    clock[0] = 130.0
    hv.sessions(gateway='mini', projection='orchestrator')
    assert len(calls) == 2


def test_validator_invocation_failure_is_unknown(hub, monkeypatch):
    hv, state = hub
    install(state, [record()])
    def broken(outcome):
        raise RuntimeError('validator call failed')
    monkeypatch.setattr(hv, '_INVENTORY_STATUS_VALIDATOR', broken)
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is True
    assert data['session_inventory']['scopes'][0]['status_unknown_ids'] == ['tip']


def test_invalid_census_keeps_display_rows_without_authority(hub):
    hv, state = hub
    install(state, [record()], scopes=[scope([record()])])
    data = hv.sessions(gateway='mini', projection='orchestrator')
    assert data['partial'] is True
    assert [row['id'] for row in data['sessions']] == ['tip']
