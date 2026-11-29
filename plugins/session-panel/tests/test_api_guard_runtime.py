"""Generation, negotiation and older-core startup contracts at real API seams."""
import asyncio
import builtins
import importlib.util
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest
import test_api_generation_reload as helpers
reloads = helpers.reloads


@pytest.mark.parametrize('supersede', [False, True])
def test_decision_completion_rechecks_current_api(reloads, monkeypatch, supersede):
    api, loader = reloads
    monkeypatch.setattr(api, '_API_CLAIMED', True)
    monkeypatch.setattr(loader, 'api_token', api._API_TOKEN, raising=False)
    monkeypatch.setattr(api, '_bound_external', lambda request: None)
    monkeypatch.setattr(api, '_request_profile', lambda: api.LAUNCH_PROFILE)
    calls = []
    feed = SimpleNamespace(stopped=threading.Event(),
        refresh_decision=lambda *args, **kwargs: {'bundle': {'raw': True}},
        decision_projection=lambda bundle: {'ready': True})
    monkeypatch.setitem(sys.modules, api._FEED_KEY, SimpleNamespace(PROCESS_FEED=feed))
    async def decision(read):
        result = read()
        if supersede:
            loader.api_token = object()
        return result
    class Readers:
        @staticmethod
        def _user_step_api():
            return SimpleNamespace(_on_decision=decision)
        def release(self):
            calls.append('released')
    monkeypatch.setattr(api, 'CoreReaders', Readers)
    result = asyncio.run(api.decision_refresh(api.DecisionRefreshBody(session='chat'), None))
    assert calls == ['released']
    if supersede:
        assert result.status_code == 503 and result.headers['Retry-After'] == '1'
    else:
        assert result['bundle'] == {'ready': True}


@pytest.mark.parametrize('supplied', [False, True])
def test_relay_factory_keeps_exact_captured_or_default_provider(reloads, monkeypatch, tmp_path, supplied):
    from hermes_cli import serve_producer_runtime as runtime
    api, _ = reloads
    descriptor = {'captured': True}
    default = {'default': True}
    binding = object()
    seen = []
    class Relay:
        def __init__(self, provider, **kwargs):
            seen.append((provider, kwargs))
        def bind_partition(self, actual):
            seen.append(actual)
    monkeypatch.setattr(runtime, 'ProjectionRelay', Relay)
    monkeypatch.setattr(api, '_panel_provider_spec', lambda: default)
    monkeypatch.setattr(api, 'panel_initial_payload', lambda actual: {'initial': actual is binding})
    relay = api.make_panel_relay(tmp_path, tmp_path/'runtime', 'generation', binding=binding,
                                 provider=descriptor if supplied else None)
    assert seen == [(descriptor if supplied else default,
                     {'home': tmp_path, 'runtime': tmp_path/'runtime', 'generation': 'generation',
                      'initial': {'initial': True}}), binding]
    assert relay.partition_check is api._partition_still_current


def test_initial_manifest_failure_has_no_phantom_relay_cleanup(reloads, monkeypatch):
    api, loader = reloads
    def unavailable():
        raise RuntimeError('capture unavailable')
    monkeypatch.setattr(api, '_panel_provider_spec', unavailable)
    with pytest.raises(RuntimeError, match='capture unavailable'):
        api._install_panel_lifecycle({}, None)
    assert loader.legacy_fenced is True
    assert getattr(loader, 'panel_lifecycle', None) is None


def test_incompatible_old_relay_off_stays_fenced_until_lifecycle_transition(reloads, monkeypatch):
    from hermes_cli import serve_producer_mode as mode
    api, loader = reloads
    relay = helpers.Relay({'old': True})
    monkeypatch.setattr(loader, 'external_projection', relay, raising=False)
    monkeypatch.setattr(api, '_panel_provider_spec', lambda: {'new': True})
    monkeypatch.setattr(mode, 'effective_external', lambda *args: False)
    monkeypatch.setattr(api, '_start_legacy_authorized', lambda: pytest.fail('premature legacy successor'))
    lifecycle = api._install_panel_lifecycle({}, None)
    assert relay.retired and ('close',) in relay.calls
    assert lifecycle.relay is None and lifecycle._legacy_running is False
    assert loader.legacy_fenced is True


def test_mounted_api_without_new_core_seam_starts_legacy_publication(reloads, monkeypatch):
    api, loader = reloads
    name = 'hermes_dashboard_plugin_legacy_compat_contract'
    path = Path(api.__file__)
    original_import = builtins.__import__
    original_thread = threading.Thread
    calls = []
    def compat_import(module, globals=None, locals=None, fromlist=(), level=0):
        if module == 'hermes_cli' and 'serve_producer_lifecycle' in fromlist:
            raise ImportError('old core without lifecycle seam')
        return original_import(module, globals, locals, fromlist, level)
    class Start:
        def start(self):
            calls.append('legacy-start')
        def is_alive(self):
            return False
    def thread(*args, **kwargs):
        return Start() if kwargs.get('name') == 'session-panel-start' else original_thread(*args, **kwargs)
    monkeypatch.setattr(threading, 'Thread', thread)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mounted = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mounted)
    with monkeypatch.context() as imports:
        imports.setattr(builtins, '__import__', compat_import)
        spec.loader.exec_module(mounted)
    assert calls == ['legacy-start']
    assert loader.starting.is_alive() is False
