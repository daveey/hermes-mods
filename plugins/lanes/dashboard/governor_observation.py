"""Consume core-owned observational coverage only in qualified lanes scopes."""
import sqlite3


def prepare(read_snapshot):
    """HTTP/canonical reads finish before the presentation read reservations."""
    from hermes_cli import kanban_db as kb
    try:
        from hermes_cli import kanban_governor_lanes as source
        from hermes_cli.kanban_dispatch_owner import get_dispatch_owner
    except ImportError:
        return {}
    out = {}
    for meta in kb.list_boards(include_archived=False):
        slug, path = meta.get('slug') or kb.DEFAULT_BOARD, meta['db_path']
        try:
            if get_dispatch_owner(path) is None:
                continue
            receipt = read_snapshot(path=path, board=slug)
            if receipt.get('available') and not receipt.get('stale') and receipt.get('phase') != 'preclaim_aborted':
                continue  # Preserve real serving-owner dispatch readings/charges.
            out[slug] = dict(prepared=source.prepare(path, board=slug))
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            out[slug] = dict(error=str(exc))
    return out


def read_options(states, slug):
    """Match the prepared canonical cut, not process-local dispatch enrollment.

    Non-serving boards can retain a shadow cut without being selected for sync
    dispatch in this process. Final core qualification still checks that exact
    source; selecting it grants no owner or dispatch authority.
    """
    prepared = states.get(slug, {}).get('prepared')
    if prepared is None:
        return {}
    native = prepared.document['binding']['feed_revision'] is None
    return dict(native_reader=not native, local=native)


def consume(states, slug, conn, evidence, receipt):
    state = states.get(slug)
    if state is None:
        return receipt
    try:
        if 'error' in state:
            raise ValueError(state['error'])
        from hermes_cli import kanban_governor_lanes as source
        return source.in_view(conn, evidence, state['prepared'], board=slug)
    except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return dict(board=slug, available=False, stale=True, governors=[],
                    source='canonical_governor_observation', reason=str(exc))


def deliver(view):
    """Cached projections are historical until their observations requalify.

    Run outside cache locks and SQLite reservations. Never mutate the shared
    value or renew original source timestamps; a failed board stays unknown.
    """
    from copy import deepcopy
    scopes = (view.get('governors') or {}).get('scope', [])
    if not any(row.get('observation') for row in scopes):
        return view
    try:
        from hermes_cli import kanban_governor_observation as source
    except ImportError:
        return view
    result = deepcopy(view)
    governors = result['governors']
    failures = {}
    qualified = {}
    for row in governors['scope']:
        doc = row.get('observation')
        if not doc:
            continue
        board = row['board']
        raw = {key: value for key, value in doc.items() if key not in ('available', 'age_s')}
        try:
            qualified[board] = source.consume(raw['binding']['path'], raw, board=board)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            failures[board] = str(exc)
    return demote(result, failures, qualified=qualified)


def demote(view, failures, *, qualified=None):
    """Reject board-local observation evidence without dropping ordinary data.

    Observational receipts carry no governor charges or global passes, so only
    their availability/accounting can be withdrawn; sibling dispatch charges
    and ordinary cards remain untouched.
    """
    from copy import deepcopy
    import time
    result = deepcopy(view)
    governors = result.get('governors')
    if not governors:
        return result
    qualified = qualified or {}
    for row in governors['scope'] + [s for rule in governors['rows'] for s in rule['scope']]:
        if not row.get('observation'):
            continue
        board = row['board']
        if board in failures:
            row.update(available=False, accounting_available=False, reason=failures[board])
            row['observation'].update(available=False, age_s=time.time() - row['observation']['sampled_at'])
        elif board in qualified:
            row['observation'] = qualified[board]
            row['age_s'] = qualified[board]['age_s']
    if failures:
        governors.update(available=False, lane_accounting_available=False, idle_total=None, incomplete_lanes=None)
        governors['stale_sources'].extend(dict(board=board, reason=reason) for board, reason in failures.items())
        for rule in governors['rows']:
            if any(s['board'] in failures for s in rule['scope']):
                rule['partial'] = True
                if rule['state'] != 'on':
                    rule['state'] = 'unknown'
        governors['counts'] = {state: sum(r['state'] == state for r in governors['rows'])
                               for state in ('on', 'off', 'at_cap', 'unknown')}
    return result


def revalidate(states):
    """Return per-board failures after all SQL snapshots close."""
    if not states:
        return {}
    try:
        from hermes_cli import kanban_governor_lanes as source
    except ImportError:
        return {}
    failures = {}
    for slug, state in states.items():
        if 'prepared' in state:
            try:
                source.revalidate(state['prepared'], board=slug)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                failures[slug] = str(exc)
    return failures
