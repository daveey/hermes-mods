"""Consume core-owned observational coverage only in qualified lanes scopes."""
import sqlite3


def serving_of(read_snapshot, path, slug):
    """Lanes' own receipt facts for an exact-owner scope; None when serving evidence is fresh.

    A file/sidecar read only (no SQL, no network). Core never learns liveness: it
    binds this evidence and the lanes consumer re-reads it at every consumption.
    """
    from pathlib import Path
    from hermes_cli.kanban_dispatch_owner import owner_binding
    import math
    try:
        binding = owner_binding(Path(path))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    if binding['dispatch_owner'] is None:
        return None
    receipt = read_snapshot(path=path, board=slug)
    if not receipt.get('available'):
        state = 'unavailable'
    elif receipt.get('stale'):
        state = 'stale'
    elif receipt.get('phase') == 'preclaim_aborted':
        state = 'aborted'
    else:
        return None
    tick = receipt.get('tick_at')
    tick = tick if type(tick) in (int, float) and math.isfinite(tick) else None
    return dict(state=state, board=slug, owner=binding['dispatch_owner'],
                owner_generation=binding['owner_generation'], tick_at=tick)


def _bound_serving(doc):
    held = doc.get('task_accounting') if isinstance(doc, dict) else None
    return held.get('serving') if isinstance(held, dict) else None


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
            out[slug] = dict(prepared=source.prepare(path, board=slug, serving=serving_of(read_snapshot, path, slug)),
                             read=read_snapshot)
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
        _check_serving(state['prepared'].document, state.get('read'), slug)
        return source.in_view(conn, evidence, state['prepared'], board=slug)
    except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return dict(board=slug, available=False, stale=True, governors=[],
                    source='canonical_governor_observation', reason=str(exc))


def _check_serving(doc, read_snapshot, slug):
    """Receipt evidence bound into a document must still be exactly what lanes reads now."""
    bound = _bound_serving(doc)
    if bound is None:
        return
    if read_snapshot is None:
        raise ValueError('serving receipt cannot be revalidated')
    if serving_of(read_snapshot, doc['binding']['path'], slug) != bound:
        raise ValueError('serving receipt changed since observation')


def deliver(view, read_snapshot=None):
    """Cached projections are historical until their observations requalify.

    Run outside cache locks and SQLite reservations. Never mutate the shared
    value or renew original source timestamps; a failed board stays unknown.
    """
    from copy import deepcopy
    scopes = (view.get('governors') or {}).get('scope', [])
    if not any(row.get('observation') for row in scopes):
        return view
    from hermes_cli import kanban_governor_observation as source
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
            _check_serving(raw, read_snapshot, board)
            # Revalidate the projected native wire as well as the source doc.
            # Cached fields can be malformed even when the source is unchanged.
            if row.get('task_accounting_complete'):
                from hermes_cli import kanban_governor_accounting as accounting
                native = row.get('native_charges')
                published = [r for r in governors.get('native_charges', []) if r.get('board') == board]
                if not isinstance(native, dict) or published != [dict(board=board, **native)]:
                    raise ValueError('native charges differ from projected scope')
                if (native != accounting.native_charges(raw['task_accounting']) or
                        not isinstance(native, dict) or
                        any(type(n) is not int or n < 0 for n in native['charges'].values())):
                    raise ValueError('native charges changed since observation')
            qualified[board] = source.consume(raw['binding']['path'], raw, board=board)
        except (OSError, RuntimeError, ValueError, sqlite3.Error, KeyError, TypeError, AttributeError) as exc:
            failures[board] = str(exc)
    return demote(result, failures, qualified=qualified)


def demote(view, failures, *, qualified=None):
    """Reject board-local observation evidence without dropping ordinary data."""
    from copy import deepcopy
    import time
    result = deepcopy(view)
    governors = result.get('governors')
    if not governors:
        return result
    qualified = qualified or {}
    inputs = governors.get('_projection_inputs')
    if failures and inputs:
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location('lanes_governors_reproject', Path(__file__).with_name('governors.py'))
        projector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(projector)
        affected = set()
        for snap in inputs['snapshots']:
            if snap.get('observation') and snap.get('board') in failures:
                affected.update((snap.get('board'), tid) for tid in snap.get('cards', {}))
                snap.update(available=False, stale=True, idle_total=None, native_charges=None,
                            task_accounting_complete=False, cards={}, governors=[], globals=[],
                            reason=failures[snap['board']])
        result['governors'] = governors = projector.project(**inputs)
        # Restore only governor annotations; preserve all ordinary card fields,
        # including annotations derived from an ordinary receipt on this board.
        baseline = {(c.get('board'), c['id']): c for c in inputs['cards']
                    if (c.get('board'), c['id']) in affected}
        def restore(value):
            if isinstance(value, dict):
                card = baseline.get((value.get('board'), value.get('id')))
                if card is not None:
                    for key in ('governor', 'governor_evidence', 'reason'):
                        if key in card:
                            value[key] = deepcopy(card[key])
                        else:
                            value.pop(key, None)
                for key, child in value.items():
                    if key not in ('governors', '_projection_inputs'):
                        restore(child)
            elif isinstance(value, list):
                for child in value:
                    restore(child)
        restore(result)
        by_id = {r['id']: r for r in governors['rows']}
        affected_lanes = {c.get('lane') for c in inputs['cards'] if (c.get('board'), c['id']) in affected}
        for name, lane in result.get('lanes', {}).items():
            if name not in affected_lanes:
                continue
            lane.update(governors=[{**by_id[r['id']], 'lane_count': r['count']}
                                   for r in governors['lane_reasons'].get(name, []) if r['id'] in by_id],
                        governor_held=None, holds=[], fleet_stop=governors['fleet_stop'],
                        held_sessions=[], held_cards=[])
    for row in governors['scope'] + [s for rule in governors['rows'] for s in rule['scope']]:
        if not row.get('observation'):
            continue
        board = row['board']
        if board in failures:
            row.update(available=False, accounting_available=False, task_accounting_complete=False,
                       native_charges=None, reason=failures[board])
            row['observation'].update(available=False, age_s=time.time() - row['observation']['sampled_at'])
        elif board in qualified:
            row['observation'] = qualified[board]
            row['age_s'] = qualified[board]['age_s']
    if failures:
        governors.update(available=False, lane_accounting_available=False, idle_total=None, incomplete_lanes=None)
        governors['native_charges'] = [r for r in governors.get('native_charges', []) if r['board'] not in failures]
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
    from hermes_cli import kanban_governor_lanes as source
    failures = {}
    for slug, state in states.items():
        if 'prepared' in state:
            try:
                _check_serving(state['prepared'].document, state.get('read'), slug)
                source.revalidate(state['prepared'], board=slug)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                failures[slug] = str(exc)
    return failures
