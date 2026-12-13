"""Regression tests for graceful handling of executor/interpreter shutdown."""
from __future__ import annotations

import concurrent.futures.thread as cf_thread
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

DASHBOARD = Path(__file__).resolve().parents[1] / 'dashboard'
if str(DASHBOARD) not in sys.path:
    sys.path.insert(0, str(DASHBOARD))

import feed as feed_mod  # noqa: E402
from board_lane import BoardLane  # noqa: E402


def test_compute_all_ignores_shutdown_futures_error(caplog, monkeypatch):
    class Readers:
        def lineage(self, s):
            return [s]

        def linked(self, lineage):
            return []

        def done(self, lineage):
            return []

        def card(self, cid, board):
            return None

    f = feed_mod.Feed(Readers(), emit=lambda batch: None)
    f.stopped.set()

    def raise_shutdown(s, seq=None):
        raise RuntimeError('cannot schedule new futures after shutdown')

    monkeypatch.setattr(f, 'compute', raise_shutdown)
    with caplog.at_level(logging.WARNING, logger='session-panel'):
        out = f._compute_all_inner(['s1', 's2'])
    assert out == {}
    assert f.failures == {}
    assert not any('failed:' in r.message for r in caplog.records)


def test_compute_all_ignores_interpreter_shutdown_flag(caplog, monkeypatch):
    class Readers:
        pass

    f = feed_mod.Feed(Readers(), emit=lambda batch: None)

    def raise_interp_shutdown(s, seq=None):
        raise RuntimeError('cannot schedule new futures after interpreter shutdown')

    monkeypatch.setattr(f, 'compute', raise_interp_shutdown)
    monkeypatch.setattr(cf_thread, '_shutdown', True)
    with caplog.at_level(logging.WARNING, logger='session-panel'):
        out = f._compute_all_inner(['s1'])
    assert out == {}
    assert f.failures == {}
    assert not any('failed:' in r.message for r in caplog.records)


def test_board_lane_read_ignores_shutdown_futures_error(caplog, monkeypatch):
    class Readers:
        def release(self):
            pass

    f = feed_mod.Feed(Readers(), emit=lambda batch: None)
    lane = BoardLane(f, reader_factory=Readers)
    monkeypatch.setattr(f, 'compute', lambda *a, **kw: (_ for _ in ()).throw(
        RuntimeError('cannot schedule new futures after interpreter shutdown')))
    monkeypatch.setattr(cf_thread, '_shutdown', True)
    with caplog.at_level(logging.WARNING, logger='session-panel'):
        ok = lane._read('s1', 1, None, 0.0)
    assert ok is False
    assert 's1' not in f._board_failures
    assert not any('board hydration failed' in r.message for r in caplog.records)


def test_aurora_pass_reads_prefetch_handles_closed_pool():
    import plugin_api  # noqa: F401
    api_reader_support = sys.modules.get('_session_panel_api_reader_support')
    if api_reader_support is None:
        ns = {'threading': __import__('threading'), 'time': __import__('time'),
              'contextlib': __import__('contextlib'), 'copy': __import__('copy'),
              'dataclasses': __import__('dataclasses')}
        src = (DASHBOARD / 'api_reader_support.py').read_text()
        exec(compile(src, str(DASHBOARD / 'api_reader_support.py'), 'exec'), ns)
        cls = ns['_AuroraPassReads']
    else:
        cls = api_reader_support._AuroraPassReads

    pr = cls(SimpleNamespace())
    pr.close()
    # Should return cleanly without raising RuntimeError
    pr.prefetch([['s1']], ('ready',), 10)


@pytest.mark.parametrize('shutdown', [True, False])
def test_producer_tick_shutdown_exits_but_unrelated_errors_remain_visible(monkeypatch, caplog, shutdown):
    import threading
    import plugin_api as api

    calls, releases = [], []
    f = SimpleNamespace(stopped=threading.Event(), _cold=threading.Event(),
                        _wake=threading.Event(), lock=threading.RLock(),
                        readers=SimpleNamespace(release=lambda: releases.append(True)),
                        beat=lambda: None, _retry=set(), rev=0, interest={}, timing={})
    def tick():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError('cannot schedule new futures after interpreter shutdown'
                               if shutdown else 'unexpected reader bug')
        f.stopped.set()  # bound the old loop and the unrelated-error control
    f.tick = tick
    monkeypatch.setattr(api, '_event_driven', lambda f: None)
    monkeypatch.setattr(api, '_settle', lambda *args: None)
    monkeypatch.setattr(api, 'write_timing', lambda f: None)
    monkeypatch.setattr(api, 'save_snapshot', lambda f: True)
    monkeypatch.setattr(cf_thread, '_shutdown', shutdown)
    with caplog.at_level(logging.WARNING, logger='session-panel'):
        api._run(f)
    failures = [r for r in caplog.records if 'feed tick failed' in r.message]
    assert len(calls) == (1 if shutdown else 2)
    assert bool(failures) is not shutdown
    if failures:
        assert failures[0].exc_info is not None
    assert releases  # exiting must still release the producer's reader
