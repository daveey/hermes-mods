"""Read-only BS-unexplained-wait contract; no dispatch or mutation surface.

The integrator calls diagnose with qualified CanonicalSources evidence. Importing
this module has no source/core I/O. Shared helpers are loaded only on diagnosis,
using current_scan's canonical module identity; current_scan need not import us.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


CAPABILITIES = {
    'BS-unexplained-wait': {
        'coverage': 'partial',
        'reason': 'partial coverage: manual orphan-dependency observation only; projected human and owning-session holds retain custody, other unexplained custody is unavailable',
        'status': 'partial',
        'supported': ('orphan_dependency',),
        'unavailable': ('no_reason', 'invalid_human_request', 'agent_owned_stalled', 'triage'),
        'retired': ('outcome_live_work', 'board_replica_reassessment',
                    'session_state_v2_obligation_rehome'),
        'reasons': {
            'orphan_dependency': 'manual observation only; explicit reasonless dependency block with complete empty prerequisites',
            'no_reason': 'raw NULL kind is projected human/dependency; raw NULL is not observable unowned custody',
            'invalid_human_request': 'typed holds and projected human custody survive malformed asks; legacy validator is not a release permit',
            'agent_owned_stalled': 'owning_session holds retain custody; elapsed time does not prove nobody is working',
            'triage': 'triage alone establishes neither an unowned block episode nor a producer absence',
            'outcome_live_work': 'retired obligation producer; no quiet-chat inference or wake authority',
            'board_replica_reassessment': 'retired replica/rehome producer; no age exemption',
            'session_state_v2_obligation_rehome': 'retired obligation/rehome producer; no inferred obligation or rehome authority',
        },
    },
}


def _helpers():
    name = '_session_repair_current_scan'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('current_scan.py'))
        if spec is None or spec.loader is None:
            raise RuntimeError('current-source helpers unavailable')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def diagnose(e, source, wanted, now, *, clock=None):
    """Return existing finding dictionaries and a read-side refusal, never a permit.

    No detail reads, writable facade, SQL, legacy ask parser or producer probes.
    Histories/card equality/ownership must already have been qualified by the
    canonical source. Incomplete/closed scopes cannot lend stale qualification.
    Malformed chronology raises the shared EvidenceUnavailable for the scanner's
    acquisition-publication fence; a refusal is not a healthy coverage result.
    """
    if 'BS-unexplained-wait' not in wanted:
        return [], None
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    if e.card['status'] not in ('blocked', 'triage'):
        return [], None
    helpers = _helpers()
    why = helpers.refusal(e, now)
    if why:
        return [], why
    last = helpers.chronology(e, now)
    if any(r.get('status') == 'running' for r in e.runs):
        return [], 'history_execution_owned'
    if e.waits:
        return [], 'wait_present'
    if e.card['status'] == 'triage':
        return [], 'triage_custody_unavailable'
    # In particular do NOT feed projected human or typed owning-session holds
    # through legacy _human_request/_park_reason and reclassify invalid asks.
    found, why = helpers.unexplained_block(e, now, last)
    if clock is not None:
        # Clock rollback/slow processing cannot publish an expired observation.
        why_now = helpers.refusal(e, clock())
        if why_now:
            return [], why_now
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    return found, why
