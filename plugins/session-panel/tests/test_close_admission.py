"""Interrupted launch must never leave two authorized close targets."""
import threading
import types

import pytest
from test_api_handoff import isolated, _held, _no_workers


@pytest.mark.parametrize('hold_at', ['bootstrap', 'target'])
def test_interrupted_launch_revokes_late_target(isolated, monkeypatch, hold_at):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls, workers = [], []
    original = threading.Thread

    class Delayed(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.delayed = self.name == 'session-panel-close' and not workers
            if self.delayed:
                workers.append(self)
                def interrupted_wait(timeout=None):
                    assert entered.wait(3)
                    raise KeyboardInterrupt('interrupted start wait')
                self._started.wait = interrupted_wait

        def _bootstrap_inner(self):
            if self.delayed and hold_at == 'bootstrap':
                entered.set()
                assert release.wait(5)
            super()._bootstrap_inner()

        def run(self):
            if self.delayed and hold_at == 'target':
                entered.set()
                assert release.wait(5)
            super().run()

    registration = types.SimpleNamespace(close=lambda: calls.append(registration))
    api._LOADER.facts_registration = registration
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading, 'Thread', Delayed)
            with pytest.raises(KeyboardInterrupt, match='interrupted start'):
                api._GENERATIONS.replace(path, timeout=.1)
        entry = api._LOADER.handoff_closes[id(registration)]
        assert entered.is_set() and not calls and old._successor is None
        if hold_at == 'bootstrap':
            assert entry[3].ident is None
        api._GENERATIONS.replace(path, timeout=.5)
        assert calls == [registration]
        assert old._successor is not None
    finally:
        release.set()
        for worker in workers:
            worker._started.wait = types.MethodType(threading.Event.wait, worker._started)
            worker._started.wait(3)
            worker.join(3)
    # Publication is safe only if the abandoned, genuinely launched target
    # cannot close the registration after its replacement did so.
    assert calls == [registration]
    assert not api._LOADER.handoff_closes


def test_failed_target_retains_custody_until_thread_exit(isolated, monkeypatch):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls, workers = [], []
    original = threading.Thread

    class TailHeld(original):
        def run(self):
            super().run()
            if self.name == 'session-panel-close':
                entered.set()
                assert release.wait(5)

    def close():
        calls.append(registration)
        if len(calls) == 1:
            raise RuntimeError('transient')

    registration = types.SimpleNamespace(close=close)
    api._LOADER.facts_registration = registration
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading, 'Thread', TailHeld)
            with pytest.raises(RuntimeError, match='close failed'):
                api._GENERATIONS.replace(path, timeout=.1)
        entry = api._LOADER.handoff_closes[id(registration)]
        workers.append(entry[3])
        assert entered.wait(3) and entry[1].is_set() and entry[3].is_alive()
        with pytest.raises(RuntimeError, match='close failed'):
            api._GENERATIONS.replace(path, timeout=.05)
        assert api._LOADER.handoff_closes[id(registration)] is entry
        assert calls == [registration] and old._successor is None
    finally:
        release.set()
        for worker in workers:
            worker.join(3)
    api._GENERATIONS.replace(path, timeout=.5)
    assert calls == [registration, registration]
