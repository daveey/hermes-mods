"""Unactivated acquisition adapters: owned transactions, detached source parts.

Only explicit capture callers enter here. No scheduler, feed consumer, thread or
persistent SQL reader is installed by importing this module.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from . import board_snapshot as snapshot
from .board_snapshot import (
    CardKey, Coverage, Membership, Receipt, SourcePart, SourceVersion, freeze, thaw,
)


@dataclass(frozen=True)
class CaptureHints:
    prior_version: SourceVersion
    owner_token: str
    observed_at: float
    deadline_s: float = 2.0
    variable_limit: int = 999

    def __post_init__(self):
        if not 0 < self.deadline_s <= 2.0 or not 32 <= self.variable_limit <= 999:
            raise ValueError('capture limits exceed the bounded acquisition contract')


def _key(source, card_id):
    return CardKey(source.gateway, source.profile, source.board, card_id)


def _reuse(previous, values):
    return {key: previous[key] if key in previous and previous[key] == value else freeze(value)
            for key, value in values.items()}


def _require_adapter(readers):
    """Legacy omitted-context still gates; explicit-home readers capture via home-local scope."""
    if getattr(readers, 'home_context', None) is not None:
        return
    require = getattr(readers, 'require_scope', None)
    if callable(require):
        require('snapshot_capture')


def capture_local(readers, source, prior_part, demands, hints):
    """Capture exact frozen ScopeDemands on one caller-owned query-only snapshot.

    Source identity and BEFORE stamp are not execution truth. A failed/over-budget
    transaction raises; its caller retains cursor/failure custody in SnapshotStore.
    Membership is selected in a JSON-bound union even on unchanged cursor stamps.
    """
    _require_adapter(readers)
    if source.producer != 'local':
        raise ValueError('canonical local capture requires a local source')
    demands = freeze(demands)
    path = Path(source.canonical_path)
    context = getattr(readers, 'home_context', None)
    if context is not None and not path.resolve().is_relative_to(context.home.resolve()):
        readers._refuse('outside_home_store')
    before = readers._board_stamp(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    start = time.monotonic_ns()
    deadline = time.monotonic() + hints.deadline_s
    metrics = {'opens': 1, 'sql_calls': 0, 'vm_steps': 0, 'vm_step_quantum': 100,
               'details_materialized': 0, 'membership_pairs': 0,
               'selected_logical_rows': 0, 'rows_returned': 0}
    def counted_row(cursor, values):
        # Count every row fetched from this owned connection, including core
        # enrichment/detail/event/run queries and metadata. Selected logical
        # objects below are a separate quantity, not physical SQL return cost.
        metrics['rows_returned'] += 1
        return sqlite3.Row(cursor, values)
    def trace(_statement):
        metrics['sql_calls'] += 1
    def progress():
        metrics['vm_steps'] += 100
        return int(time.monotonic() >= deadline)
    lineage = tuple(dict.fromkeys(s for d in demands.values() for s in d.lineage))
    listed_statuses = readers._DEFAULT_LISTED_STATUSES
    statuses = (*listed_statuses, 'done', 'archived')
    previous = prior_part
    if previous and (previous.receipt.source != source
            or previous.receipt.version.store_epoch_uuid != hints.prior_version.store_epoch_uuid
            or previous.receipt.version.source_generation != hints.prior_version.source_generation):
        previous = None  # a new source generation cannot inherit old acquisition trust
    reusable = set()
    if previous:
        for sid in previous.receipt.coverage.completed_scopes:
            reusable.update(previous.scope_keys.get(sid, ()))
    with closing(sqlite3.connect(f'file:{path}?mode=rw', uri=True, timeout=0.5)) as conn:
        conn.row_factory = counted_row
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, hints.variable_limit)
        conn.set_trace_callback(trace)
        conn.set_progress_handler(progress, 100)
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        full = previous is None or previous.receipt.before_stamp != before
        values = readers.local_task_rows(conn, source.board, lineage, statuses)
        selected = {}
        for row in values:
            selected.setdefault(row['id'], row)
        pairs = {(row['session'], row['id']): row['via'] for row in values}
        metrics['membership_pairs'] = len(pairs)
        metrics['selected_logical_rows'] = len(selected) + len(pairs)
        raw = {_key(source, tid): row for tid, row in selected.items()}
        readers.snapshot_feed_helpers().with_done_run_stats(list(raw.values()), conn)
        memberships = tuple(Membership(_key(source, tid), sid, role) for (sid, tid), role in pairs.items())
        details, edges, per_scope = {}, {}, {}
        feed = readers.snapshot_feed_helpers()
        # Walk exactly the existing breadth-first depth/card-bound chain. Work is
        # shared by CardKey across all scopes, never hydrated once per chat.
        for sid, demand in demands.items():
            seeds = [tid for tid in selected if any((s, tid) in pairs for s in demand.lineage)
                     and selected[tid].get('status') in listed_statuses]
            seeds.extend(k.card_id for k in sorted(demand.refs)
                         if (k.gateway, k.profile, k.board) == (source.gateway, source.profile, source.board))
            queue = [(tid, selected.get(tid), 0) for tid in dict.fromkeys(seeds)]
            seen, reachable = set(), set()
            while queue and len(reachable) < feed.CHAIN_CARDS:
                tid, listed, depth = queue.pop(0)
                if tid in seen:
                    continue
                seen.add(tid)
                key = _key(source, tid)
                if key not in details:
                    if previous and not full and key in reusable and key in previous.details:
                        detail = previous.details[key]
                        if 'actionability' in detail or 'actionability_inputs' in detail:
                            # This unactivated acquisition capability cannot attest
                            # dirty coverage for every optional diagnostic input.
                            detail = {k: v for k, v in detail.items() if k not in ('actionability', 'actionability_inputs')}
                    else:
                        detail = readers._detail(conn, tid, source.board, False,
                                                 snapshot_at=hints.observed_at, parent_connection=None)
                        metrics['details_materialized'] += 1
                    if detail is None:
                        continue
                    # Enrichment is unsupported throughout this unactivated
                    # capability, including fresh captures; dropping it only on
                    # reuse would create a spurious revision on the next pass.
                    if 'actionability' in detail or 'actionability_inputs' in detail:
                        detail = {k: v for k, v in detail.items() if k not in ('actionability', 'actionability_inputs')}
                    details[key] = freeze(detail)
                    edges[key] = tuple(_key(source, p) for p in dict.fromkeys(
                        list(detail['links']['parents']) + feed.chain_refs(raw.get(key), thaw(detail))))
                detail = details[key]
                reachable.add(key)
                status = detail['task'].get('status')
                if depth >= feed.CHAIN_DEPTH or status in feed.TERMINAL or status == 'running':
                    continue
                for ref in feed.chain_refs(listed, thaw(detail)):
                    if ref not in seen:
                        queue.append((ref, None, depth + 1))
            # Membership includes done rows even though Feed only walks live rows.
            reachable.update(_key(source, tid) for tid in selected
                             if any((s, tid) in pairs for s in demand.lineage))
            per_scope[sid] = frozenset(reachable)
        conn.rollback()
    rows = _reuse(previous.rows if previous else {}, raw)
    details = _reuse(previous.details if previous else {}, details)
    metrics['full'] = full
    finish = time.monotonic_ns()
    if time.monotonic() > deadline:
        raise TimeoutError('local snapshot acquisition exceeded its budget')
    metrics['elapsed_ns'] = finish - start
    version = replace(hints.prior_version, source_revision=hints.prior_version.source_revision + 1)
    receipt = Receipt(source, version, before, None, None,
                      Coverage(uuid4().hex, demands, frozenset(demands), frozenset()),
                      time.time_ns(), finish, start, finish, hints.owner_token)
    present = set().union(*per_scope.values())
    tombstones = frozenset(k for k in (previous.rows if previous else ()) if k not in present)
    invalidated = frozenset(key for key in previous.details if previous.details[key] != details.get(key)) if previous else frozenset()
    return SourcePart(receipt, rows, memberships, edges, {}, details, tombstones,
                      scope_keys=per_scope, metrics=metrics, invalidated_keys=invalidated)


@dataclass(frozen=True)
class ExternalCapture:
    """One strict union read, bound to exact demands/owner/version before hydration.

    Private in-process acquisition input, not a source certificate or wire schema.
    Inventory and raw rows are detached and frozen together; neither may be read
    again during materialization or observation-only carriage.
    """
    source: object
    demands: object
    external_demands: object
    hints: CaptureHints
    before_stamp: object
    read_started_ns: int
    captured: object
    inventory: object

    def __post_init__(self):
        for name in ('demands', 'external_demands', 'before_stamp', 'captured', 'inventory'):
            object.__setattr__(self, name, freeze(getattr(self, name)))


def capture_external(readers, demands, refs, prior_parts, hints, *, raw=None):
    raw = capture_external_raw(readers, demands, refs, hints) if raw is None else raw
    source, hint = next(iter(hints.items()))
    if (raw.source != source or raw.demands != demands or raw.hints != hint):
        raise ValueError('strict external capture provenance does not match materialization')
    return materialize_external(readers, raw, prior_parts)


def capture_external_raw(readers, demands, refs, hints, *, previous_keys=None):
    """Strict canonical union input, certified only for its frozen demands.

    All strict adapters remain one external failure domain. This adapter never
    calls capture_local and never touches a Feed or SnapshotStore lock. ``hints``
    is a SourceKey -> CaptureHints map (one aggregate external source).
    """
    _require_adapter(readers)
    if len(hints) != 1:
        raise ValueError('canonical external adapters have one atomic failure domain')
    source, hint = next(iter(hints.items()))
    if source.producer == 'local':
        raise ValueError('external capture cannot own a local source')
    demands = freeze(demands)
    start = time.monotonic_ns()
    before = readers.external_stamps()
    held = {}
    local_boards = {board for board, _ in readers.boards()}
    external_demands = {}
    for sid, demand in demands.items():
        owned_refs = frozenset(demand.refs) | frozenset(refs.get(sid, ()))
        if owned_refs != demand.refs:
            raise ValueError('external refs must be frozen in the ScopeDemand')
        owned_refs = frozenset(key for key in owned_refs if not (
            key.gateway == source.gateway and key.profile == source.profile and key.board in local_boards))
        external_demands[sid] = replace(demand, refs=owned_refs)
        held[sid] = {'lineage': demand.lineage, 'refs': {key.card_id for key in owned_refs},
                     'bundle': {'tasks': [{'id': key.card_id, 'gateway': key.gateway,
                                          'profile': key.profile, 'board': key.board}
                                         for key in owned_refs]}}
    captured, inventory = readers.external_capture(held, include_inventory=True)
    if not isinstance(captured, dict) or set(captured) != set(demands):
        raise ValueError('incomplete canonical external acquisition')
    if any(not isinstance(encoded, (tuple, list)) for encoded in captured.values()):
        raise ValueError('invalid canonical external collection')
    if time.monotonic() > start / 1e9 + hint.deadline_s:
        raise TimeoutError('external source capture exceeded its budget')
    inventory = dict(inventory)
    inventory['dependency_inputs'] = {session: {} for session in demands}
    return ExternalCapture(source, demands, external_demands, hint, before, start, captured, inventory)


def materialize_external(readers, raw, prior_parts):
    _require_adapter(readers)
    source, hint, demands = raw.source, raw.hints, raw.demands
    if set(raw.captured) != set(demands) or any(raw.captured.values()):
        raise ValueError('retired external inventory cannot supply board rows')
    unknown = frozenset(sid for sid, demand in raw.external_demands.items() if demand.refs)
    receipt = Receipt(source, replace(hint.prior_version, source_revision=hint.prior_version.source_revision + 1),
                      raw.before_stamp, None, None,
                      Coverage(uuid4().hex, demands, frozenset(demands) - unknown, unknown),
                      time.time_ns(), time.monotonic_ns(), raw.read_started_ns, time.monotonic_ns(), hint.owner_token)
    return (SourcePart(receipt, scope_rows={sid: {'linked': (), 'done': ()} for sid in demands},
                       metrics={'union_captures': 1}),)
