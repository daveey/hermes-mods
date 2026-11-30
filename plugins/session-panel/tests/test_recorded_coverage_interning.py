"""Recorded current_state carries each capture's Coverage in full once per window.

Measurement custody only (UNACTIVATED). The union receipt view repeats one
capture's Coverage (its full frozen demands) once per chat and source, which made
receipt volume quadratic in watched chats. The recorded view references it by
capture_id; every reference must still resolve, within the same window, to the
exact full Coverage the store holds. Nothing is summarized or dropped.
"""
import itertools
import threading

from test_source_coordinator_core import api, board, kanban_db, readers_for, strict_empty, compose, drain
from test_feed import feedmod

CHATS = ['S', 'T', 'U', 'V']
_windows = itertools.count()


class WindowLog:
    def __init__(self, lane):
        self.lane = lane
        self.window_id = f'window-{next(_windows)}'
        self.rows = []
        self.lock = threading.Lock()

    def record(self, event, **data):
        assert not self.lane.lock._is_owned()
        assert not self.lane.store._lock._is_owned()
        with self.lock:
            self.rows.append(dict(event=event, **data))
        return True

    def record_batch(self, event, records, *, shared):
        return [self.record(event, **shared, **data) for data in records]

    def states(self):
        return [r['current_state'] for r in self.rows if r.get('current_state') is not None]


def setup(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(r, 'external_capture', strict_empty)
    f = feedmod.Feed(r, emit=lambda _: None)
    f.watch(CHATS)
    lane = compose(f, r)
    holder = {'log': WindowLog(lane)}
    monkeypatch.setattr(lane, '_receipt_log', lambda: holder['log'], raising=False)
    return conn, r, f, lane, holder


def receipts_in(state):
    for by_scope in state['scope_receipts'].values():
        yield from by_scope.items()


def full_coverages(state, module):
    """Every full Coverage object carried anywhere in a recorded state."""
    found = [c for c in (state.get('coverages') or {}).values()]
    found += [r.coverage for _, r in receipts_in(state) if isinstance(r.coverage, module.Coverage)]
    return found


def resolve(log):
    """capture_id -> full Coverage, from this window's records only."""
    table = {}
    for state in log.states():
        for capture_id, coverage in (state.get('coverages') or {}).items():
            assert capture_id == coverage.capture_id
            assert table.get(capture_id, coverage) == coverage, 'conflicting full coverage'
            table[capture_id] = coverage
    return table


def test_union_state_records_each_coverage_in_full_once_per_window(api, board, monkeypatch):
    conn, r, f, lane, holder = setup(api, board, monkeypatch)
    try:
        for chat in CHATS:
            kanban_db.create_task(conn, title=f'Shared work {chat}', session_id=chat)
        drain(lane)
        log = holder['log']
        states = log.states()
        assert states and any(len(list(receipts_in(s))) > 1 for s in states)
        module = lane.module
        carried = [c for s in states for c in full_coverages(s, module)]
        distinct = {c.capture_id for c in carried}
        # RED before interning: every union/projection record repeated every
        # receipt's full Coverage (len(carried) >> len(distinct)).
        assert len(carried) == len(distinct), (len(carried), len(distinct))
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()


def test_every_recorded_reference_resolves_to_the_exact_store_coverage(api, board, monkeypatch):
    conn, r, f, lane, holder = setup(api, board, monkeypatch)
    try:
        for chat in CHATS:
            kanban_db.create_task(conn, title=f'Resolved {chat}', session_id=chat)
        drain(lane)
        log = holder['log']
        table = resolve(log)
        module = lane.module
        refs = 0
        for state in log.states():
            for _, receipt in receipts_in(state):
                coverage = receipt.coverage
                capture_id = getattr(coverage, 'capture_id', None)
                assert capture_id in table, 'reference without a full entry in this window'
                if not isinstance(coverage, module.Coverage):
                    refs += 1
        assert refs, 'no receipt was recorded by reference'
        # Lossless: the live store's receipts equal the recorded full entries.
        live = lane.store.receipt_state()
        live_receipts = list(receipts_in(live))
        assert live_receipts
        for _, receipt in live_receipts:
            assert table[receipt.coverage.capture_id] == receipt.coverage
        # The store and live receipts are never rewritten by the recorded view.
        assert all(isinstance(rc.coverage, module.Coverage) for _, rc in live_receipts)
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()


def test_a_new_window_records_coverage_in_full_again(api, board, monkeypatch):
    conn, r, f, lane, holder = setup(api, board, monkeypatch)
    try:
        kanban_db.create_task(conn, title='First window', session_id='S')
        drain(lane)
        assert resolve(holder['log'])
        holder['log'] = second = WindowLog(lane)
        # A projection-only event after the window change: same live receipts,
        # nothing new captured. Its references must resolve in the NEW window.
        lane._admit(['S'], 0)
        drain(lane)
        states = second.states()
        assert states
        table = resolve(second)
        for state in states:
            for _, receipt in receipts_in(state):
                assert receipt.coverage.capture_id in table
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()


def test_recorded_state_encodes_through_the_real_receipt_log(api, board, monkeypatch, tmp_path):
    from test_source_receipts import receipts, identity, read_log
    conn, r, f, lane, holder = setup(api, board, monkeypatch)
    log = receipts().ReceiptLog(tmp_path / 'coverage.jsonl', identity=identity())
    holder['log'] = log
    try:
        for chat in CHATS:
            kanban_db.create_task(conn, title=f'Encoded {chat}', session_id=chat)
        drain(lane)
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()
        assert log.close(), (log.dropped_records, log.write_errors, log.encoding_errors)
    rows = read_log(log.path)
    assert receipts().validate_records(rows, require_closed=True)['valid']
    table, refs = {}, []
    for row in rows:
        state = row.get('current_state')
        if not state:
            continue
        table.update(state['coverages'])
        for entry in state['scope_receipts']['entries']:
            for _, receipt in entry[1]['entries']:
                refs.append(receipt['coverage'])
    assert refs and all(ref == {'type': 'CoverageRef', 'capture_id': ref['capture_id']} for ref in refs)
    assert all(ref['capture_id'] in table and table[ref['capture_id']]['type'] == 'Coverage' for ref in refs)
