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


def test_worker_reduces_only_once_after_external_overlay(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    calls = []
    reducer = f.reducer
    def counted(bundle, **kwargs):
        calls.append(bundle)
        return reducer(bundle, **kwargs)
    monkeypatch.setattr(f, 'reducer', counted)
    # Force the real new-projection branch, rather than observation reuse.
    with f.lock:
        f.bundles['S0'].pop('board_projection', None)
    lane._project('S0')
    assert len(calls) == 1, 'worker discarded a full pre-observation reduction'


def test_pins_reuse_the_immutable_snapshot_without_revalidating_source_graph(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    first, _ = lane.store.pin(lane.chats['S0'])
    freeze = lane.module.freeze
    visits = []
    def counted(value, *args, **kwargs):
        if value is lane.store._parts:
            visits.append(1)
        return freeze(value, *args, **kwargs)
    monkeypatch.setattr(lane.module, 'freeze', counted)
    second, _ = lane.store.pin(lane.chats['S1'])
    assert second is first
    assert not visits, 'pin revalidated every chat and all shared source payloads'


def test_capture_chain_discovery_is_per_card_not_per_scope(graph, monkeypatch):
    from collections import Counter
    r, local, remote, ksa = graph
    cap = r.snapshot_modules()
    m = cap.snapshot
    store = m.SnapshotStore()
    path = r.boards()[0][1]
    source = m.SourceKey('local-test', 'default', 'default', 'local', str(path))
    store.add_source(source)
    store.register([m.Watch(m.ChatKey('local-test', 'default', f'S{i}'), '', (f'S{i}',), 0)
                    for i in range(23)])
    fm = r.snapshot_feed_helpers()
    original, calls = fm.chain_refs, Counter()
    def counted(row, detail):
        calls[detail['task']['id']] += 1
        return original(row, detail)
    monkeypatch.setattr(fm, 'chain_refs', counted)
    hints = cap.CaptureHints(store.version(source), store.owner_token(source), 1800000000.)
    part = r.capture_local(source, None, store.demands(source), hints)
    assert len(part.scope_keys) == 23
    assert calls[local] <= 3, 'shared detail thaw/chain discovery repeated for every scope'


def test_strict_external_partition_encodes_shared_row_once(graph, monkeypatch):
    r, _, _, _ = graph
    from hermes_cli import kanban_db_sync as sync
    monkeypatch.setattr(sync, 'sync_config', lambda: {})
    held = {str(i): {'lineage': ['S0'], 'refs': set(), 'bundle': {}}
            for i in range(78)}
    row = {'id': 'remote-shared', 'session': 'S0', 'gateway': 'gateway',
           'profile': 'default', 'title': 'exact', 'synced_at': 123.5}
    import json
    original = json.dumps
    calls = []
    def counted(value, *args, **kwargs):
        if value is row:
            calls.append(value)
        return original(value, *args, **kwargs)
    monkeypatch.setattr(r, '_links_inventory', lambda _: ([row], [row]))
    monkeypatch.setattr(json, 'dumps', counted)
    captured = r.external_capture(held)
    exact = original(row, sort_keys=True, separators=(',', ':'))
    assert all(value == (exact, exact) for value in captured.values())
    assert len(calls) == 2, 'strict raw row encoded separately per chat'


def test_external_graph_annotation_is_shared_acquisition_not_per_scope(graph, monkeypatch):
    from hermes_cli import kanban_session_activity_card_details as details
    r, _, _, _ = graph
    cap = r.snapshot_modules(); m = cap.snapshot
    source = m.SourceKey('local-test', 'default', '*', 'hub-links', '')
    store = m.SnapshotStore(); store.add_source(source)
    store.register([m.Watch(m.ChatKey('local-test', 'default', f'S{i}'), '', (f'S{i}',), 0)
                    for i in range(23)])
    original, calls = details.annotate_remote_upstream, []
    def counted(rows):
        calls.append(len(rows))
        return original(rows)
    monkeypatch.setattr(details, 'annotate_remote_upstream', counted)
    hint = cap.CaptureHints(store.version(source), store.owner_token(source), 1800000000.)
    parts = r.capture_external(store.demands(source), {}, {}, hints={source: hint})
    assert len(parts[0].scope_keys) == 23
    assert len(calls) == 1, 'canonical replica graph read repeated once per chat/status selector'


def test_external_annotation_deltas_preserve_owner_and_membership_rows(graph, monkeypatch):
    import copy
    import sys
    from hermes_cli import kanban_session_activity_card_details as details
    r = graph[0]
    _, inventory = r.external_capture({'S0': {'lineage': ['S0'], 'refs': set(),
        'bundle': {'tasks': []}}}, include_inventory=True)
    seed = copy.deepcopy(inventory['replica'][0])
    other = {**copy.deepcopy(seed), 'gateway': 'other-owner', 'key': 'other/key', 'session': 'S1'}
    def canonical(rows):
        assert len({(row.get('board'), row['id']) for row in rows}) == len(rows)
        for row in rows:
            row['annotation_probe'] = {'owner': row['gateway']}
    monkeypatch.setattr(details, 'annotate_remote_upstream', canonical)
    raw = {'origin': [], 'history': [], 'replica': [seed, other]}
    original = copy.deepcopy(raw)
    annotations = r.snapshot_external_annotations(raw)
    assert raw == original, 'source inventory was mutated by annotation acquisition'
    select = sys.modules[type(r).__module__]._project_remote_listed
    for session in ('S0', 'S1'):
        expected = select(raw['replica'], [session], {seed['status']})
        actual = select(raw['replica'], [session], {seed['status']}, annotations=annotations)
        assert actual == expected
        actual[0]['annotation_probe']['owner'] = 'mutated-consumer'
        assert select(raw['replica'], [session], {seed['status']}, annotations=annotations) == expected


def test_external_selection_uses_acquired_owner_without_identity_io(graph, monkeypatch):
    r = graph[0]
    from hermes_cli import kanban_execution_observations as observations
    calls = []
    original = observations.add_cards
    def counted(rows, **kwargs):
        calls.append(kwargs)
        return original(rows, **kwargs)
    monkeypatch.setattr(observations, 'add_cards', counted)
    captured, inventory = r.external_capture({'S0': {'lineage': ['S0'], 'refs': set(),
        'bundle': {'tasks': []}}}, include_inventory=True)
    result = r.snapshot_select_external(inventory, ['S0'], observed_at=1800000000.)
    assert result['linked']
    assert len(calls) == 2
    assert all(c.get('gateway') == inventory['gateway']
               and c.get('profile') == inventory['profile'] for c in calls), 'selection rediscovered acquired owner per chat'


def test_scalar_snapshot_paths_do_not_probe_mapping_abc(observed, monkeypatch):
    m = observed[2].module
    class NoScalarABC(type):
        def __instancecheck__(cls, value):
            raise AssertionError('scalar took generic mapping dispatch')
    class MappingTrap(metaclass=NoScalarABC):
        pass
    monkeypatch.setattr(m, 'Mapping', MappingTrap)
    for value in ('text', b'bytes', 12, 0.5, True, None):
        assert m.freeze(value) is value
        assert m.thaw(value) is value


def test_frozen_mapping_owns_scalar_leaves_without_recursive_dispatch(observed, monkeypatch):
    m = observed[2].module
    original, calls = m.freeze, []
    def counted(value, **kwargs):
        if value is None or type(value) in (str, bytes, int, float, bool):
            calls.append(value)
        return original(value, **kwargs)
    monkeypatch.setattr(m, 'freeze', counted)
    raw = {str(i): i for i in range(78)}
    frozen = m.FrozenMap(raw)
    raw['0'] = -1
    assert frozen['0'] == 0 and dict(frozen) == {str(i): i for i in range(78)}
    assert not calls, 'scalar mapping leaves each re-enter general recursive freezing'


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


def test_admission_batch_encodes_large_common_values_only_once(observed, monkeypatch, tmp_path):
    from test_source_receipts import receipts, identity, read_log
    m = receipts()
    original = m.encode
    visits = []
    def counted(value):
        if isinstance(value, dict) and ('large_certificate' in value
                or 'proof' in value and 'large_certificate' in value['proof']):
            visits.append(1)
        return original(value)
    monkeypatch.setattr(m, 'encode', counted)
    log = m.ReceiptLog(tmp_path / 'encoded-batch.jsonl', identity=identity())
    try:
        assert all(log.record_batch('admitted', [{'index': i} for i in range(78)],
            shared={'proof': {'large_certificate': ['exact'] * 100}}))
    finally:
        assert log.close()
    rows = [r for r in read_log(log.path) if r['event'] == 'admitted']
    assert len(rows) == 78
    assert len(visits) == 1, 'shared custody was serialized once per chat'
    for row in rows:
        assert row['proof'] == {'large_certificate': ['exact'] * 100}
    # Fast construction must preserve the exact canonical JSON wire bytes.
    for line in log.path.read_bytes().splitlines():
        import json
        assert line == original(json.loads(line))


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
    detached = m.detached
    def counted(obj, **kw):
        # Reached only when the certificate itself is walked, not a memo hit.
        if obj is shared.value:
            visits.append(obj)
        return detached(obj, **kw)
    monkeypatch.setattr(m, 'detached', counted)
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
