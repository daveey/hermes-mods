"""Current CP progress boundary: board visibility is not semantic progress.

The only acquired producer here is CanonicalSources. A source without an
independently qualified session/process capability cannot establish chat turns,
process-log movement, prediction deadlines or consecutive misses. In particular
an empty CP comment history is not an empty transcript or process inventory.

Import is inert. Shared helpers are resolved lazily from the production canonical
module name, never by importing scan.py back into itself or loading a SQL reader.
See PROGRESS-COMPATIBILITY.md for the per-producer contract and remaining port.
"""
from __future__ import annotations

import sys


CAPABILITIES = {
    'BS-no-progress': {
        'coverage': 'partial',
        'reason': (
            'exact live-run canonical CP board-report visibility supported; '
            'semantic session progress, authority-scoped process.list evidence '
            'and prediction/miss-rearm snapshots unavailable in the CP-only source; '
            'surviving session/process producers are not retired'
        ),
    },
}


def _helpers():
    return sys.modules.get('_session_repair_current_scan')


def _current_run(e, helper):
    """Exact CP custody, independent of shared dispatch (no recursive diagnose)."""
    if e.waits:
        return None, 'wait_present'
    live = [run for run in e.runs if run.get('status') == 'running']
    rid = e.card.get('current_run_id')
    if not isinstance(rid, str) or len(live) != 1 or live[0]['id'] != rid:
        return None, 'current_run_unavailable'
    run = live[0]
    if (run.get('ended_at') is not None or not isinstance(run.get('worker_id'), str)
            or not run['worker_id'] or run['worker_id'] != e.card.get('lease_owner')):
        return None, 'run_custody_mismatch'
    if helper.stamp(e.card.get('lease_expires_at')) != helper.stamp(run.get('lease_expires_at')):
        return None, 'lease_snapshot_changed'
    return run, None


def observe_card(e, now):
    """Project qualified current facts without manufacturing a legacy snapshot.

    This is a board visibility observation, not an evaluate()/classify() input.
    Separate event/comment IDs retain their real producer identities; neither is
    circuit_breaker.comment_count. Liveness belongs only to the exact current
    run. Missing session/process capabilities stay unavailable, not {} or zero.
    The caller must retain scan-wide acquisition qualification before publication.
    """
    helper = _helpers()
    if helper is None:
        raise RuntimeError('canonical_progress_helpers_unavailable')
    why = helper.refusal(e, now, running=e.card['status'] == 'running')
    if why:
        raise helper.EvidenceUnavailable(why)
    helper.chronology(e, now)
    run = None
    if e.card['status'] == 'running':
        # Reuse all production custody checks, including exact run/worker,
        # heartbeat and lease equality, waits and liveness freshness. Do not
        # independently weaken them for a supposedly read-only snapshot.
        run, why = _current_run(e, helper)
        if why:
            raise helper.EvidenceUnavailable(why)
        _, why = helper.runtime_visibility(e, run, now)
        if why:
            raise helper.EvidenceUnavailable(why)
    events = tuple({'id': event['id'], 'kind': event['kind'],
                    'at': helper.stamp(event['created_at'])} for event in e.events)
    comments = tuple({'id': comment['id'], 'at': helper.stamp(comment['created_at'])}
                     for comment in e.comments)
    reports = [event['at'] for event in events] + [comment['at'] for comment in comments]
    beat = helper.stamp(run['last_heartbeat_at']) if run is not None else None
    if run is not None:
        reports.append(helper.stamp(run['started_at']))
    updated = helper.stamp(e.card['updated_at'])
    # Automatic CP heartbeats mutate updated_at without a card event. Any
    # update NOT explained by the exact run heartbeat is conservatively a board
    # report, as in current_scan.runtime_visibility. No timestamp is invented.
    if updated != beat:
        reports.append(updated)
    return {
        'card': e.card['id'], 'owning_session_id': e.owning_session_id,
        'version': e.card['version'], 'observed_at': e.observed_at,
        'status': e.card['status'], 'run_id': run['id'] if run else None,
        'events': events, 'comments': comments,
        'last_board_report_at': max(reports) if reports else None,
        'runtime_liveness_at': beat,
        'session_progress': 'unavailable', 'process_progress': 'unavailable',
        'prediction': 'unavailable',
    }


def diagnose(e, source, wanted, now, *, clock=None):
    """Existing finding dictionaries plus an explicit refusal, no side effects.

    Final acquisition/TTL qualification remains the shared scanner's job. Never
    publish this per-card result if a later inventory/detail/custody read fails.
    No legacy snapshots are read, created, persisted, or used as miss authority.
    """
    if 'BS-no-progress' not in wanted:
        return [], None
    helper = _helpers()
    if helper is None:
        return [], 'canonical_progress_helpers_unavailable'
    if source is None or not source.complete or source.errors:
        return [], 'canonical_progress_source_unavailable'
    why = helper.refusal(e, now, running=e.card['status'] == 'running')
    if why:
        return [], why
    helper.chronology(e, now)
    if e.card['status'] != 'running':
        return [], 'semantic_progress_source_unavailable'
    # Preserve the existing exact-run, four-hour report-visibility observation
    # byte-for-byte. It explicitly labels runtime progress unknown and carries
    # manual commands=[], never wake/reclaim/nudge authority.
    run, why = _current_run(e, helper)
    if why:
        return [], why
    return helper.runtime_visibility(e, run, now)
