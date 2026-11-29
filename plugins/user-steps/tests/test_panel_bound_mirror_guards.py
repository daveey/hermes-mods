"""Explicit writer configuration and disabled-source authority boundaries."""
import json

import pytest
import test_panel_explicit_reconcile as local_helpers
import test_panel_bound_remote as remote_helpers

world = local_helpers.world
remote_world = remote_helpers.remote_world


def make(w, memo_scope=None):
    home, _, _, api = w
    core = api._load('core')
    return api._load('bound_mirror').create(
        core, api._load('kanban_mirror'), home, core.ActionStore(home/'user-steps/actions.sqlite3'),
        install_id='a'*32, profile='named', memo_scope=memo_scope)


@pytest.mark.parametrize('config,message', [([], 'configuration must be a mapping'),
    (None, 'configuration must be a mapping'),
    ({'kanban':[]}, 'kanban configuration'),({'kanban':{'sync':[]}}, 'sync configuration'),
    ({'kanban':{'sync':{'enabled':1}}}, 'enabled must be boolean'),
    ({'kanban':{'sync':{'enabled':'true'}}}, 'enabled must be boolean')])
def test_invalid_configuration_never_constructs_a_writer(world, config, message):
    (world[0]/'config.yaml').write_text(json.dumps(config))
    with pytest.raises(ValueError, match=message):
        make(world)


@pytest.mark.parametrize('config', ['{}', 'kanban:\n  sync:\n    enabled: false\n    gateway: source\n'])
def test_json_and_yaml_configuration_keep_local_writer_available(world, config):
    (world[0]/'config.yaml').write_text(config)
    writer = make(world)
    core = world[3]._load('core')
    owner = core.server_owner('session-a', install_id='a'*32, profile='named')
    assert writer.remote.reconcile(owner) is True
    assert writer.remote.membership_capture(owner) is None
    assert writer.remote.input_stamp(world[0]/'state.db') is None


def test_missing_config_and_uncaptured_memo_never_share_cache_custody(world):
    first, second = make(world), make(world)
    core = world[3]._load('core')
    owner = core.server_owner('session-a',install_id='a'*32,profile='named')
    module = world[3]._load('kanban_mirror')
    assert module._owner_key(first,owner) != module._owner_key(second,owner)
    assert first.remote.reconcile(owner) is True


@pytest.mark.parametrize('gateway', [None,'','foreign/gateway'])
def test_unavailable_remote_gateway_rejects_unknown_identity(world, gateway):
    (world[0]/'config.yaml').write_text(json.dumps({'kanban':{'sync':{'gateway':gateway}}}))
    with pytest.raises(OSError,match='courier gateway unavailable'):
        make(world).remote.gateway()


def test_disabled_remote_preserves_preexisting_asks_without_departure_authority(remote_world):
    w = remote_world
    assert w[5]() == []
    before = remote_helpers.remote_rows(w)
    assert before
    (w[0]/'config.yaml').write_text('{"kanban":{"sync":{"enabled":false,"gateway":"source"}}}')
    deferred = w[5]()
    assert deferred
    assert remote_helpers.remote_rows(w) == before
    api = w[1]
    core = api._load('core')
    factory = api._load('bound_mirror')
    writer = factory.create(core,api._load('kanban_mirror'),w[0],
        core.ActionStore(w[0]/'user-steps/actions.sqlite3'),install_id='a'*32,profile='named')
    assert writer.remote.gateway() == 'source'
    with pytest.raises(OSError,match='retained bindings'):
        writer.remote.reconcile(w[4])


def test_enabled_remote_without_captured_paths_refuses_instead_of_reading_ambient(world):
    (world[0]/'config.yaml').write_text('{"kanban":{"sync":{"enabled":true,"gateway":"source"}}}')
    writer=make(world)
    core=world[3]._load('core')
    owner=core.server_owner('session-a',install_id='a'*32,profile='named')
    with pytest.raises(OSError,match='acquisition unavailable'):
        writer.remote.reconcile(owner)


def test_disabled_remote_ignores_even_supplied_installation_paths(world):
    (world[0]/'config.yaml').write_text('{"kanban":{"sync":{"enabled":false,"gateway":"source"}}}')
    home,_,_,api=world
    core=api._load('core')
    writer=api._load('bound_mirror').create(core,api._load('kanban_mirror'),home,
        core.ActionStore(home/'user-steps/actions.sqlite3'),install_id='a'*32,profile='named',
        remote_sources={})
    owner=core.server_owner('session-a',install_id='a'*32,profile='named')
    assert writer.remote.reconcile(owner) is True


def test_captured_empty_memo_scope_shares_only_identical_incarnation(world):
    first,second=make(world,memo_scope=()),make(world,memo_scope=())
    other=make(world,memo_scope=('recreated',))
    core=world[3]._load('core')
    owner=core.server_owner('session-a',install_id='a'*32,profile='named')
    key=world[3]._load('kanban_mirror')._owner_key
    assert key(first,owner)==key(second,owner)
    assert key(first,owner)!=key(other,owner)
