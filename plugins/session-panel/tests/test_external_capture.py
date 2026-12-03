"""Canonical external capture is shared, strict and scoped before reduction."""
import sys
from types import ModuleType, SimpleNamespace

import pytest
from test_source_coverage import api_module


def test_feed_passes_hydrated_scope_to_external_capture():
    from test_feed import make
    f, r, _, _ = make()
    r.cards['t_bbbbbb2'].update(gateway='owner-a', profile='default')
    f.watch(['S1'])
    f.tick()
    captures = []
    def capture(held):
        captures.append(held)
        return {s: () for s in held}
    r.external_capture = capture
    r.external_stamps = lambda: r.stamp
    r.stamp += 1
    f.tick()
    refs = api_module().CoreReaders._external_refs(captures[0]['S1'])
    assert refs['t_bbbbbb2'] == [dict(gateway='owner-a', profile='default', board='default')]


def test_failed_external_capture_does_not_consume_any_cursor():
    from test_feed import make
    f, r, _, t = make()
    r.external_stamps = lambda: r.stamp
    r.external_capture = lambda held: {s: () for s in held}
    f.watch(['S1'])
    f.tick()
    old = (f._external_stamps, f._external_captures, f._stamps, f._cursor)
    r.stamp += 1
    def fail(held):
        raise RuntimeError('capture unavailable')
    r.external_capture = fail
    with pytest.raises(RuntimeError):
        f.tick()
    assert (f._external_stamps, f._external_captures, f._stamps, f._cursor) == old
    assert 'S1' in f._retry
    assert f._admission_retry_at > t['now']
