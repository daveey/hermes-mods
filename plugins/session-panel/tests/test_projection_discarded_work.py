"""Deterministic guards against discarded projection copies and reductions."""
import sys
from types import SimpleNamespace

import pytest

from test_partial_projection import setup, capture, base, project
from test_source_coordinator_core import api, board, kanban_db, readers_for, strict_empty, compose, drain
from test_feed import feedmod


@pytest.mark.parametrize('external', [False, True])
def test_snapshot_reduces_once_after_final_overlay(monkeypatch, external):
    m, store, local, _, (chat,), f = setup(external=external)
    capture(m, store, local, {'S1': 'scheduled'})
    original = feedmod._model().reduce_panel
    calls = []
    def reduce(bundle, **kwargs):
        calls.append((m.thaw(m.freeze(bundle)), kwargs))
        return original(bundle, **kwargs)
    monkeypatch.setattr(feedmod, '_model', lambda: SimpleNamespace(reduce_panel=reduce))
    canonical = {**base(chat), 'model': {'obsolete': True}, 'input_errors': ['canonical unavailable']}
    p = project(f, store, chat, canonical=canonical)
    assert len(calls) == 1, 'projection discarded an earlier full model reduction'
    observed, kwargs = calls[0]
    assert 'model' not in observed, 'raw assembly retained a stale base model'
    assert observed['computed_at'] == 990.
    assert 'canonical unavailable' in observed['input_errors']
    assert bool(p.missing_scopes) == external
    assert m.thaw(p.bundle)['model'] == original(observed, **kwargs)
    # Ordinary callers still receive a complete model, without opting into raw assembly.
    calls.clear()
    b = f.compute('S1')
    assert len(calls) == 1 and 'model' in b


def test_predecessor_compute_signature_still_projects():
    m, store, local, _, (chat,), f = setup(external=False)
    capture(m, store, local, {'S1': 'scheduled'})
    class Predecessor:
        def __getattr__(self, name):
            if name == '_compute_board_inputs':
                raise AttributeError(name)
            return getattr(f, name)
        def compute(self, session, *, seq=None, readers=None, base=None):
            return f.compute(session, seq=seq, readers=readers, base=base)
    module = feedmod._projection()
    old = module.project(Predecessor(), store, chat, canonical_base=base(chat), seq=17)
    new = module.project(f, store, chat, canonical_base=base(chat), seq=17)
    assert m.thaw(old.bundle) == m.thaw(new.bundle)
    assert old.admission == new.admission


def test_no_ticket_projection_does_not_build_discarded_response(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(r, 'external_capture', strict_empty)
    kanban_db.create_task(conn, title='Stable work', session_id='S')
    f = feedmod.Feed(r, emit=lambda _: None)
    f.watch(['S'])
    lane = compose(f, r)
    module = sys.modules[type(lane).__module__]
    constructed = []
    original = module.BoardBundle
    def counted(*args, **kwargs):
        constructed.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, 'BoardBundle', counted)
    try:
        drain(lane)
        assert 'S' in f.bundles and f.bundles['S']['bundle']['tasks']
        assert not constructed, 'no ticket needed a mutable response copy'
        assert not f._board_failures
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()
