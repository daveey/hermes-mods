"""Mounted API generations retire closures and negotiate the complete provider descriptor."""
import importlib.util
from pathlib import Path
import sys
import types
import shutil

import pytest

lifecycle_mod = pytest.importorskip('hermes_cli.serve_producer_lifecycle')
ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'dashboard/plugin_api.py')
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    return api


class Relay:
    retired = False
    partitioned = False

    def __init__(self, provider):
        self.config = {'provider': provider}
        self.calls = []

    def set_event_sink(self, sink):
        self.calls.append(('sink', sink))

    def withdraw(self):
        self.retired = True
        self.calls.append(('withdraw',))

    def close(self, **kwargs):
        self.calls.append(('close',))
        return True


@pytest.fixture
def reloads(tmp_path, monkeypatch):
    loader = types.ModuleType('_session_panel_feed_loader')
    monkeypatch.setitem(sys.modules, loader.__name__, loader)
    monkeypatch.delitem(sys.modules, '_session_panel_feed_core', raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(sys, 'argv', ['hermes', 'serve'])
    monkeypatch.delenv('HERMES_SERVE_PANEL_EXTERNAL', raising=False)
    monkeypatch.delenv('HERMES_SERVE_PRODUCERS_EXTERNAL', raising=False)
    import hermes_cli.serve_producer_retirement as retirement
    monkeypatch.setattr(retirement, 'bind_panel', lambda *a, **kw: types.SimpleNamespace(participant=None))
    monkeypatch.setattr(lifecycle_mod.PanelLifecycle, 'start_watching', lambda self: None)
    monkeypatch.setattr(lifecycle_mod.PanelLifecycle, 'stop_watching', lambda self: self._stop.set())
    # Keep imports source-only, without a legacy source owner.

    api = load('_generation_reload_one')
    api._original_start_legacy = api._start_legacy_authorized
    monkeypatch.setattr(api, '_start_legacy_authorized', lambda: True)
    yield api, loader
    for name in ('_generation_reload_one', '_generation_reload_two'):
        sys.modules.pop(name, None)


@pytest.mark.parametrize('changed', [False, True])
def test_reload_compares_complete_descriptor_and_replaces_watcher(reloads, monkeypatch, changed):
    one, loader = reloads
    descriptor = {'path': '/provider', 'sha256': 'provider', 'manifest': {'support': 'old', 'callbacks': []}}
    monkeypatch.setattr(one, '_panel_provider_spec', lambda: descriptor)
    old = one.install_panel_lifecycle({})
    relay = Relay(descriptor)
    old.relay, old.state = relay, 'external'
    one.attach_external(relay)
    two = load('_generation_reload_two')
    monkeypatch.setattr(two, '_start_legacy_authorized', lambda: True)
    successor = {**descriptor, 'manifest': {'support': 'new', 'callbacks': []}} if changed else descriptor
    monkeypatch.setattr(two, '_panel_provider_spec', lambda: successor)
    new = two.install_panel_lifecycle({})
    assert old._stop.is_set(), 'superseded watcher must be retired'
    assert loader.panel_lifecycle is new and new is not old
    if changed:
        assert relay.retired and ('close',) in relay.calls
        assert loader.external_projection is None
        assert new.relay is None, 'incompatible authority must negotiate again, never inherit old bytes'
        assert two._legacy_http_unavailable(), 'no legacy fallback while external successor is pending'
    else:
        assert not relay.retired
        assert loader.external_projection is relay and new.relay is relay
        assert relay.calls[-1] == ('sink', two._emit), 'adoption must replace the old event closure'
    old.poll_once()
    assert old.state == 'unavailable', 'retained watcher cannot start another transition'


def test_old_routes_and_lifecycle_closures_are_fenced(reloads, monkeypatch):
    one, loader = reloads
    descriptor = {'path': '/provider', 'manifest': {}}
    monkeypatch.setattr(one, '_panel_provider_spec', lambda: descriptor)
    old = one.install_panel_lifecycle({})
    two = load('_generation_reload_two')
    monkeypatch.setattr(two, '_panel_provider_spec', lambda: descriptor)
    monkeypatch.setattr(two, '_start_legacy_authorized', lambda: True)
    two.install_panel_lifecycle({})
    # These closures must not even look up a current relay or schedule legacy work.
    monkeypatch.setattr(one, '_bound_external', lambda *a: pytest.fail('obsolete route reached relay'))
    assert one.status(None).status_code == 503
    assert one.start_publication() is False
    with pytest.raises(RuntimeError, match='superseded'):
        old._make_relay()
    with pytest.raises(RuntimeError, match='superseded'):
        one.attach_external(Relay(descriptor))
    with pytest.raises(RuntimeError, match='superseded'):
        one._original_start_legacy()
    with pytest.raises(RuntimeError, match='superseded'):
        one.install_panel_lifecycle({})
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(one.router)
    with TestClient(app) as client:
        for path in ('/changes', '/decision-refresh'):
            response = client.post(path, json={'session': 'chat', 'sessions': ['chat']})
            assert response.status_code == 503
            assert response.headers['retry-after'] == '1'
    monkeypatch.setattr(one, 'push_payload', lambda *a: pytest.fail('obsolete event transformed'))
    one._emit({})
    with pytest.raises(RuntimeError, match='superseded'):
        one._emit_with_receipt({})


def test_mounted_byte_distinct_tree_revalidates_before_http(reloads, tmp_path, monkeypatch):
    one, loader = reloads
    relay = Relay(one._panel_provider_spec())
    one.attach_external(relay)
    copied = tmp_path / 'plugins/session-panel/dashboard'
    shutil.copytree(ROOT / 'dashboard', copied, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(ROOT.parent / 'kanban_inventory.py', copied.parents[1] / 'kanban_inventory.py')
    for sibling in ('user-steps', 'hub-sync'):
        shutil.copytree(ROOT.parent / sibling, copied.parents[1] / sibling,
                        ignore=shutil.ignore_patterns('__pycache__'))
    with (copied / 'plugin_api.py').open('a') as source:
        source.write('\n# byte-distinct mounted generation\n')
    name = 'hermes_dashboard_plugin_generation_revalidation'
    spec = importlib.util.spec_from_file_location(name, copied / 'plugin_api.py')
    assert spec is not None and spec.loader is not None
    mounted = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mounted)
    spec.loader.exec_module(mounted)
    assert relay.retired and ('close',) in relay.calls
    assert loader.external_projection is None
    assert loader.panel_lifecycle._provider_descriptor['path'] == str(copied / 'producer_provider.py')
    # All source/negotiation work was import-side. Neither route may retry it.
    monkeypatch.setattr(mounted, '_panel_provider_spec', lambda: pytest.fail('manifest read on HTTP'))
    monkeypatch.setattr(mounted, 'install_panel_lifecycle', lambda: pytest.fail('lifecycle on HTTP'))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(mounted.router)
    with TestClient(app) as client:
        assert client.get('/status').status_code == 503
        assert client.post('/changes', json={'sessions': ['chat']}).status_code == 503
