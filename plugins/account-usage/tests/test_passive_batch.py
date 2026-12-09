"""Offline passive-observer proofs; no real CP outage or provider traffic.

Passive observations have no CP transaction today. Inject disconnect/HTTP 503 at
adapter boundaries to fence that property even if a future sink gains CP I/O.
Manual selection's synchronous, fail-closed checks are deliberately not mocked away.
"""
import importlib.util
import json
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).parents[1]


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('_passive_batch_test', ROOT / '__init__.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, '_state_path', lambda: str(tmp_path / 'last.json'))
    # Normal tests drive ticks explicitly; real-worker tests undo this one patch.
    monkeypatch.setattr(mod, '_worker', SimpleNamespace(is_alive=lambda: True))
    yield mod
    mod._stop_observation()
    if isinstance(mod._worker, threading.Thread) and mod._worker.ident is not None:
        mod._worker.join(timeout=1)
        assert not mod._worker.is_alive()


def record(name):
    return dict(entry_id=name, account_id='account-' + name, label=name, at=1)


def selected(plugin, name='B', request='r1'):
    agent = SimpleNamespace(_credential_pool=None, _account_usage_request_id=request)
    snapshot = SimpleNamespace(provider='anthropic', entry_id=name, account_id='account-' + name)
    plugin._observe_selected(agent, snapshot)
    return agent


def test_hooks_capture_only_and_coalesce_one_write_per_home(plugin, monkeypatch, tmp_path):
    path = plugin._state_path()
    write = Mock(wraps=plugin._write_batch)
    pushed = []
    monkeypatch.setattr(plugin, '_write_batch', write)
    monkeypatch.setattr(plugin, '_push_changed', pushed.append)
    for i in range(100):
        selected(plugin, str(i), str(i))
    assert not Path(path).exists() and pushed == [] and write.call_count == 0
    plugin._enqueue(path, 'openai-codex', record('C'))
    assert not Path(path).exists() and pushed == [] and write.call_count == 0
    plugin._flush_pending()
    assert write.call_count == 1
    data = json.loads(Path(path).read_text())
    assert data['anthropic']['entry_id'] == '99'
    assert data['openai-codex']['entry_id'] == 'C'
    assert pushed == ['anthropic', 'openai-codex']
    assert not plugin._pending


def test_homes_are_isolated_and_existing_providers_survive(plugin, tmp_path):
    p1, p2 = str(tmp_path / 'one.json'), str(tmp_path / 'two.json')
    Path(p1).write_text(json.dumps({'untouched': record('U')}))
    plugin._enqueue(p1, 'anthropic', record('A'))
    plugin._enqueue(p2, 'anthropic', record('B'))
    plugin._flush_pending()
    assert json.loads(Path(p1).read_text()) == {'untouched': record('U'), 'anthropic': record('A')}
    assert json.loads(Path(p2).read_text()) == {'anthropic': record('B')}
    assert list(tmp_path.glob('*.tmp')) == []


def test_selected_snapshot_deduplicates_later_hook_after_context_teardown(plugin, monkeypatch):
    agent = selected(plugin)
    agent._credential_pool_entry_id = 'A'
    agent._account_usage_observed_request = None
    monkeypatch.setattr(plugin, '_find_agent', lambda _: agent)
    assert plugin._on_api(provider='anthropic', api_request_id='r1') is None
    plugin._flush_pending()
    assert json.loads(Path(plugin._state_path()).read_text())['anthropic']['entry_id'] == 'B'


def test_notification_only_does_not_erase_pending_identity(plugin):
    selected(plugin)
    plugin._enqueue(plugin._state_path(), 'anthropic', None)
    plugin._flush_pending()
    assert json.loads(Path(plugin._state_path()).read_text())['anthropic']['entry_id'] == 'B'


@pytest.mark.parametrize('failure', [ConnectionResetError('CP disconnected'),
    HTTPError('https://example.com/cp', 503, 'unavailable', {}, None)])
def test_passive_sink_cp_failure_never_aborts_turn_and_drops_after_three_ticks(plugin, monkeypatch, failure):
    write = Mock(side_effect=failure)
    monkeypatch.setattr(plugin, '_write_batch', write)
    monkeypatch.setattr(plugin, '_find_agent', lambda _: None)
    pushed = Mock()
    monkeypatch.setattr(plugin, '_push_changed', pushed)
    response = object()
    def successful_call():
        result = response
        selected(plugin)
        assert plugin._on_api(provider='anthropic', api_request_id='r1') is None
        return result
    assert successful_call() is response
    for _ in range(plugin.MAX_FLUSH_ATTEMPTS + 2):
        plugin._flush_pending()
    assert write.call_count == 3
    assert not plugin._pending
    pushed.assert_not_called()
    assert successful_call() is response  # the next turn also survives


def test_retry_cannot_overwrite_newer_observation(plugin, monkeypatch):
    selected(plugin, 'old')
    def fail_with_concurrent_arrival(path, records):
        selected(plugin, 'new', 'r2')
        raise ConnectionResetError('offline')
    monkeypatch.setattr(plugin, '_write_batch', fail_with_concurrent_arrival)
    plugin._flush_pending()
    item = plugin._pending[(plugin._state_path(), 'anthropic')]
    assert item[0]['entry_id'] == 'new' and item[1] == 0


def test_transient_failure_recovers_on_next_tick(plugin, monkeypatch):
    selected(plugin)
    real = plugin._write_batch
    fail = Mock(side_effect=ConnectionResetError('offline'))
    monkeypatch.setattr(plugin, '_write_batch', fail)
    plugin._flush_pending()
    monkeypatch.setattr(plugin, '_write_batch', real)
    plugin._flush_pending()
    assert json.loads(Path(plugin._state_path()).read_text())['anthropic']['entry_id'] == 'B'
    assert not plugin._pending


def test_pending_and_request_dedupe_are_bounded(plugin, monkeypatch):
    monkeypatch.setattr(plugin, 'MAX_PENDING', 4)
    for i in range(1100):
        plugin._enqueue(str(i), 'anthropic', record(str(i)), str(i))
    assert len(plugin._pending) == 4
    assert len(plugin._observed_requests) == 1024
    assert ('1099', 'anthropic') in plugin._pending
    assert ('0', 'anthropic') not in plugin._pending


def test_contended_buffer_or_pool_never_waits(plugin, monkeypatch):
    entry = SimpleNamespace(id='A', label='A')
    pool = SimpleNamespace(_lock=threading.Lock(), _entries=[entry], _current_id='A')
    agent = SimpleNamespace(_credential_pool=pool, _credential_pool_entry_id='A')
    monkeypatch.setattr(plugin, '_find_agent', lambda _: agent)
    pool._lock.acquire()
    plugin._lock.acquire()
    try:
        # These calls would deadlock this test under blocking acquire.
        assert plugin._on_api(provider='anthropic') is None
        selected(plugin)
        assert not plugin._pending
    finally:
        plugin._lock.release()
        pool._lock.release()


def test_real_worker_io_cannot_hold_up_hooks_or_unload(plugin, monkeypatch):
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    def slow_write(path, records):
        entered.set()
        assert release.wait(2)
        raise ConnectionResetError('CP disconnected after wait')
    monkeypatch.setattr(plugin, '_write_batch', slow_write)
    monkeypatch.setattr(plugin, '_worker', None)
    monkeypatch.setattr(plugin, 'FLUSH_INTERVAL_S', .01)
    selected(plugin)
    try:
        assert entered.wait(1)
        def turn():
            selected(plugin, 'next', 'r2')
            plugin._on_api(provider='openrouter')
            plugin._stop_observation()
            returned.set()
        caller = threading.Thread(target=turn)
        caller.start()
        assert returned.wait(.5), 'turn/unload waited for external telemetry I/O'
        caller.join(1)
        assert not release.is_set()
    finally:
        release.set()
    plugin._worker.join(1)
    assert not plugin._worker.is_alive() and not plugin._pending


def test_default_cadence_is_15_seconds_and_daemon_is_lazy(plugin, monkeypatch):
    assert plugin.FLUSH_INTERVAL_S == 15.0
    waits = []
    class Clock:
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) == 3
    monkeypatch.setattr(plugin, '_stop', Clock())
    flush = Mock()
    monkeypatch.setattr(plugin, '_flush_pending', flush)
    plugin._flush_loop()
    assert waits == [15.0] * 3 and flush.call_count == 2
    # Restore an actual event for fixture cleanup.
    monkeypatch.setattr(plugin, '_stop', threading.Event())


