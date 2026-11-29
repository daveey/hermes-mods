"""Behavioral API input controls: no producer exec, live owners, or polling sleeps."""
import asyncio
from pathlib import Path
import types

import pytest
from fastapi.responses import Response

import test_api_generation_reload as helpers

reloads = helpers.reloads


def claim(api, loader, monkeypatch, current=True):
    monkeypatch.setattr(api, '_API_CLAIMED', True)
    monkeypatch.setattr(loader, 'api_token', api._API_TOKEN if current else object(), raising=False)


def test_current_emit_delivers_transformed_payload(reloads, monkeypatch):
    from hermes_cli import plugin_events
    api, loader = reloads
    claim(api, loader, monkeypatch)
    calls = []
    monkeypatch.setattr(api, 'push_payload', lambda body: {'projected': body})
    monkeypatch.setattr(plugin_events, 'broadcast_plugin_event', lambda *args: calls.append(args))
    api._emit({'rev': 7})
    assert calls == [('session-panel', 'changed', {'projected': {'rev': 7}})]


@pytest.mark.parametrize('fenced', [False, True])
def test_current_legacy_fence_honors_loader_selection(reloads, monkeypatch, fenced):
    api, loader = reloads
    claim(api, loader, monkeypatch)
    monkeypatch.setattr(loader, 'legacy_fenced', fenced, raising=False)
    assert api._legacy_fenced() is fenced


def test_ambient_reconciliation_does_not_require_explicit_identity(reloads, monkeypatch, tmp_path):
    api, _ = reloads
    readers = object.__new__(api.CoreReaders)
    calls = []
    monkeypatch.setattr(readers, '_explicit_home', lambda: None)
    monkeypatch.setattr(readers, '_home_identity', lambda: pytest.fail('ambient reader requested explicit identity'))
    monkeypatch.setattr(readers, 'require_scope', lambda scope: calls.append(scope))
    monkeypatch.setattr(readers, 'state_db', lambda: tmp_path / 'state.db')
    monkeypatch.setattr(readers, 'lineage', lambda session: [session])
    writer = types.SimpleNamespace(panel_reconcile=lambda *args, **kwargs: calls.append((args, kwargs)) or [])
    monkeypatch.setattr(readers, '_user_step_api', lambda: writer)
    assert readers.reconcile_sources(['chat']) == set()
    assert calls == ['user_steps', ((tmp_path, 'chat', ['chat']), {})]
    assert readers.reconcile_unreached == []


@pytest.mark.parametrize('external', [None, object()])
def test_nonprojection_inputs_never_become_bound_authority(reloads, monkeypatch, external):
    api, loader = reloads
    monkeypatch.setattr(loader, 'external_projection', external, raising=False)
    assert api._bound_external() is None


def test_same_generation_install_is_idempotent(reloads, monkeypatch):
    api, _ = reloads
    monkeypatch.setattr(api, '_panel_provider_spec', lambda: {'fixture': 'descriptor'})
    old = api.install_panel_lifecycle({})
    monkeypatch.setattr(old, 'stop_watching', lambda: pytest.fail('same generation stopped its watcher'))
    assert api.install_panel_lifecycle({}) is old


def test_selection_marker_is_not_a_relay(reloads, monkeypatch):
    api, loader = reloads
    marker = object()
    monkeypatch.setattr(loader, 'external_projection', marker, raising=False)
    monkeypatch.setattr(api, '_panel_provider_spec', lambda: pytest.fail('selection marker negotiated authority'))
    assert api._install_panel_lifecycle({}, None) is None
    assert loader.external_projection is marker
    assert loader.legacy_fenced is True


