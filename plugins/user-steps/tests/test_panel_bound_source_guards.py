"""Adjacent controls for explicit remote source refusals and adapter forwarding."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest
import test_panel_bound_sources as helpers
import test_panel_bound_remote as remote_helpers
import test_panel_explicit_reconcile as local_helpers

world = local_helpers.world
remote_world = remote_helpers.remote_world


@pytest.mark.parametrize('gateway', [None, '', 'bad/gateway'])
def test_source_gateway_shape_refuses_before_projection(remote_world, gateway):
    source = helpers.sources(remote_world)
    assert source.gateway() == 'source'
    with closing(sqlite3.connect(remote_world[2]['hub_db'])) as connection, connection:
        connection.execute("UPDATE meta SET v=? WHERE k='gateway'",(gateway,))
    with pytest.raises(OSError,match='gateway mismatch'):
        source.gateway()


def test_gateway_configuration_and_owner_profile_are_bound(remote_world):
    assert helpers.sources(remote_world,sync={'gateway':'source'}).gateway() == 'source'
    with pytest.raises(OSError,match='gateway mismatch'):
        helpers.sources(remote_world,sync={'gateway':'other'}).gateway()
    source = helpers.sources(remote_world)
    owner = remote_world[4]
    assert source.cards(owner)
    with pytest.raises(OSError,match='owner profile'):
        source.cards(dict(owner,profile='foreign'))


@pytest.mark.parametrize('phase,mutation', [('membership','gateway'),('membership','stale'),
                                           ('membership','offline'),('owner','gateway'),
                                           ('owner','stale'),('owner','offline')])
def test_each_snapshot_view_is_independently_validated(remote_world, monkeypatch, phase, mutation):
    source = helpers.sources(remote_world)
    original = source.view_module.View
    calls = []
    def view(connection):
        result = original(connection)
        calls.append(result)
        selected = len(calls) == (1 if phase == 'membership' else 2)
        if selected:
            return SimpleNamespace(gateway='foreign' if mutation == 'gateway' else 'source',
                hub_stale=lambda:mutation == 'stale', offline_since=1 if mutation == 'offline' else None)
        return result
    monkeypatch.setattr(source.view_module,'View',view)
    with pytest.raises(OSError,match=phase+' projection unavailable'):
        source.cards(remote_world[4])
    assert len(calls) == (1 if phase == 'membership' else 2)


@pytest.mark.parametrize('period', [True, '1', float('nan'), float('inf'), -1])
def test_replica_interval_validation_precedes_replica_read(remote_world, monkeypatch, period):
    from hermes_cli import kanban_chat_links
    def forbidden(*args,**kwargs):
        pytest.fail('invalid interval reached replica read')
    monkeypatch.setattr(kanban_chat_links,'replica_cards',forbidden)
    with pytest.raises(ValueError,match='interval invalid'):
        helpers.sources(remote_world,sync={'links_reader':'replica','interval_seconds':period}).cards(remote_world[4])


@pytest.mark.parametrize('period,placement,unreadable', [(0,{},False),(1.5,{},False),
                                                    (0,[],False),(0,None,False),(0,{},True)])
def test_replica_admission_and_explicit_forwarding(remote_world, monkeypatch, period, placement, unreadable):
    from hermes_cli import kanban_chat_links
    from hermes_cli import kanban_origin_obligations
    home, _, _, _, owner, *_ = remote_world
    source = helpers.sources(remote_world,sync={'links_reader':'replica','interval_seconds':period})
    source.cfg['kanban']['placement'] = placement
    calls = []
    def replica(ids,gateway,statuses,**kwargs):
        calls.append('replica')
        assert ids == ['session-a'] and gateway == 'source' and statuses == ('blocked','triage')
        assert kwargs['profile'] == 'named' and kwargs['stale_ok'] is False
        assert all(path == home/'kanban/sync-shadow'/(slug+'.db') for slug,path in kwargs['replicas'])
        if unreadable:
            kwargs['unreadable_out'].append('broken')
        return kwargs['origin_cards']
    def preserve(cards,origin,**kwargs):
        calls.append('preserve')
        assert kwargs['placement_config'] == placement
        assert kwargs['machine_check'] == source._machine
        assert kwargs['profile'] == 'named' and kwargs['ids'] == ['session-a']
        return cards
    monkeypatch.setattr(kanban_chat_links,'replica_cards',replica)
    monkeypatch.setattr(kanban_origin_obligations,'preserve_origin_obligations',preserve)
    if unreadable:
        with pytest.raises(OSError,match='Board membership unavailable'):
            source.cards(owner)
    elif not isinstance(placement,dict):
        with pytest.raises(ValueError,match='placement configuration invalid'):
            source.cards(owner)
    else:
        assert source.cards(owner)
        assert calls == ['replica','preserve']


def test_real_board_replica_branch_and_missing_shadow_refusal(remote_world):
    from hermes_cli import kanban_db, kanban_db_sync
    import time
    source = helpers.sources(remote_world,sync={'links_reader':'replica','interval_seconds':0})
    shadows = []
    for slug,_ in source.core.kanban_boards(root=source.home):
        shadow = source.home/'kanban/sync-shadow'/(slug+'.db')
        shadow.parent.mkdir(parents=True,exist_ok=True)
        kanban_db.init_db(shadow)
        with closing(sqlite3.connect(shadow)) as target:
            kanban_db_sync.apply_sync_schema_steps(target)
            target.execute("INSERT INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) "
                           "SELECT ?,?,'','shadow' WHERE NOT EXISTS(SELECT 1 FROM kanban_sync_state)",
                           ('fixture-'+slug,'source'))
            target.execute('UPDATE kanban_sync_state SET pulled_at=?',(time.time(),))
            target.commit()
        shadows.append(shadow)
    assert shadows
    cards = source.cards(remote_world[4])
    assert any(row['id'] == 't_remote' for row in cards)
    shadows[0].unlink()
    with pytest.raises(OSError,match='Board membership unavailable'):
        source.cards(remote_world[4])


def test_machine_classifier_receives_explicit_authorized_home(remote_world, monkeypatch):
    from hermes_cli import kanban_session_provenance
    source = helpers.sources(remote_world)
    def machine(gateway,ids,**kwargs):
        assert gateway == 'remote' and ids == ['session-a']
        assert kwargs == dict(local_gateway='source',profile='named',home=remote_world[0])
        return set(ids)
    monkeypatch.setattr(kanban_session_provenance,'machine_sessions',machine)
    assert source._machine('remote','session-a',local_gateway='source',profile='named')


@pytest.mark.parametrize('mail,sync_url,key,expected', [([], 'https://fixture.invalid','fixture','mail configuration'),
    ({},12,'fixture','authenticated receipt'),({},None,'fixture','authenticated receipt'),
    ({'url':''},None,'fixture','authenticated receipt'),({},'https://fixture.invalid','  ','authenticated receipt')])
def test_receipt_authentication_refusals_precede_hub_construction(remote_world, monkeypatch, mail, sync_url, key, expected):
    from hermes_cli import kanban_sync_client
    source = helpers.sources(remote_world,sync={'url':sync_url})
    source.paths['mail_config'].write_text(json.dumps(mail))
    source.paths['key_file'].write_text(key)
    def forbidden(*args,**kwargs):
        pytest.fail('invalid authentication constructed transport')
    monkeypatch.setattr(kanban_sync_client,'Hub',forbidden)
    with pytest.raises((OSError,ValueError),match=expected):
        source.read({'args':{'source':{'gateway':'source'}}},'request')


@pytest.mark.parametrize('sync,mail,expected', [({}, {'hub_url':'https://hub.invalid'},'https://hub.invalid'),
    ({},{'url':'https://mail.invalid'},'https://mail.invalid'),
    ({'url':'https://sync.invalid'},{'hub_url':'https://hub.invalid','url':'https://mail.invalid'},'https://sync.invalid')])
def test_receipt_url_precedence_and_close(remote_world, monkeypatch, sync, mail, expected):
    from hermes_cli import kanban_sync_client
    source = helpers.sources(remote_world,sync=sync)
    source.paths['mail_config'].write_text(json.dumps(mail))
    source.paths['key_file'].write_text('synthetic-fixture-key')
    calls = []
    class Hub:
        def __init__(self,identity,**kwargs):
            assert identity.url == expected
        def _call(self,method,path):
            calls.append((method,path))
            return {'request':{}}
        def close(self):
            calls.append('close')
    monkeypatch.setattr(kanban_sync_client,'Hub',Hub)
    assert source.read({'args':{'source':{'gateway':'source'}}},'request') == {}
    assert calls == [('GET','/v2/sync/requests/request'),'close']


def test_non_mapping_receipt_is_explicitly_invalid_and_transport_closes(remote_world, monkeypatch):
    from hermes_cli import kanban_sync_client
    source = helpers.sources(remote_world,sync={'url':'https://fixture.invalid'})
    source.paths['key_file'].write_text('synthetic-fixture-key')
    closed = []
    class Hub:
        def __init__(self,*args,**kwargs):
            pass
        def _call(self,*args):
            return []
        def close(self):
            closed.append(True)
    monkeypatch.setattr(kanban_sync_client,'Hub',Hub)
    with pytest.raises(OSError,match='receipt invalid'):
        source.read({'args':{'source':{'gateway':'source'}}},'request')
    assert closed == [True]


def test_missing_gateway_row_refuses_with_typed_source_error(remote_world):
    source = helpers.sources(remote_world)
    with closing(sqlite3.connect(remote_world[2]['hub_db'])) as connection, connection:
        connection.execute("DELETE FROM meta WHERE k='gateway'")
    with pytest.raises(OSError, match='gateway mismatch'):
        source.gateway()


def test_nonfile_origin_ledger_is_not_opened_as_a_database(remote_world):
    source = helpers.sources(remote_world)
    ledger = source.home/'kanban/origin-ledger.db'
    ledger.unlink()
    ledger.mkdir()
    remote_helpers.publish(remote_world, origin_bindings=[], sessions=[
        {'gw':'source','profile':'named','session':'session-a','rel':'create-task'}])
    assert source.cards(remote_world[4])
    assert ledger.is_dir()


def test_empty_origin_does_not_open_unneeded_session_store(remote_world, monkeypatch):
    from hermes_cli import kanban_origin_ledger
    source = helpers.sources(remote_world)
    monkeypatch.setattr(kanban_origin_ledger, 'project', lambda *args, **kwargs: [])
    original = source.core._ro_connect
    def connect(path, **kwargs):
        if path == source.home / 'state.db':
            pytest.fail('empty origin read unrelated session store')
        return original(path, **kwargs)
    monkeypatch.setattr(source.core, '_ro_connect', connect)
    # Origin-only fixture task has no legacy membership once projection is empty.
    assert source.cards(remote_world[4]) == []


@pytest.mark.parametrize('has_version', [True, False])
def test_legacy_replica_version_is_forwarded_without_fabrication(remote_world, monkeypatch, has_version):
    from hermes_cli import kanban_session_activity
    source = helpers.sources(remote_world)
    remote_helpers.publish(remote_world, origin_bindings=[], sessions=[
        {'gw':'source','profile':'named','session':'session-a','rel':'create-task'}])
    if not has_version:
        with closing(sqlite3.connect(remote_world[2]['hub_db'])) as connection, connection:
            connection.execute('ALTER TABLE replica DROP COLUMN version')
    captured = []
    original = kanban_session_activity._project_replica
    def project(path, now, gateway, rows, info, last_ok, offline_since, **kwargs):
        captured.extend(rows)
        return original(path, now, gateway, rows, info, last_ok, offline_since, **kwargs)
    monkeypatch.setattr(kanban_session_activity, '_project_replica', project)
    assert source._legacy_links('source')
    assert captured and all(row[4] == (2 if has_version else None) for row in captured)