@pytest.mark.parametrize('failure', [ConnectionResetError('offline'),
    HTTPError('https://example.com/cp', 503, 'unavailable', {}, None)])
def test_real_notification_adapter_cp_errors_are_fail_open(plugin, monkeypatch, failure):
    events = ModuleType('hermes_cli.plugin_events')
    events.broadcast_plugin_event = Mock(side_effect=failure)
    monkeypatch.setitem(sys.modules, 'hermes_cli.plugin_events', events)
    monkeypatch.setitem(sys.modules, 'tui_gateway.server', ModuleType('tui_gateway.server'))
    selected(plugin)
    plugin._flush_pending()
    assert events.broadcast_plugin_event.call_count == 1
    assert Path(plugin._state_path()).exists()
    assert plugin._on_api(provider='openrouter') is None


def test_capture_and_worker_start_errors_are_swallowed(plugin, monkeypatch):
    monkeypatch.setattr(plugin, '_find_agent', Mock(side_effect=ConnectionResetError('offline')))
    assert plugin._on_api(provider='anthropic') is None
    monkeypatch.setattr(plugin, '_worker', None)
    monkeypatch.setattr(threading.Thread, 'start', Mock(side_effect=RuntimeError('no threads')))
    selected(plugin)
    assert not plugin._lock.locked()
    # A subsequent enqueue can retry starting the daemon; no exception reaches caller.
    selected(plugin, 'C', 'r2')