@pytest.mark.parametrize('case', [
    'loader', 'previous', 'loader-preferred', 'retired', 'previous-off',
    'different-installation', 'same-environ', 'changed-environ', 'external-off',
])
def test_relay_adoption_inputs_preserve_only_compatible_authority(reloads, monkeypatch, case):
    from hermes_cli import serve_producer_mode as mode
    from hermes_constants import get_default_hermes_root, get_hermes_home
    api, loader = reloads
    descriptor = {'fixture': 'descriptor'}
    monkeypatch.setattr(api, '_panel_provider_spec', lambda: descriptor)
    external = case != 'external-off'
    monkeypatch.setattr(mode, 'effective_external', lambda *args: external)
    relay = helpers.Relay(descriptor)
    relay.retired = case == 'retired'
    env = {'fixture': 'new'}
    previous = None
    if case not in ('loader', 'retired'):
        previous = types.SimpleNamespace(
            relay=relay, _superseded_state='off' if case == 'previous-off' else 'external',
            installation=Path(get_default_hermes_root(home=get_hermes_home())),
            _environ=env if case != 'changed-environ' else {'fixture': 'old'},
            revision_applied=31, _stamp_seen=('retained',))
        if case == 'different-installation':
            previous.installation = previous.installation / 'other-installation'
        if case == 'loader-preferred':
            previous.relay = helpers.Relay({'fixture': 'other'})
    monkeypatch.setattr(loader, 'external_projection', None if case == 'previous' else relay, raising=False)
    lifecycle = api._install_panel_lifecycle(env, previous)
    incompatible = case in ('retired', 'previous-off', 'different-installation')
    if incompatible:
        assert lifecycle.relay is None
        assert loader.external_projection is None
        assert ('withdraw',) in relay.calls and ('close',) in relay.calls
        assert loader.legacy_fenced is True
    else:
        assert lifecycle.relay is relay and loader.external_projection is relay
        assert ('withdraw',) not in relay.calls and ('close',) not in relay.calls
        assert relay.calls[-1] == ('sink', api._emit)
        assert relay.partition_check is api._partition_still_current
        if previous is not None:
            assert previous.relay is None
        copied = previous is not None and external and previous._environ == env
        assert (lifecycle.revision_applied == 31) is copied
        assert (lifecycle._stamp_seen == ('retained',)) is copied


@pytest.mark.parametrize('external', [False, True])
def test_feed_checks_external_before_legacy_authorization(reloads, monkeypatch, external):
    api, loader = reloads
    monkeypatch.setattr(loader, 'external_projection', object() if external else None, raising=False)
    monkeypatch.setattr(loader, 'legacy_fenced', False, raising=False)
    calls = []
    sentinel = object()
    monkeypatch.setattr(api, '_authorize_legacy', lambda: calls.append('authorize'))
    monkeypatch.setattr(api, '_feed_locked', lambda: calls.append('feed') or sentinel)
    if external:
        with pytest.raises(RuntimeError, match='external projection'):
            api.feed()
        assert calls == []
    else:
        assert api.feed() is sentinel
        assert calls == ['authorize', 'feed']


@pytest.mark.parametrize('route', ['changes', 'status', 'decision_refresh'])
def test_current_routes_reach_projection_without_starting_legacy(reloads, monkeypatch, route):
    from hermes_cli import serve_producer_runtime as runtime
    api, loader = reloads
    claim(api, loader, monkeypatch)
    monkeypatch.setattr(api, '_request_profile', lambda: api.LAUNCH_PROFILE)
    relay = object()
    monkeypatch.setattr(api, '_bound_external', lambda request: relay)
    calls = []
    def project(actual, command, **kwargs):
        assert actual is relay
        calls.append((command, kwargs))
        return Response(b'{"ready":true}', media_type='application/json')
    monkeypatch.setattr(runtime, 'projection_response', project)
    if route == 'status':
        response = api.status(None)
    elif route == 'changes':
        response = asyncio.run(api.changes(api.ChangesBody(sessions=['chat']), None))
    else:
        response = asyncio.run(api.decision_refresh(api.DecisionRefreshBody(session='chat'), None))
    assert response.status_code == 200 and response.body == b'{"ready":true}'
    assert len(calls) == 1
    assert calls[0][0]['_wire_identity'] == {'feed': api.FEED_ID, 'profile': api.LAUNCH_PROFILE}
    assert calls[0][1] == ({'consume': True} if route == 'decision_refresh' else {})


@pytest.mark.parametrize('current', [False, True])
def test_changes_response_identity_generation_guard(reloads, monkeypatch, current):
    api, loader = reloads
    claim(api, loader, monkeypatch, current)
    response = asyncio.run(api._changes_response(b'{"held":true}', None, None))
    assert response.status_code == (200 if current else 503)
    if current:
        assert response.body == b'{"held":true}'
    else:
        assert response.headers['Retry-After'] == '1'


@pytest.mark.parametrize('supersede', [False, True])
def test_gzip_completion_rechecks_generation(reloads, monkeypatch, supersede):
    api, loader = reloads
    claim(api, loader, monkeypatch)
    wire = b'{"held":"' + b'x' * 17000 + b'"}'
    encoded = api._gzip_changes(wire)
    assert encoded is not None
    calls = []
    async def lane(name, fn, actual, **kwargs):
        calls.append((name, actual))
        assert fn is api._gzip_changes
        if supersede:
            loader.api_token = object()
        return encoded
    monkeypatch.setattr(api, '_on_lane', lane)
    response = asyncio.run(api._changes_response(wire, 'gzip', None))
    assert calls == [('feed', wire)]
    assert response.status_code == (503 if supersede else 200)
    if supersede:
        assert 'content-encoding' not in response.headers
        assert response.headers['Retry-After'] == '1'
    else:
        assert response.body == encoded and response.headers['Content-Encoding'] == 'gzip'
