"""Finite manual diagnoses over qualified canonical GET evidence.

No worker-list authority, raw CP forwarding, SQLite, or scan wiring. The pending
claim diagnostic is a producer observation, never an eligibility certificate.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import importlib.util
import math
from pathlib import Path
import sys
from types import MappingProxyType

CAPABILITIES = MappingProxyType({
    'BS-ready-worker-free': MappingProxyType({'coverage': 'partial', 'reason':
        'aged pending_worker_claim diagnostic only; actual eligibility, queue order, next poll and spare-slot allocation unknown'}),
    'BS-broken-chain': MappingProxyType({'coverage': 'partial', 'reason':
        'bounded qualified dependency cycles only; missing/foreign/unqualified targets are unknown, not absent'}),
})
MAX_NODES = 32
MAX_EDGES = 128
READY_GRACE_S = 600


def _helpers():
    # Match scan.current_scan's module identity, but load only on invocation.
    name = '_session_repair_current_scan'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('current_scan.py'))
        if spec is None or spec.loader is None:
            raise RuntimeError('current rule helpers unavailable')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def _pending(e, now):
    """Recognize exactly CP admission_holds._make_hold's diagnostic envelope.

    This special-case permits REPORTING this specific diagnostic, not bypassing
    it for execution. No other admission code or unknown field is ignored.
    """
    h = e.card.get('admission_hold')
    if not isinstance(h, Mapping):
        return False
    keys = {'code', 'family', 'disposition', 'actor', 'summary', 'next_action',
            'freshness', 'observed_at', 'valid_until', 'source_revision', 'evidence_ref', 'scope'}
    if set(h) != keys:
        return False
    if any(h[k] != v for k, v in {'code': 'pending_worker_claim', 'family': 'capacity',
            'disposition': 'waiting', 'actor': 'dispatcher', 'freshness': 'current', 'scope': 'task'}.items()):
        return False
    if any(not isinstance(h[k], str) or not h[k] for k in ('summary', 'next_action')):
        return False
    seen, until = h['observed_at'], h['valid_until']
    if any(type(t) not in (int, float) or not math.isfinite(t) for t in (seen, until)):
        return False
    cid = e.card['id']
    return (seen <= e.observed_at <= now < until and until == seen + 180
            and now - seen <= 30
            and h['source_revision'] == f'aurora/cp/admission/{cid}/{int(seen)}'
            and h['evidence_ref'] == f'aurora/cp/admission/{cid}/pending_worker_claim')


def _guard(e, now, helpers, *, pending=False, dependency=False):
    # Mask only the interpreted diagnostic for read-side classification; retain
    # original evidence in findings. Re-run ALL later guards, not just the first
    # refusal (dependency precedes admission/decision/execution in the source).
    card = e.card
    if pending:
        if not _pending(e, now):
            return 'pending_claim_diagnostic_unavailable'
        card = MappingProxyType({**card, 'admission_hold': None})
    view = replace(e, card=card, unmet_dependencies=0 if dependency else e.unmet_dependencies)
    why = helpers.refusal(view, now)
    if why:
        return why
    helpers.chronology(e, now)
    if e.waits:
        return 'wait_owned'
    if e.card.get('lease_expires_at') is not None:
        return 'lease_snapshot_unowned'
    if any(r.get('status') == 'running' for r in e.runs):
        return 'history_execution_owned'
    return None


def _qualified(source):
    return source.complete is True and not source.errors


def _cycle(e, source, now, clock, helpers):
    root = e.card['id']
    cache = {root: e}
    graph = {}
    todo = [root]
    edges = 0
    while todo:
        cid = todo.pop()
        item = cache[cid]
        now = clock() if clock is not None else now
        if not _qualified(source):
            return [], 'source_unavailable'
        # Only the dependency condition itself can be interpreted here. Human,
        # admission, spend, freshness and ownership constraints remain intact.
        dep = item.unmet_dependencies > 0
        if ((item.card['status'] == 'blocked' and item.card['block_kind'] != 'dependency')
                or (dep and item.card['status'] not in ('todo', 'blocked'))):
            return [], 'dependency_custody_uninterpreted'
        why = _guard(item, now, helpers, dependency=dep)
        if why:
            return [], why
        if item.card['status'] in helpers.TERMINAL:
            graph[cid] = ()
            continue
        targets = item.dependencies
        if cid in targets:
            return [], 'dependency_self_edge_unqualified'
        edges += len(targets)
        if edges > MAX_EDGES:
            return [], 'dependency_edge_bound'
        graph[cid] = targets
        for target in sorted(targets, reverse=True):
            if target in cache:
                continue
            if len(cache) >= MAX_NODES:
                return [], 'dependency_node_bound'
            observed = source.detail(target)
            if observed is None:
                return [], 'dependency_target_unknown'
            if observed.card['id'] != target:
                return [], 'dependency_target_unknown'
            cache[target] = observed
            todo.append(target)
    # Validate every observation again after all sequential reads. Findings are
    # provisional until the integration caller qualifies its ENTIRE acquisition.
    now = clock() if clock is not None else now
    if not _qualified(source):
        return [], 'source_unavailable'
    for item in cache.values():
        why = _guard(item, now, helpers, dependency=item.unmet_dependencies > 0)
        if why:
            return [], why
    # Only report a cycle involving this card, not one further down the graph.
    # Reachability to root can be found linearly using reverse edges instead of
    # enumerating exponentially many simple paths through a dense graph.
    reverse = {cid: [] for cid in graph}
    for cid, targets in graph.items():
        for target in targets:
            reverse[target].append(cid)
    toward_root = {root: None}
    queue = [root]
    for cid in queue:
        for parent in sorted(reverse[cid]):
            if parent not in toward_root:
                toward_root[parent] = cid
                queue.append(parent)
    start = next((x for x in sorted(graph[root]) if x in toward_root), None)
    if start is None:
        return [], None
    cycle = [root, start]
    while cycle[-1] != root:
        cycle.append(toward_root[cycle[-1]])
    return [helpers.finding(e, 'BS-broken-chain', 'cycle',
        'qualified prerequisite cycle observed; investigate without unlinking or releasing cards',
        {'cycle': cycle, 'nodes_observed': len(cache), 'edges_observed': edges,
         'atomic_snapshot': False, 'global_absence': 'unknown'})], None


def diagnose(e, source, wanted, now, *, clock=None):
    """Return manual existing-format findings and an explicit refusal, if any.

    The caller owns whole-acquisition publication: buffer all findings and clear
    them on ANY subsequent detail/owner/history/budget/error/elapsed failure.
    """
    relevant = set(wanted) & set(CAPABILITIES)
    if not relevant:
        return [], None
    if not _qualified(source):
        return [], 'source_unavailable'
    helpers = _helpers()
    try:
        if e.card['status'] == 'ready' and 'BS-ready-worker-free' in relevant:
            now = clock() if clock is not None else now
            why = _guard(e, now, helpers, pending=True)
            if why:
                return [], why
            age = now - helpers.chronology(e, now)
            if age < READY_GRACE_S:
                return [], None
            return [helpers.finding(e, 'BS-ready-worker-free', 'pending_claim_observation',
                'aged ready card retains a pending worker-claim diagnostic; actual eligibility and next poll unknown',
                {'quiet_s': age, 'admission_code': 'pending_worker_claim',
                 'claim_eligibility': 'unknown', 'next_poll': 'unknown',
                 'queue_order': 'unknown', 'advertised_capacity_is_authority': False})], None
        if 'BS-broken-chain' in relevant and e.dependencies and e.card['status'] not in helpers.TERMINAL:
            return _cycle(e, source, now, clock, helpers)
        return [], None
    except helpers.EvidenceUnavailable as exc:
        return [], 'history_unavailable: ' + str(exc)
