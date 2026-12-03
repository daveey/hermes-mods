"""Foreground closeout hooks never borrow the projection's unbounded lock wait."""
import importlib.util
import threading
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('closeout_contention', Path(__file__).parents[1] / '__init__.py')
plugin = importlib.util.module_from_spec(spec)
plugin.__package__ = ''
spec.loader.exec_module(plugin)


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.delenv('CHAT_CLOSEOUT_OFF', raising=False)
    led = plugin.core.Ledger(tmp_path / 'ledger.db')
    led.write('chat', batch=['default/t_work'], open=['default/t_work'])
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(plugin, '_reconcile_asks', lambda *a: {})
    monkeypatch.setattr(plugin, 'session_proof', lambda *a: False)
    monkeypatch.setattr(plugin, 'read_cards', lambda ids: {'default/t_work': {'status': 'running'}})
    return led


def test_post_returns_and_next_closeout_read_waits_for_stamp(hooks, monkeypatch):
    lock = threading.Lock()
    release = threading.Event()
    held = threading.Event()
    entered = threading.Event()

    def holder():
        with lock:
            held.set()
            release.wait(60)

    def ids(sid):
        entered.set()
        with lock:
            return ['default/t_work']

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(1)
    monkeypatch.setattr(plugin, 'open_card_ids', ids)
    try:
        before = time.monotonic()
        plugin.post_llm_call(session_id='chat', platform='desktop')
        assert time.monotonic() - before < 1
        assert entered.wait(1)
        assert hooks.get('chat').get('stamped_at') is None
        # Busy work must not be overtaken by the next turn's ledger read.
        reads = []
        original = hooks.get
        monkeypatch.setattr(hooks, 'get', lambda sid: (reads.append(sid), original(sid))[1])
        before = time.monotonic()
        assert plugin.pre_llm_call(session_id='chat', platform='desktop') is None
        assert time.monotonic() - before < 1
        assert not reads
        release.set()
        # No sleeps/poll loop: synchronize with the same hook barrier.
        assert plugin._flush_turn_end('chat', timeout=5)
        assert original('chat')['stamped_at'] is not None
        plugin.pre_llm_call(session_id='chat', platform='desktop')
        assert reads
    finally:
        release.set()
        thread.join(2)
        plugin._flush_turn_end('chat', timeout=5)


def test_prefinal_contended_probe_is_bounded(hooks, monkeypatch):
    release = threading.Event()
    entered = threading.Event()

    def backed(sid):
        entered.set()
        release.wait(60)
        return False

    monkeypatch.setattr(plugin, '_backed', backed)
    try:
        before = time.monotonic()
        out = plugin.pre_final_gate(session_id='chat', platform='desktop', final_response="I'll report back when it finishes.")
        assert time.monotonic() - before < 1
        assert entered.wait(1)
        assert out is None
    finally:
        release.set()
        plugin._flush_gate('chat', timeout=5)


