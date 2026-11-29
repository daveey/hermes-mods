"""Captured credential path contract and refusal controls (synthetic paths only)."""
from pathlib import Path

import pytest
import test_panel_bound_remote as remote_helpers
import test_panel_explicit_reconcile as local_helpers

remote_world = remote_helpers.remote_world
world = local_helpers.world


def sources(w, paths=None, sync=None):
    home, api, original, *_ = w
    return api._load('bound_remote').Sources(api._load('core'), api._load('kanban_mirror')._remote_module(),
        home, {'kanban': {'sync': sync or {}}}, original if paths is None else paths, 'named')


@pytest.mark.parametrize('mutation', ['not-mapping','missing','extra','non-string','relative'])
def test_explicit_path_descriptor_refuses_malformed_before_source_read(remote_world, mutation):
    paths = dict(remote_world[2])
    if mutation == 'not-mapping':
        paths = list(paths)
    elif mutation == 'missing':
        del paths['hub_db']
    elif mutation == 'extra':
        paths['ambient'] = '/unused'
    elif mutation == 'non-string':
        paths['hub_db'] = 12
    else:
        paths['hub_db'] = 'relative'
    with pytest.raises(OSError, match='installation sources'):
        sources(remote_world, paths)


@pytest.mark.parametrize('value,message', [('~/gateway.key','account home'),
                                           ('relative.key','key directory')])
def test_older_descriptor_cannot_infer_expansion_from_child_environment(remote_world, monkeypatch, value, message):
    monkeypatch.setenv('HOME', str(remote_world[0]))
    monkeypatch.chdir(remote_world[0])
    with pytest.raises(OSError, match=message):
        sources(remote_world, sync={'key_file':value})._key_path()


def test_expanded_path_uses_captured_account_not_profile_or_cwd(remote_world, monkeypatch):
    home = remote_world[0]
    paths = dict(remote_world[2], account_home=str(home.parent), working_directory=str(home))
    monkeypatch.setenv('HOME','/not-the-captured-account')
    monkeypatch.chdir(home.parent)
    assert sources(remote_world,paths,{'key_file':'~'})._key_path() == home.parent
    assert sources(remote_world,paths,{'key_file':'~/keys/gateway'})._key_path() == home.parent/'keys/gateway'
    assert sources(remote_world,paths,{'key_file':'key'})._key_path() == home/'key'
    assert sources(remote_world,paths)._key_path() == Path(paths['key_file'])


def test_missing_explicit_named_account_refuses_without_current_account(remote_world, monkeypatch):
    import pwd
    def missing(name):
        assert name == 'missing-fixture-account'
        raise KeyError(name)
    monkeypatch.setattr(pwd,'getpwnam',missing)
    with pytest.raises(OSError,match='named account'):
        sources(remote_world,sync={'key_file':'~missing-fixture-account/key'})._key_path()


def test_serving_lifecycle_captures_expansion_bases(remote_world, monkeypatch):
    from hermes_cli import kanban_capability_registry
    home, api, *_ = remote_world
    monkeypatch.setattr(Path,'home',lambda: home)
    monkeypatch.setattr(kanban_capability_registry,'hub_db_path',lambda:home/'hub.db')
    monkeypatch.chdir(home.parent)
    captured = api._load('bound_remote').installation_paths()
    assert captured == {'hub_db':str(home/'hub.db'),
        'mail_config':str(home/'.config/hermes-mail/config.json'),
        'key_file':str(home/'.config/hermes-mail/gateway.key'),
        'account_home':str(home), 'working_directory':str(home.parent)}
