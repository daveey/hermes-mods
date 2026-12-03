"""Real replica capture cannot certify a rewatch after disk/owner recovery."""
import threading
import sqlite3
from contextlib import closing

import pytest
from test_core_readers import api, board
from test_reader_batch import graph
from test_source_coordinator_core import compose, drain, feedmod
from test_coordinator_scope_lifetime import _freeze_capture_clock


def test_stopped_drained_owner_rolls_back_only_to_clean_uncomposed_feed(graph):
    r, local, remote, _ = graph
    old = feedmod.Feed(r, emit=lambda _: None)
    old.watch(['S0'])
    baseline = old.compute('S0')
    lane = compose(old, r)
    legacy = None
    try:
        old.changes(['S0']); drain(lane)
        chat = lane.chats['S0']
        pin = lane.store.pin(chat)
        old.stopped.set(); lane.close()
        assert lane.closed and lane.drained.is_set()
        assert not any(w.is_alive() for w in (*lane.acquiring.values(), *lane.active.values()))
        assert lane.service_worker is None or not lane.service_worker.is_alive()
        assert not lane.store.current(pin[1]), 'retired source authority survived drain'
        legacy = feedmod.Feed(r, emit=lambda _: None)  # deliberately NOT resume(old)
        assert getattr(legacy, '_source_coordinator', None) is None
        assert legacy.epoch != old.epoch
        bundle = legacy.compute('S0')
        assert {local, remote} <= {t['id'] for t in bundle['tasks']}
        assert set(bundle.get('input_errors', ())) == set(baseline.get('input_errors', ()))
        assert bundle['model']['header']['source'] == baseline['model']['header']['source']
        assert bundle['model']['header']['status'] == baseline['model']['header']['status']
        assert getattr(legacy, '_source_coordinator', None) is None
        assert not lane.store.current(pin[1])
    finally:
        if legacy is not None:
            legacy.stopped.set()
        old.stopped.set(); lane.close()