def test_deferred_stamp_keeps_observed_inputs(hooks, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(plugin, 'open_card_ids', lambda sid: (release.wait(60), ['default/t_work'])[1])
    seen = []
    original = plugin.core.record_turn_end

    def record(*args, **kwargs):
        seen.append(kwargs['observed_sig'])
        return original(*args, **kwargs)

    monkeypatch.setattr(plugin.core, 'record_turn_end', record)
    plugin._state.setdefault('observed', {})['chat'] = 'original-generation'
    try:
        plugin.post_llm_call(session_id='chat', platform='desktop')
        plugin._state['observed']['chat'] = 'new-generation'
        release.set()
        assert plugin._flush_turn_end('chat', timeout=5)
        assert seen == ['original-generation']
        assert plugin._state['observed']['chat'] == 'new-generation'
    finally:
        release.set()
        plugin._flush_turn_end('chat', timeout=5)


@pytest.mark.parametrize('finish_at_snapshot', [False, True])
def test_deferred_stamp_blocks_background_duplicate_wake(hooks, monkeypatch, finish_at_snapshot):
    led = hooks
    cards = {'default/t_work': {'status': 'done'}}
    led.write('chat', batch=['default/t_work'], open=[])
    monkeypatch.setattr(plugin, 'read_cards', lambda ids, **k: cards)
    monkeypatch.setattr(plugin, '_lineage', lambda sid: [sid])
    monkeypatch.setattr(plugin, '_named_cards', lambda *a: {})
    assert plugin.pre_llm_call(session_id='chat', platform='desktop').get('context')
    assert led.get('chat')['closing'] is not None
    release = threading.Event()
    monkeypatch.setattr(plugin, 'open_card_ids', lambda sid: (release.wait(5), [])[1])
    calls = []
    def wake(sid, *a, **k):
        calls.append(sid)
        return 'started'
    try:
        plugin.post_llm_call(session_id='chat', platform='desktop', conversation_history=[
            {'role': 'assistant', 'content': 'Reported.', 'finish_reason': 'stop'}])
        assert not plugin._flush_turn_end('chat', timeout=0)
        if finish_at_snapshot:
            original_pending = led.pending
            def pending():
                rows = original_pending()
                release.set()
                assert plugin._flush_turn_end('chat', timeout=5)
                return rows
            monkeypatch.setattr(led, 'pending', pending)
        plugin.wake_tick(now=10_000, wake=wake, unseen={}, last_user=lambda _: 0,
                         read=lambda *_a, **_k: cards)
        assert calls == []
    finally:
        release.set()
        assert plugin._flush_turn_end('chat', timeout=5)
    plugin.wake_tick(now=10_030, wake=wake, unseen={}, last_user=lambda _: 0,
                     read=lambda *_a, **_k: cards)
    assert calls == []
    assert led.get('chat')['done_sig']


@pytest.mark.parametrize('scoped', [False, True])
def test_profile_stamp_blocks_unscoped_host_wake(hooks, monkeypatch, tmp_path, scoped):
    scope = pytest.importorskip('hermes_scope')
    led = hooks
    cards = {'default/t_work': {'status': 'done'}}
    led.write('chat', batch=['default/t_work'], open=[])
    monkeypatch.setattr(plugin, 'read_cards', lambda ids, **k: cards)
    monkeypatch.setattr(plugin, '_lineage', lambda sid: [sid])
    monkeypatch.setattr(plugin, '_named_cards', lambda *a: {})
    profile_home = tmp_path / 'profiles' / 'work'
    profile_home.mkdir(parents=True)
    release = threading.Event()
    calls = []
    errors = []
    token = scope.push_state(home=str(profile_home)) if scoped else None
    try:
        assert plugin.pre_llm_call(session_id='chat', platform='desktop').get('context')
        monkeypatch.setattr(plugin, 'open_card_ids', lambda sid: (release.wait(10), [])[1])
        plugin.post_llm_call(session_id='chat', platform='desktop', conversation_history=[
            {'role': 'assistant', 'content': 'Reported.', 'finish_reason': 'stop'}])
        assert not plugin._flush_turn_end('chat', timeout=0)
    finally:
        if token is not None:
            scope.pop_state(token)

    def host_pass():
        try:
            plugin.wake_tick(now=10_000, wake=lambda sid, *a, **k: calls.append(sid) or 'started',
                             unseen={}, last_user=lambda _: 0, read=lambda *_a, **_k: cards)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=host_pass)
    try:
        thread.start()
        thread.join(5)
        assert not thread.is_alive()
        assert not errors
        assert calls == [], 'profile stamp must fence the unscoped host consumer'
    finally:
        release.set()
        thread.join(5)
        # Flush from the submitting scope too so RED cleanup cannot leak work.
        token = scope.push_state(home=str(profile_home)) if scoped else None
        try:
            assert plugin._flush_turn_end('chat', timeout=5)
        finally:
            if token is not None:
                scope.pop_state(token)
    assert led.get('chat')['done_sig']
    host_pass()
    assert not errors
    assert calls == []


def test_failed_thread_start_does_not_poison_lane(monkeypatch):
    lane = plugin.hook_work.Lanes()
    with monkeypatch.context() as m:
        def fail(thread):
            raise RuntimeError('cannot start fixture thread')
        m.setattr(threading.Thread, 'start', fail)
        with pytest.raises(RuntimeError, match='cannot start fixture thread'):
            lane.submit('s', lambda: 'lost')
    assert lane.flush('s', timeout=0)
    assert lane.submit('s', lambda: 'recovered').result(timeout=2) == 'recovered'


def test_lane_fifo_and_submission_context():
    import contextvars
    lane = plugin.hook_work.Lanes()
    var = contextvars.ContextVar('fixture_profile', default='unknown')
    release = threading.Event()
    seen = []
    var.set('first')
    first = lane.submit('s', lambda: (release.wait(2), seen.append(var.get())))
    var.set('second')
    second = lane.submit('s', lambda: seen.append(var.get()))
    release.set()
    second.result(timeout=3)
    assert seen == ['first', 'second']
    assert first.done()


def test_completed_probe_is_not_reused():
    lane = plugin.hook_work.Lanes()
    in_callback = threading.Event()
    release = threading.Event()
    running = threading.Event()
    proceed = threading.Event()
    future = lane.submit('s', lambda: (running.set(), proceed.wait(2), 'old')[-1])
    assert running.wait(1)
    def callback(f):
        in_callback.set()
        release.wait(2)
    future.add_done_callback(callback)
    proceed.set()
    assert in_callback.wait(1)
    new = lane.submit('s', lambda: 'new', reuse=True)
    try:
        assert new is not future
    finally:
        release.set()
    assert new.result(timeout=3) == 'new'




def test_reload_keeps_pending_stamp_barrier(hooks, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(plugin, 'open_card_ids', lambda sid: (release.wait(5), ['default/t_work'])[1])
    plugin.post_llm_call(session_id='chat', platform='desktop')
    reloaded = importlib.util.module_from_spec(spec)
    reloaded.__package__ = ''
    spec.loader.exec_module(reloaded)
    monkeypatch.setattr(reloaded, 'ledger', lambda: hooks)
    try:
        assert reloaded._turn_ends is plugin._turn_ends
        assert not reloaded._flush_turn_end('chat', timeout=0)
    finally:
        release.set()
        assert reloaded._flush_turn_end('chat', timeout=5)
