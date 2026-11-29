"""Remaining manifest, captured-input and initial custody contracts."""
import hashlib
from types import SimpleNamespace

import pytest
import test_api_generation_reload as helpers
reloads = helpers.reloads


def test_manifest_dependency_inventory_omits_only_test_trees(reloads, monkeypatch, tmp_path):
    api, _ = reloads
    base = tmp_path/'plugins/session-panel/dashboard'
    base.mkdir(parents=True)
    (base/'producer_provider.py').write_text('value = 1\n')
    (base/'plugin_api.py').write_text('value = 2\n')
    expected = []
    for sibling in ('user-steps', 'hub-sync'):
        root = base.parents[1]/sibling
        (root/'tests').mkdir(parents=True)
        (root/'nested').mkdir()
        (root/'main.py').write_text('value = 3\n')
        (root/'nested/helper.py').write_text('value = 4\n')
        (root/'tests/forbidden.py').write_text('value = 5\n')
        expected.append({'root':str(root),'files':{
            str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (root/'main.py',root/'nested/helper.py')}})
    monkeypatch.setattr(api,'__file__',str(base/'plugin_api.py'))
    monkeypatch.setattr(api.CoreReaders,'_user_step_api',lambda:SimpleNamespace(
        _load=lambda name:SimpleNamespace(installation_paths=lambda:{})))
    monkeypatch.setattr(api,'_callback_bootstrap_mod',lambda:SimpleNamespace(capture_support=lambda registry:{}))
    monkeypatch.setattr(api,'_mitigation',lambda name:False)
    assert api._panel_provider_spec()['manifest']['dependencies'] == expected


@pytest.mark.parametrize('installation',[None, {'remote_sources':{'hub_db':'/captured/hub.db'}}])
def test_external_paths_use_captured_installation_or_empty_fallback(reloads, tmp_path, installation):
    api, _ = reloads
    ctx=SimpleNamespace(home=tmp_path,identity=('authorized',))
    reader=api.CoreReaders(home_context=ctx,installation=installation)
    expected=[tmp_path/'kanban/origin-ledger.db',tmp_path/'origin-work.db']
    if installation is not None:
        expected.append(api.Path('/captured/hub.db'))
    assert reader.external_paths()==expected


@pytest.mark.parametrize('installation',[None, {'remote_sources':{'hub_db':'/captured/hub.db'}}])
def test_reconcile_forwards_captured_remote_sources_or_none(reloads, monkeypatch, tmp_path, installation):
    api, _ = reloads
    ctx=SimpleNamespace(home=tmp_path,identity=('authorized',))
    reader=api.CoreReaders(home_context=ctx,installation=installation)
    calls=[]
    monkeypatch.setattr(reader,'_home_identity',lambda:{'install_id':'install','profile':'named'})
    monkeypatch.setattr(reader,'require_scope',lambda scope:None)
    monkeypatch.setattr(reader,'lineage',lambda session:[session])
    monkeypatch.setattr(reader,'_user_step_api',lambda:SimpleNamespace(
        panel_reconcile=lambda *args,**kwargs:calls.append((args,kwargs))))
    assert reader.reconcile_sources(['chat'])==set()
    assert calls==[((tmp_path,'chat',['chat']),dict(install_id='install',profile='named',
        bound=True,memo_scope=ctx.identity,remote_sources=None if installation is None else installation['remote_sources']))]


def test_pending_initial_external_owner_is_not_marked_legacy_running(reloads, monkeypatch):
    from hermes_cli import serve_producer_mode as mode
    api, loader=reloads
    monkeypatch.setattr(mode,'effective_external',lambda *args:True)
    monkeypatch.setattr(api,'_panel_provider_spec',lambda:{'fresh':True})
    monkeypatch.setattr(api,'_start_legacy_authorized',lambda:pytest.fail('external selection started legacy'))
    lifecycle=api._install_panel_lifecycle({},None)
    assert lifecycle._legacy_running is False
    assert loader.legacy_fenced is True


def test_manifest_failure_revokes_existing_relay_before_propagating(reloads, monkeypatch):
    api,loader=reloads
    relay=helpers.Relay({'old':True})
    monkeypatch.setattr(loader,'external_projection',relay,raising=False)
    def unavailable():
        raise RuntimeError('capture unavailable')
    monkeypatch.setattr(api,'_panel_provider_spec',unavailable)
    with pytest.raises(RuntimeError,match='capture unavailable'):
        api._install_panel_lifecycle({},None)
    assert relay.retired and ('close',) in relay.calls
    assert loader.external_projection is None
    assert loader.legacy_fenced is True
