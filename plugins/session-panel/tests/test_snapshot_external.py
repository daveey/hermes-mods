"""Canonical remote union acquisition differential over real replica SQL."""
import pytest
from test_reader_batch import api, board, graph


def test_external_local_ref_remains_with_local_source(graph):
    r, local, remote, ksa = graph
    cap = r.snapshot_modules()
    m, store = cap.snapshot, cap.snapshot.SnapshotStore()
    source = m.SourceKey('local-test', 'default', 'default', 'hub-links', '/example/external')
    chat = m.ChatKey('local-test', 'default', 'S0')
    store.add_source(source)
    store.register([m.Watch(chat, '', ('S0',), 0)])
    store.require(chat, [m.CardKey('local-test', 'default', 'default', local)])
    hint = cap.CaptureHints(store.version(source), store.owner_token(source), 1800000000.0)
    part = r.capture_external(store.demands(source), {}, {}, hints={source: hint})[0]
    assert not part.receipt.coverage.unknown_scopes
    assert all(key.gateway != 'local-test' for key in part.details)


def test_external_capture_cannot_certify_an_overbudget_empty_success(graph, monkeypatch):
    r, _, _, _ = graph
    cap = r.snapshot_modules()
    m, store = cap.snapshot, cap.snapshot.SnapshotStore()
    source = m.SourceKey('local-test', 'default', 'default', 'hub-links', '/example/external')
    chat = m.ChatKey('local-test', 'default', 'absent')
    store.add_source(source)
    store.register([m.Watch(chat, '', ('absent',), 0)])
    original = r.external_capture
    real_clock = cap.time.monotonic
    elapsed = [0.0]
    def held(*args, **kwargs):
        result = original(*args, **kwargs)
        elapsed[0] = 3.0
        return result
    monkeypatch.setattr(r, 'external_capture', held)
    monkeypatch.setattr(cap.time, 'monotonic', lambda: real_clock() + elapsed[0])
    hint = cap.CaptureHints(store.version(source), store.owner_token(source), 1800000000.0)
    with pytest.raises(TimeoutError):
        r.capture_external(store.demands(source), {}, {}, hints={source: hint})
    assert store.pin(chat)[1].missing_scopes
