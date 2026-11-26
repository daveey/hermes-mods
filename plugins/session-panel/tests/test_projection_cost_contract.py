"""Cost invariants for the composed pure path, not wall-clock pass thresholds."""
import importlib.machinery
import sqlite3
import socket
from pathlib import Path

from test_coordinator_observation import observed
from test_core_readers import api, board
from test_reader_batch import graph


def test_composed_projection_does_not_discover_modules_or_perform_io(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    chat = lane.chats['S0']
    pin = lane.store.pin(chat)
    base = f.bundles['S0']['bundle']
    def forbidden(*a, **kw):
        raise AssertionError('pure projection attempted file/SQL/network I/O')
    monkeypatch.setattr(Path, 'read_bytes', forbidden)
    monkeypatch.setattr(Path, 'read_text', forbidden)
    monkeypatch.setattr(importlib.machinery.SourceFileLoader, 'get_data', forbidden)
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    projection = f.project_board(lane.store, chat, canonical_base=base, pin=pin)
    assert projection.bundle['model']['version'] == 1
    assert projection.admission == pin[1]


def test_composed_projection_reduces_only_the_final_overlaid_inputs(observed, monkeypatch):
    import sys
    r, f, lane, conn, remote, now = observed
    fm = sys.modules[type(f).__module__]
    original = fm._model
    calls = []
    class Counted:
        def reduce_panel(self, bundle, **kwargs):
            calls.append((bundle.get('computed_at'), tuple(bundle.get('board_errors', ()))))
            return original().reduce_panel(bundle, **kwargs)
    # Bind this reducer when registering a new composed owner. The legacy path
    # also goes through this loader, so RED measures discarded work, not setup.
    monkeypatch.setattr(fm, '_model', Counted)
    other = fm.Feed(r, emit=lambda _: None, clock=lambda: now[0])
    other.watch(['S0'])
    owner = other.compose_board_sources(lambda: r, gateway='local-test', profile='default')
    try:
        # Reuse the existing immutable capture for a pure call only; this is not
        # a publication and cannot grant the new owner's coverage or authority.
        chat = lane.chats['S0']
        calls.clear()
        projection = other.project_board(lane.store, chat,
            canonical_base=f.bundles['S0']['bundle'], pin=lane.store.pin(chat))
        assert len(calls) == 1, 'a discarded pre-overlay reduction doubles per-chat work'
        assert calls[0][0] == projection.bundle['computed_at']
        assert calls[0][1] == tuple(projection.bundle['board_errors'])
    finally:
        other.stopped.set(); owner.close()


def test_owner_resolution_indexes_only_pinned_scope_once(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    chat = lane.chats['S0']
    snapshot, admission = lane.store.pin(chat)
    projection = f._snapshot_projector
    rd = projection.partial_readers(lane.module, snapshot, admission, f.bundles['S0']['bundle'])
    scopes = rd._scopes
    traversals = []
    def counted():
        traversals.append(1)
        yield from scopes()
    monkeypatch.setattr(rd, '_scopes', counted)
    rows = f.bundles['S0']['bundle']['tasks']
    for row in rows:
        assert rd.card_ref(row['id'], row['board'], row) is not None
    assert len(traversals) <= 1, 'each card rescanned the entire scoped union'


def test_freeze_validates_shared_immutable_receipts_once_per_capture(observed, monkeypatch):
    from dataclasses import dataclass
    import pytest
    m = observed[2].module
    @dataclass(frozen=True)
    class Receipt:
        scopes: tuple
    value = Receipt(('owned-scope',))
    fields = m.fields
    visited = []
    def counted(obj):
        visited.append(obj)
        return fields(obj)
    monkeypatch.setattr(m, 'fields', counted)
    frozen = m.freeze({str(i): value for i in range(78)})
    assert all(x is value for x in frozen.values())
    assert len(visited) == 1, 'shared scope receipt recursively validated per chat'
    # The memo belongs to one traversal, not future mutable object lifetimes.
    invalid = Receipt(([],))
    for _ in range(2):
        with pytest.raises(TypeError):
            m.freeze({'unsafe': invalid})


def test_queue_reads_admissions_without_discarding_whole_store_snapshots(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    before = lane.store.receipt_state()['admissions']
    lane.pending['S0'] = 123
    def forbidden():
        raise AssertionError('queue rebuilt a discarded whole-store snapshot per chat')
    monkeypatch.setattr(lane.store, '_snapshot', forbidden)
    lane._queue(['S0', 'S1'])
    assert lane.store.receipt_state()['admissions'] == before
    assert lane.pending['S0'] == 123
    assert set(lane.pending) == {'S0', 'S1'}


def test_stage_counter_ignores_non_io_c_names_before_owner_introspection(observed):
    import sys
    stage = sys.modules[type(observed[2]).__module__].StageCost()
    class OrdinaryBuiltin:
        __name__ = 'get'
        @property
        def __self__(self):
            raise AssertionError('non-I/O C call incurred owner introspection')
    stage._profile(None, 'c_call', OrdinaryBuiltin())
    assert stage.counters == dict(db_opens=0, sql_calls=0, network_calls=0)


def test_admission_receipts_detach_shared_fields_once_per_owned_batch(observed, monkeypatch, tmp_path):
    from dataclasses import dataclass
    from test_source_receipts import receipts, identity, read_log
    r, f, lane, conn, remote, now = observed
    m = receipts()
    @dataclass(frozen=True)
    class Certificate:
        value: tuple
    shared = Certificate(('exact shared custody',))
    visits = []
    fields = m.fields
    def counted(obj):
        if isinstance(obj, Certificate):
            visits.append(obj)
        return fields(obj)
    monkeypatch.setattr(m, 'fields', counted)
    log = m.ReceiptLog(tmp_path / 'batch.jsonl', identity=identity())
    f.install_receipts(log)
    admissions = list(lane.store.receipt_state()['admissions'].values())
    try:
        lane._admission_receipts(admissions, current_state={}, certificate=shared)
    finally:
        assert log.close()
    rows = [row for row in read_log(log.path) if row['event'] == 'admitted']
    assert len(rows) == len(admissions) == 2
    assert len(visits) == 1, 'constant capture fields were detached once per admission'
    assert all(row['certificate'] == {'type': 'Certificate', 'value': ['exact shared custody']} for row in rows)
    assert [row['admission']['id'] for row in rows] == [ad.id for ad in admissions]
