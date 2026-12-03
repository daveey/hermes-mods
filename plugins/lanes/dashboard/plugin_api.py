"""GET /api/plugins/lanes/v1/lanes?hours=6: per lane target and actual share of run-hours, running, ready, held at
the gate, open, done, tokens and estimated cost over the window (core ``kanban_lanes_cli.snapshot``).
PUT /api/plugins/lanes/v1/lanes/{lane}: body ``{"share": n, "paused": bool, "admit_per_day": n,
"max_workers": n|null, "cards_per_day": n|null, "usd_per_day": n|null}`` (any subset;
unsupported worker ceilings or null clears return 409 before any write).
GET /api/plugins/lanes/v1/lanes/flow?window=6h: every open card with step/reason/source plus per-lane done, run-hours,
cost, limits and today's usage (core ``kanban_lanes_flow.snapshot``, the data of ``hermes kanban lanes flow --json``).
GET /api/plugins/lanes/v1/held?lane=x: cards waiting at a lane gate. POST /api/plugins/lanes/v1/held/{card}/admit.

Without lanes: ``GET /v1/lanes`` answers ``{"configured": false, "reason": ...}`` on a core without lanes support or
with no lanes configured, so the panel can say why it is empty; every other route answers 409 in both cases.
Reads are cached for 10 s per window; a write starts a new cache generation, so a read that began before it
cannot be stored after it. REST views retain the last completed exact-parameter snapshot across revisions
and expiry up to 120s, return its age as ``stale_seconds``, and refresh single-flight in the background.
Cold or older keys wait at most 1s, then return ``{configured: true, warming: true}`` without lane data.
Router startup warms the default (6, 6h, collapsed) key. `blocked_on_you` is whatever core's snapshot reports (human-request parks); older
cores omit it and the Desktop strip treats a missing count as 0.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import threading
import time
from functools import lru_cache
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, HTTPException, Query, WebSocket, WebSocketDisconnect

router = APIRouter()
CACHE_S = 10
WINDOWS = (1.0, 6.0, 24.0, 168.0)
FLOW_WINDOWS = ("1h", "6h", "24h", "7d")
LIMIT_FIELDS = ("cards_per_day", "usd_per_day", "max_workers")
_flow_cache: Dict[str, tuple] = {}
_lock = threading.Lock()
_observer_init_lock = threading.Lock()
_view_init_lock = threading.Lock()
_cache: Dict[float, tuple] = {}
_generation = 0


def core():
    """Core's lanes modules, or None on a core that predates them."""
    try:
        from hermes_cli import kanban_db_connect, kanban_lanes, kanban_lanes_cli
    except ImportError:
        return None
    return kanban_db_connect, kanban_lanes, kanban_lanes_cli


def read(hours: float, now: Optional[float] = None) -> Dict[str, Any]:
    if _aurora_enabled():
        return _aurora_view(hours, "6h", False)
    mods = core()
    if mods is None:
        return {"configured": False, "reason": "this Hermes core has no lanes support yet"}
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(hours)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
        generation = _generation
    kbc, _lanes, cli = mods
    try:
        with kbc.connect_closing() as conn:
            snap = cli.snapshot(conn, hours=hours)
    except Exception as exc:  # an unreadable or invalid config is a reason to show, not a 500
        return {"configured": False, "reason": f"lanes configuration is unreadable or invalid: {exc}"}
    if not snap.get("configured"):
        snap = {"configured": False, "reason": "no lanes are configured (kanban.admission.lanes)"}
    with _lock:
        if generation == _generation:
            _cache[hours] = (now, snap)
    return snap


def _written() -> None:
    global _generation
    with _lock:
        _generation += 1
        _cache.clear()
        _flow_cache.clear()


def flow_core():
    """Core's connect module and flow module, or None on a core that predates ``lanes flow``."""
    try:
        from hermes_cli import kanban_db_connect, kanban_lanes_flow
    except ImportError:
        return None
    return kanban_db_connect, kanban_lanes_flow


def flow(window: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Open cards by step and reason; ``{"configured": false, ...}`` where flow is not available."""
    mods = flow_core()
    if mods is None:
        return {"configured": False, "reason": "this Hermes core has no lanes flow support yet"}
    kbc, kanban_lanes_flow = mods
    now = time.time() if now is None else now
    with _lock:
        hit = _flow_cache.get(window)
        if hit and now - hit[0] < CACHE_S and hit[2] == _observation_cursor():
            return hit[1]
        generation = _generation
    observation_cursor = _observation_cursor()
    try:
        with kbc.connect_closing() as conn:
            # Match the CLI's fleet/local selection and ownership of its replica.
            fleet_modules = core()
            if fleet_modules is None:
                raise RuntimeError("this Hermes core has no lanes support yet")
            replica = fleet_modules[2]._fleet(conn, local=False)
            try:
                db = replica if replica is not None else conn
                if 'reader' in inspect.signature(kanban_lanes_flow.snapshot).parameters:
                    evidence = kanban_lanes_flow.Evidence(db) if hasattr(kanban_lanes_flow, 'Evidence') else None
                    contexts = _pr_contexts(db, kanban_lanes_flow, evidence=evidence)
                    with _observer_init_lock:
                        reader = _observations().reader(contexts)
                        observation_cursor = reader.cursor
                    extra = {'evidence': evidence} if evidence is not None else {}
                    body = dict(kanban_lanes_flow.snapshot(db, window=window, reader=reader, **extra))
                else:
                    # Compatibility while the additive core reader seam rolls out.
                    body = dict(kanban_lanes_flow.snapshot(db, window=window))
            finally:
                if replica is not None:
                    replica.close()
    except Exception as exc:
        return {"configured": False, "reason": f"lanes flow is unavailable: {exc}"}
    body["configured"] = bool(body.get("lanes"))
    if not body["configured"]:
        body["reason"] = "no lanes are configured (kanban.admission.lanes)"
    with _lock:
        if generation == _generation:
            _flow_cache[window] = (now, body, observation_cursor)
    return body


def _pr_contexts(db, flow_module, *, evidence=None):
    """Only a PR's owning card evidence invalidates its network observation.

    Only explicit PR/head evidence changes the provider observation. Scheduling,
    comments and dispatch diagnostics change the projection, not GitHub's head.
    """
    from collections import defaultdict
    groups = defaultdict(list)
    identity = tuple(tuple(row) for row in db.execute('PRAGMA database_list'))
    rows = evidence.rows if evidence is not None else db.execute(f'SELECT * FROM tasks WHERE status IN {flow_module._OPEN}')
    for row in rows:
        events = (evidence.events(row['id']) if evidence is not None else
                  db.execute('SELECT id,kind,payload FROM task_events WHERE task_id=? ORDER BY id', (row['id'],)).fetchall())
        pr = None if evidence is not None else flow_module._pr_snapshot(row, events, flow_module._awaiting(row, events))
        url = evidence.pr_url(row) if evidence is not None else (pr or {}).get('url')
        if url:
            def newest(events):
                revision = 0
                for event in events:
                    payload = flow_module._payload(dict(event))
                    meta = payload.get('metadata')
                    pr_evidence = meta if isinstance(meta, dict) else payload
                    carries_pr = any(key in pr_evidence for key in ('published_pr', 'reviewed_pr', 'pr', 'flow_pr', 'head', 'head_sha', 'headRefOid'))
                    if carries_pr:
                        revision = max(revision, event['id'])
                return revision
            revision = newest(events)
            source = evidence.identity(row['id']) if evidence is not None and hasattr(evidence, 'identity') else identity
            # Status belongs to the projection, not provider freshness: a local
            # running -> scheduled transition cannot change GitHub's PR/head.
            # Keep source, contract and explicit PR evidence in the key.
            groups[url].append((row['id'], row['completion_contract'], (source, revision)))
    return {url: (identity, tuple(sorted(cards))) for url, cards in groups.items()}


def _observation_cursor():
    if not _observations.cache_info().currsize:
        return None
    obs = _observations()
    return obs.cursor() if obs is not None else None


@lru_cache(maxsize=1)
def _observations():
    import importlib.util
    from pathlib import Path
    try:
        from hermes_cli.kanban_lanes_flow_pr import Reader
    except ImportError:
        return None
    spec = importlib.util.spec_from_file_location('lanes_observations', Path(__file__).with_name('observations.py'))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys as _hermes_sys
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    from hermes_constants import get_hermes_home
    shared = _sibling('shared_observations').SharedObservations(
        Path(get_hermes_home()) / 'cache' / 'lanes-pr-observations-v1')
    return module.Observations(Reader, trace=_sibling('observation_trace').observer_trace, shared=shared)


@lru_cache(maxsize=1)
def _attention_module():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('lanes_attention', Path(__file__).with_name('attention.py'))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys as _hermes_sys
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module


@lru_cache(maxsize=1)
def _view_module():
    # File-loaded by core's plugin loader and by standalone test harnesses.
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("lanes_view", Path(__file__).with_name("view.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys as _hermes_sys
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module


def _shared_views():
    # lru_cache alone permits duplicate concurrent cold construction.
    with _view_init_lock:
        return _make_shared_views()


@lru_cache(maxsize=1)
def _make_shared_views():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('lanes_shared_views', Path(__file__).with_name('shared_views.py'))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys as _hermes_sys
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module.SharedViews(CACHE_S)


def lane_view(hours: float = 6.0, window: str = "6h", expanded: bool = False):
    _validate_view(hours, window, expanded)
    if _aurora_enabled():
        return _aurora_view(hours, window, expanded)
    mods = core()
    if mods is not None and 'evidence' not in inspect.signature(mods[2].snapshot).parameters:
        # Legacy read/flow already own their expiry. An outer cache would
        # resurrect a nearly expired inner snapshot for another full TTL.
        return _lane_view(hours, window, expanded)
    with _lock:
        generation = _generation
    view = _shared_views().get((hours, window, expanded), (generation, _observation_cursor()),
                               lambda: _lane_view(hours, window, expanded))
    return _sibling('governor_observation').deliver(view)


def _lane_views(hours, window):
    """Both presentation variants share the same hub evidence, including fallback."""
    return _lane_view(hours, window, True, variants=True)


def _lane_view(hours, window, expanded, *, variants=False):
    if _aurora_enabled():
        if variants:
            return {
                'collapsed': _aurora_view(hours, window, False),
                'expanded': _aurora_view(hours, window, True),
            }
        return _aurora_view(hours, window, expanded)
    mods = core()
    if mods is not None and 'evidence' in inspect.signature(mods[2].snapshot).parameters:
        return _current_view(mods, hours, window, expanded, variants=variants)
    snap = read(hours)
    raw = flow(window) if snap.get("configured") else None
    if variants:
        return {name: _view_module().project(snap, raw, flag)
                for name, flag in (('collapsed', False), ('expanded', True))}
    return _view_module().project(snap, raw, expanded)


def _current_view(mods, hours, window, expanded, *, variants=False):
    """One source selection under short read snapshots, for strip AND panel."""
    try:
        from hermes_cli.kanban_lanes_sources import read_view
    except ImportError:
        snap = {'configured': False, 'reason': 'this Hermes core has no lanes support yet'}
        if variants:
            return {name: _view_module().project(snap, None, flag)
                    for name, flag in (('collapsed', False), ('expanded', True))}
        return _view_module().project(snap, None, expanded)
    kbc = mods[0]
    try:
        observations = _sibling('governor_observation').prepare(_sibling('governors').read_snapshot)
        if observations:
            from hermes_cli import kanban_db as kb
            reader = _sibling('board_merge').read_board(kb.kanban_db_path(), snapshot=False)
        else:
            reader = kbc.connect_closing()
        with reader as conn:
            options = {}
            if observations:
                from hermes_cli import kanban_governors as gov
                options = _sibling('governor_observation').read_options(observations, gov._board(conn))
            with read_view(conn, **options) as evidence:
                result = _project_evidence(mods, conn, evidence, hours, window, expanded, variants=variants,
                                           observations=observations)
        observer = _sibling('governor_observation')
        failures = observer.revalidate(observations)
        if failures:
            result = ({name: observer.demote(view, failures) for name, view in result.items()}
                      if variants else observer.demote(result, failures))
        return result
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception('lanes view computation failed')
        snap = {'configured': False, 'reason': f'lanes view is unavailable: {exc}'}
        if variants:
            return {name: _view_module().project(snap, None, flag)
                    for name, flag in (('collapsed', False), ('expanded', True))}
        return _view_module().project(snap, None, expanded)


def token_series(db, policy, *, now=None):
    """Six-hour, 10-minute buckets from canonical run-end usage, like core usage().

    A repeated worker_result for one task/run contributes its maximum reported
    usage once, at the latest report time. Do not merge local/fleet accounting.
    """
    now = int(time.time() if now is None else now)
    cutoff = now - 21600
    out = {name: [0] * 36 for name in policy.lanes}
    for tenant, stamp, tokens in db.execute(
            "SELECT t.tenant, MAX(e.created_at), "
            "MAX(COALESCE(json_extract(e.payload, '$.usage.input_tokens'), 0) + "
            "COALESCE(json_extract(e.payload, '$.usage.output_tokens'), 0)) "
            "FROM task_events e JOIN tasks t ON t.id=e.task_id "
            "WHERE e.kind='worker_result' AND e.created_at > ? "
            "AND json_extract(e.payload, '$.usage') IS NOT NULL GROUP BY e.task_id,e.run_id", (cutoff,)):
        bucket = min(35, max(0, int((stamp - cutoff) // 600)))
        out[policy.lane_of(tenant)][bucket] += int(tokens or 0)
    return out


def _project_evidence(mods, conn, evidence, hours, window, expanded, *, variants=False, sources=False, reader=None,
                      metrics_now=None, observations=None):
    """Same hub-computed projection for owned in-process or borrowed RPC readers."""
    if not sources:
        snap, raw = _governed_sources(mods, conn, evidence, hours, window, observations=observations)
        metrics = _sibling('metrics')
        slots = metrics.fleet_slots()
        if variants:
            return {name: metrics.present(_view_module().project(snap, raw, flag), slots)
                    for name, flag in (('collapsed', False), ('expanded', True))}
        return metrics.present(_view_module().project(snap, raw, expanded), slots)
    metrics_now = time.time() if metrics_now is None else metrics_now
    snap = mods[2].snapshot(conn, hours=hours, evidence=evidence)
    if snap.get('configured'):
        import sqlite3
        policy = mods[1].policy()
        if policy is not None:
            try:
                metrics = _sibling('metrics').project(conn, evidence.conn, policy, window=window,
                                                      now=metrics_now)
            except (sqlite3.Error, OSError, RuntimeError):
                import logging
                logging.getLogger(__name__).exception('lane metrics unavailable')
                metrics = {}
            for name, row in snap.get('lanes', {}).items():
                row.update(metrics.get(name, dict(ticks=None, spend=None)))
    raw = None
    if snap.get('configured'):
        try:
            flow_mods = flow_core()
            if flow_mods is None:
                raise RuntimeError('this Hermes core has no lanes flow support yet')
            flow_mod = flow_mods[1]
            if reader is None:
                contexts = _pr_contexts(evidence.conn, flow_mod, evidence=evidence)
                with _observer_init_lock:
                    reader = _observations().reader(contexts)
            raw = flow_mod.snapshot(evidence.conn, window=window, reader=reader, evidence=evidence, now=metrics_now)
            raw['configured'] = bool(raw.get('lanes'))
            for card in raw.get('cards', []):
                source_row = evidence.row(card['id'])
                card['status'] = source_row['status'] if source_row else None
            _stamp_chats(evidence.conn, raw.get('cards', []))
            from hermes_cli import kanban_governors as gov
            raw['attention'] = _attention_module().project(raw['cards'], evidence, board=gov._board(conn))
            pol = mods[1].policy()
            if pol is not None:
                raw['strip_tokens'] = token_series(evidence.conn, pol)
                six_hour = snap if hours == 6 else mods[2].snapshot(conn, hours=6, evidence=evidence)
                raw['strip_actual'] = {name: row['actual'] for name, row in six_hour['lanes'].items()}
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception('lanes flow computation failed')
            raw = {'configured': False, 'reason': f'lanes flow is unavailable: {exc}'}
    return snap, raw


@lru_cache(maxsize=None)
def _sibling(name):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('lanes_' + name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    import sys as _hermes_sys
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module


def _stamp_chats(db, cards):
    """Stamp each card with the chats linked to it (unreleased ``task_chat_links``), for the session filter."""
    import sqlite3
    ids = [c['id'] for c in cards if c.get('id')]
    linked = {}
    try:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for task, chat in db.execute(
                    'SELECT task_id, chat_session FROM task_chat_links WHERE released=0 AND task_id IN '
                    f'({",".join("?" * len(chunk))})', chunk):
                if chat:
                    linked.setdefault(task, []).append(chat)
    except sqlite3.Error:
        return  # older board without chat links: creator sessions only
    for card in cards:
        if card.get('id') in linked:
            card['chats'] = sorted(set(linked[card['id']]))


def _arm_source(source_conn, source, phase):
    """Give every handle a board's phase reads its own budget, not only the board connection.

    Sources/Evidence read through ``source.conn`` (the fleet replica) and
    ``source.local``. Re-arming only ``source_conn`` left the replica on whatever
    deadline it was opened with: in the projector child that is the job-wide 2 s
    open deadline, so the default board's flow was interrupted once the job
    passed 2 s ('default: lanes flow is unavailable: interrupted').
    """
    import sqlite3
    seen = set()
    for db in (source_conn, getattr(source, 'conn', None), getattr(source, 'local', None)):
        if isinstance(db, sqlite3.Connection) and id(db) not in seen:
            seen.add(id(db))
            _sibling('board_merge').arm_deadline(db, phase=phase)


def _governed_sources(mods, conn, evidence, hours, window, *, observations=None):
    from contextlib import ExitStack
    from collections import defaultdict
    import sqlite3
    from hermes_cli import kanban_db as kb
    from hermes_constants import get_hermes_home
    try:
        from hermes_cli.kanban_lanes_sources import read_view
        from hermes_cli import kanban_governors as gov
    except ImportError:
        return _project_evidence(mods, conn, evidence, hours, window, True, sources=True)
    current = gov._board(conn)
    metrics_now = time.time()
    pairs = []
    # Sidecar receipts do not depend on a successful SQL flow projection.
    metas = kb.list_boards(include_archived=False)
    receipt_by_board = {current: _sibling('governors').read_snapshot(conn=conn, board=current)}
    for meta in metas:
        slug = meta.get('slug') or kb.DEFAULT_BOARD
        if slug != current:
            receipt_by_board[slug] = _sibling('governors').read_snapshot(path=meta['db_path'], board=slug)
    snapshots = list(receipt_by_board.values())
    source_failed = False
    source_errors = []
    with ExitStack() as stack:
        sources = [(current, conn, evidence)]
        for meta in metas:
            slug = meta.get('slug') or kb.DEFAULT_BOARD
            if slug == current:
                continue
            try:
                other = stack.enter_context(_sibling('board_merge').read_board(meta['db_path']))
                options = _sibling('governor_observation').read_options(observations or {}, slug)
                sources.append((slug, other, stack.enter_context(read_view(other, **options))))
            except (OSError, RuntimeError, sqlite3.Error) as exc:
                source_failed = True
                source_errors.append(f'{slug}: {exc}')
                receipt_by_board[slug].update(flow_available=False, flow_reason=str(exc))
        # One immutable PR observation scope for the entire projection. Alternating
        # per-board reader() calls would evict the other boards' published values.
        contexts = defaultdict(list)
        flow_mods = flow_core()
        context_failures = {}
        if flow_mods is not None:
            for slug, source_conn, source in sources:
                try:
                    _arm_source(source_conn, source, 'contexts')
                    for url, context in _pr_contexts(source.conn, flow_mods[1], evidence=source).items():
                        contexts[url].append(context)
                except (OSError, RuntimeError, sqlite3.Error) as exc:
                    context_failures[slug] = str(exc)
        combined = {url: values[0] if len(values) == 1 else values for url, values in contexts.items()}
        with _observer_init_lock:
            reader = _observations().reader(combined)
        for slug, source_conn, source in sources:
            if observations and slug in observations:
                receipt = receipt_by_board[slug]
                qualified = _sibling('governor_observation').consume(observations, slug, source_conn, source, receipt)
                receipt.clear()
                receipt.update(qualified)
            try:
                _arm_source(source_conn, source, 'projection')
                if slug in context_failures:
                    raise RuntimeError(context_failures[slug])
                pair = _project_evidence(mods, source_conn, source, hours, window, True, sources=True, reader=reader,
                                         metrics_now=metrics_now)
            except (OSError, RuntimeError, sqlite3.Error) as exc:
                source_failed = True
                pairs.append(({'configured': True, 'lanes': {}}, {'configured': False, 'reason': f'{slug}: {exc}'}))
                receipt_by_board[slug].update(flow_available=False, flow_reason=str(exc))
                continue
            for card in (pair[1] or {}).get('cards', []):
                card['board'] = slug
            if pair[1] and pair[1].get('configured') is False:
                pair[1]['reason'] = f"{slug}: {pair[1].get('reason', 'flow unavailable')}"
            _sibling('metrics').qualify(pair[0].get('lanes', {}), slug)
            pairs.append(pair)
            receipt = receipt_by_board[slug]
            receipt['flow_available'] = (pair[1] or {}).get('configured') is not False
            receipt['flow_reason'] = (pair[1] or {}).get('reason')
            receipt['open_lanes'] = [name for name, row in pair[0].get('lanes', {}).items() if row.get('open')]
        snap, raw = _sibling('board_merge').merge(pairs, merge_metrics=_sibling('metrics').merge)
        # A flow failure still has an independent summary; an unreadable board
        # has neither. Do not certify the surviving summaries as fleet totals.
        raw['summary_complete'] = not source_failed
        if source_failed:
            raw['flow_complete'] = False
            raw['incomplete_status_lanes'] = list(snap.get('lanes', {}))
            raw['partial_reason'] = '; '.join(filter(None, [raw.get('partial_reason', ''),
                                                           *source_errors, 'board source unavailable']))
    raw['governors'] = _sibling('governors').project(snapshots, raw.get('cards', []), gov.registry(),
        adapter=_sibling('governors').read_adapter(get_hermes_home()))
    return snap, raw


def _need_core():
    """Core's lanes modules, or 409 when this core has none or no lanes are configured."""
    mods = core()
    if mods is None:
        raise HTTPException(status_code=409, detail="this Hermes core has no lanes support yet")
    try:
        configured = mods[1].policy() is not None
    except Exception as exc:  # unreadable or invalid config: nothing to write to
        raise HTTPException(status_code=409, detail=f"lanes configuration is unreadable or invalid: {exc}")
    if not configured:
        raise HTTPException(status_code=409, detail="no lanes are configured (kanban.admission.lanes)")
    return mods


def _unset_admit_per_day(lane: str) -> None:
    """Remove ``admit_per_day`` from the lane so it inherits the default.

    Core's ``set_lane`` treats ``None`` as "unchanged" and has no unset path for this field, so the same
    validated config write is made here and read back; a lane that still carries a value is an error.
    """
    from pathlib import Path

    from hermes_cli.config_backend import write_config_key
    from hermes_constants import get_default_hermes_root

    _kbc, lanes, _cli = _need_core()
    pol = lanes.policy()
    if pol is None or lane not in pol.lanes:
        raise ValueError(f"unknown lane: {lane}")
    path = Path(get_default_hermes_root()) / "config.yaml"
    # A key-scoped mutation preserves settings written after the policy read.
    # Escape literal lane-name dots rather than interpreting them as nested keys.
    key = lane.replace("\\", "\\\\").replace(".", "\\.")
    write_config_key(path, f"kanban.admission.lanes.{key}.admit_per_day", None)
    after = lanes.policy()
    if after is None or lane not in after.lanes or after.lanes[lane].admit_per_day is not None:
        raise HTTPException(status_code=409, detail="admit_per_day was not cleared (read-back still shows a value)")


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _aurora_cp_config():
    try:
        from pathlib import Path
        from hermes_constants import get_hermes_home
        cp_path = Path(__file__).resolve().parents[2] / "aurora_cp.py"
        if not cp_path.is_file():
            return None, None
        mod = _load_helper_vars(str(cp_path))
        cfg = mod["config"](
            Path(get_hermes_home()),
            enable_keys=("HERMES_AURORA_KANBAN", "HERMES_AURORA_PRIMARY"),
        )
        return (mod, cfg) if cfg is not None else (None, None)
    except Exception:
        return None, None


def _aurora_enabled() -> bool:
    try:
        from hermes_cli import aurora_kanban as _ak
        return _ak.is_enabled()
    except ImportError:
        _, cfg = _aurora_cp_config()
        return cfg is not None
    except Exception:
        return False


# Bounded stopgap until core exposes an Aurora revision feed: one full fetch
# per exact view key/process/30s bucket, shared by REST and every stream.
AURORA_REFRESH_S = 30.
_aurora_lock = threading.Lock()
_aurora_cache = {}
_aurora_generation = 0


def _aurora_invalidate():
    global _aurora_generation
    with _aurora_lock:
        _aurora_generation += 1
        _aurora_cache.clear()


def _enrich_aurora_lanes_view(value, cp_mod, cp_cfg):
    """Attach CP max_concurrent_runs -> limits.max_workers & lane_max_workers hold chip when core omits them."""
    from copy import deepcopy
    if not isinstance(value, dict) or value.get('source') != 'aurora' or cp_mod is None or cp_cfg is None:
        return value
    lanes_map = value.get('lanes')
    if not isinstance(lanes_map, dict) or not lanes_map:
        return value
    if all(isinstance(row, dict) and isinstance(row.get('limits'), dict) and 'max_workers' in row['limits'] for row in lanes_map.values()):
        return value
    try:
        raw = cp_mod["request_json"](cp_cfg[0], cp_cfg[1], "GET", "/v1/lanes", timeout=5.0)
        cp_lanes = {
            str(ln["name"]): ln
            for ln in (raw.get("lanes") if isinstance(raw, dict) else [])
            if isinstance(ln, dict) and ln.get("name")
        }
    except Exception:
        return value
    value = deepcopy(value)
    lanes_map = value['lanes']
    for name, row in lanes_map.items():
        if not isinstance(row, dict):
            continue
        meta = cp_lanes.get(name, {})
        raw_max = meta.get("max_concurrent_runs")
        max_workers = int(raw_max) if raw_max is not None else None
        conc_capped = bool(meta.get("concurrency_capped")) or (
            max_workers is not None and int(row.get("running") or 0) >= max_workers
        )
        set_by = meta.get("max_concurrent_runs_set_by")
        reason = meta.get("max_concurrent_runs_reason")
        expires_at = meta.get("max_concurrent_runs_expires_at")
        limits = dict(row.get("limits") or {})
        limits["max_workers"] = max_workers
        row["limits"] = limits
        row["max_workers"] = max_workers
        row["concurrency_capped"] = conc_capped
        row["max_concurrent_runs_set_by"] = set_by
        row["max_concurrent_runs_reason"] = reason
        row["max_concurrent_runs_expires_at"] = expires_at
        if conc_capped:
            row["gated"] = True
            holds = list(row.get("holds") or [])
            if not any(isinstance(h, dict) and h.get("id") == "lane_max_workers" for h in holds):
                by_suffix = f" ({set_by})" if set_by else ""
                holds.append({
                    "id": "lane_max_workers",
                    "group": "lane_dial",
                    "name": f"max {max_workers}w{by_suffix}",
                    "count": int(row.get("ready") or 0) or int(row.get("held") or 0),
                    "cap": max_workers,
                    "set_by": set_by,
                    "reason": reason,
                    "expires_at": expires_at,
                })
            row["holds"] = holds
        if max_workers is not None and isinstance(row.get("strip"), dict):
            strip = dict(row["strip"])
            run_n = int(strip.get("run") if strip.get("run") is not None else (row.get("running") or 0))
            strip["cap"] = max_workers
            strip["cap_kind"] = "max"
            strip["in_share"] = min(run_n, max_workers)
            strip["over"] = max(0, run_n - max_workers)
            row["strip"] = strip
    return value


def _aurora_view(hours, window, expanded):
    from copy import deepcopy
    try:
        from hermes_cli import aurora_kanban as _ak
    except ImportError:
        _ak = None
    cp_mod, cp_cfg = (None, None) if _ak is not None else _aurora_cp_config()
    if _ak is None and cp_cfg is None:
        return {'configured': False, 'reason': 'Aurora lanes API is not available in this Hermes core'}
    _validate_view(hours, window, expanded)
    key = (float(hours), str(window), bool(expanded))
    with _aurora_lock:
        bucket = int(time.monotonic() // AURORA_REFRESH_S)
        cached = _aurora_cache.get(key)
        if cached is None or cached[0] != bucket:
            if _ak is not None:
                value = _ak.get_lanes_view(hours=key[0], window=key[1], expanded=key[2])
                if isinstance(value, dict) and value.get('source') == 'aurora':
                    ecp_mod, ecp_cfg = _aurora_cp_config()
                    value = _enrich_aurora_lanes_view(value, ecp_mod, ecp_cfg)
            else:
                value = cp_mod["lanes_view"](cp_cfg[0], cp_cfg[1], hours=key[0], window=key[1], expanded=key[2])
            if len(_aurora_cache) >= 32:
                _aurora_cache.clear()
            _aurora_cache[key] = (bucket, deepcopy(value))
        return deepcopy(_aurora_cache[key][1])


_AURORA_MISSING = object()


def _aurora_actual_value(actual, key):
    if key == 'max_workers':
        if 'max_workers' in actual:
            return actual.get('max_workers')
        limits = actual.get('limits')
        if isinstance(limits, dict) and 'max_workers' in limits:
            return limits.get('max_workers')
        return _AURORA_MISSING
    return actual.get(key)


def _aurora_change(lane, body):
    try:
        from hermes_cli import aurora_kanban as _ak
    except ImportError:
        _ak = None
    cp_mod, cp_cfg = (None, None) if _ak is not None else _aurora_cp_config()
    if _ak is None and cp_cfg is None:
        raise HTTPException(status_code=409, detail='Aurora lanes API is not available in this Hermes core') from None
    unsupported = sorted(set(body) - {'share', 'paused', 'admit_per_day', 'max_workers'})
    if unsupported:
        raise HTTPException(status_code=422, detail=f"unsupported Aurora field(s): {', '.join(unsupported)}")
    if 'paused' in body and type(body['paused']) is not bool:
        raise HTTPException(status_code=422, detail='paused must be true or false')
    if 'share' in body and (type(body['share']) is not int or not 0 <= body['share'] <= 100):
        raise HTTPException(status_code=422, detail='Aurora share must be an integer from 0 to 100')
    cap = body.get('admit_per_day')
    if cap is not None and (type(cap) is not int or cap < 0):
        raise HTTPException(status_code=422, detail='admit_per_day must be a nonnegative integer or null')
    mw = body.get('max_workers')
    if mw is not None and (type(mw) is not int or mw < 0):
        raise HTTPException(status_code=422, detail='max_workers must be a nonnegative integer or null')
    write_cp_mod, write_cp_cfg = (cp_mod, cp_cfg)
    if _ak is not None and 'max_workers' in body:
        # Older core aurora_kanban.update_lane_from_plugin does not forward max_workers yet;
        # route directly through aurora_cp when configured so Desktop can set/clear max_concurrent_runs.
        write_cp_mod, write_cp_cfg = _aurora_cp_config()
    try:
        if write_cp_mod is not None and write_cp_cfg is not None and (_ak is None or 'max_workers' in body):
            write_cp_mod["update_lane"](write_cp_cfg[0], write_cp_cfg[1], lane, body)
        else:
            _ak.update_lane_from_plugin(lane, body)
    finally:
        # A failed/unknown write outcome must not leave a success cache behind.
        _aurora_invalidate()
    if _ak is not None:
        after = _ak.get_lanes_view(hours=6., window='6h', expanded=False)
        if isinstance(after, dict) and after.get('source') == 'aurora':
            ecp_mod, ecp_cfg = (write_cp_mod, write_cp_cfg) if write_cp_cfg is not None else _aurora_cp_config()
            after = _enrich_aurora_lanes_view(after, ecp_mod, ecp_cfg)
    else:
        after = cp_mod["lanes_view"](cp_cfg[0], cp_cfg[1], hours=6., window='6h', expanded=False)
    actual = after.get('lanes', {}).get(lane)
    if actual is None or any(_aurora_actual_value(actual, key) != value for key, value in body.items()):
        raise HTTPException(status_code=409, detail='Aurora lane change did not match read-back')
    return after


def change(lane: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if _aurora_enabled():
        return _aurora_change(lane, body)
    _kbc, _lanes, cli = _need_core()
    unknown = sorted(set(body) - {"share", "paused", "admit_per_day", *LIMIT_FIELDS})
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    if "paused" in body and type(body["paused"]) is not bool:
        raise ValueError("paused must be true or false")
    extra = {k: body[k] for k in LIMIT_FIELDS if k in body}
    if any(value is None for value in extra.values()) and not hasattr(cli, "UNSET"):
        raise HTTPException(status_code=409, detail="this Hermes core cannot clear lane limits yet")
    if extra:
        # Check before writing; catching TypeError from inside set_lane could hide a bug
        # or report failure after a partial write on an otherwise supported core.
        try:
            inspect.signature(cli.set_lane).bind(lane, share=body.get("share"),
                                                admit_per_day=body.get("admit_per_day"),
                                                paused=body.get("paused"), **extra)
        except TypeError:
            raise HTTPException(status_code=409, detail="this Hermes core does not support the requested lane limits yet")
    unset_admit = "admit_per_day" in body and body["admit_per_day"] is None
    if not (unset_admit and body.get("share") is None and body.get("paused") is None and not extra):
        cli.set_lane(lane, share=body.get("share"), admit_per_day=body.get("admit_per_day"),
                     paused=body.get("paused"), **extra)
    if unset_admit:
        _unset_admit_per_day(lane)
    _written()
    return read(6.0)


def held(lane: Optional[str]) -> Dict[str, Any]:
    if _aurora_enabled():
        try:
            from hermes_cli import aurora_kanban as _ak
            return _ak.get_lanes_held(lane)
        except ImportError:
            cp_mod, cp_cfg = _aurora_cp_config()
            if cp_cfg is not None:
                return cp_mod["lanes_held"](cp_cfg[0], cp_cfg[1], lane)
            return {"cards": []}
    kbc, lanes, _cli = _need_core()
    with kbc.connect_closing() as conn:
        rows = lanes.held(conn, lane)[:200]
    return {"cards": [{"id": r["id"], "title": r["title"], "lane": r["tenant"], "created_at": r["created_at"]}
                      for r in rows]}


def admit(card: str, reason: str) -> Dict[str, Any]:
    if _aurora_enabled():
        # The available CP approve action is a root override that can revoke
        # a run claimed after any client-side precheck. Without an atomic
        # conditional/narrow admit API there is no safe panel mutation.
        raise HTTPException(status_code=409, detail={
            'code': 'aurora_admission_unavailable',
            'admitted': False,
            'reason': 'Aurora requires an atomic conditional lane admission API',
        })
    kbc, lanes, _cli = _need_core()
    with kbc.connect_closing() as conn:
        done = lanes.admit(conn, card, actor="user (lanes panel)", reason=reason, budget=False)  # the user's own admit
    _written()
    return {"admitted": done}


def _delivery_view(hours, window, expanded):
    """All background/REST producers use the stream's bounded child owner."""
    if _aurora_enabled():
        return _aurora_view(hours, window, expanded)
    global _delivery_child_cursor
    if _projector_enabled:
        supervisor = _projector()
        child = supervisor.cursor()
        if child is not None:
            _delivery_child_cursor = child
        cursor = [change_cursor(), _delivery_child_cursor]
        _refresh_cursor(cursor)
        with _lock:
            generation = _generation
        return supervisor.submit((hours, window, expanded), generation, cursor).result(12)['view']
    # Old-core compatibility retains one slot even if a caller times out.
    key = (hours, window, expanded)
    def compute():
        if not _identity.matches(_loaded_identity):
            raise RuntimeError('loaded projection identity unavailable')
        view = _lane_view(*key)
        if not _identity.matches(_loaded_identity):
            raise RuntimeError('fallback identity moved')
        return view
    return _compat_fallback.submit(key, compute).result()


def rest_view(hours, window, expanded):
    """REST delivery retains last completed exact-parameter view across revisions."""
    _validate_view(hours, window, expanded)
    if _aurora_enabled():
        return _aurora_view(hours, window, expanded)
    with _lock:
        generation = _generation
    view = _shared_views().get_stale(
        (hours, window, expanded), (generation, _observation_cursor()),
        lambda: _delivery_view(hours, window, expanded))
    return _sibling('governor_observation').deliver(view)


REST_REFRESH_S = 60.  # default key only; completed views still expire at 120s


class _NoopWarm:
    def close(self):
        return None


def start_legacy():
    """Keep the startup default fresh even without GET or stream demand."""
    if _aurora_enabled():
        return _NoopWarm()
    warmer = _identity.load(_Path(__file__).with_name('default_warm.py'), 'lanes_default_warm')
    return warmer.DefaultWarm(_shared_views(), lambda: (_generation, _observation_cursor()),
                              lambda: _delivery_view(6., '6h', False), interval=REST_REFRESH_S)


@router.get('/v1/lanes/steering')
async def get_steering() -> Dict[str, Any]:
    """Policy-only discovery: no board, replica, projector or threadpool wait."""
    if _aurora_enabled():
        return {'configured': True, 'steering': True, 'source': 'aurora'}
    mods = core()
    if mods is None:
        return {'configured': False, 'steering': False}
    try:
        policy = mods[1].policy()
        return {'configured': policy is not None,
                'steering': bool(policy and any(lane.gated for lane in policy.lanes.values()))}
    except Exception as exc:
        return {'configured': False, 'steering': False, 'reason': str(exc)}


@router.get("/v1/lanes")
async def get_lanes(hours: float = Query(6.0), window: str = Query("6h"), expanded: bool = Query(False)) -> Dict[str, Any]:
    _validate_view(hours, window, expanded)
    try:
        return await asyncio.wait_for(asyncio.to_thread(rest_view, hours, window, expanded), timeout=4.)
    except asyncio.TimeoutError:
        # Also bound threadpool queueing during backend bootstrap contention.
        return {'configured': True, 'warming': True}


@router.get('/v1/governors')
async def get_governors():
    view = await get_lanes(6.0, '6h', False)
    return view.get('governors', {'available': False, 'state': 'unknown', 'rows': [], 'scope': []})


@router.get("/v1/lanes/flow")
async def get_flow(window: str = Query("6h")) -> Dict[str, Any]:
    if window not in FLOW_WINDOWS:
        raise HTTPException(status_code=400, detail=f"window must be one of {', '.join(FLOW_WINDOWS)}")
    return await get_lanes(dict(zip(FLOW_WINDOWS, WINDOWS))[window], window, True)


@router.put("/v1/lanes/{lane}")
async def put_lane(lane: str, body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(change, lane, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/v1/held")
async def get_held(lane: Optional[str] = Query(None)) -> Dict[str, Any]:
    return await asyncio.to_thread(held, lane)


@router.post("/v1/held/{card}/admit")
async def post_admit(card: str, body: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    return await asyncio.to_thread(admit, card, str(body.get("reason") or "admitted from the lanes panel"))


WATCH_S = 0.25  # change-cursor poll; a change is projected on the first tick that sees it
MIN_PROJECT_GAP_S = 3.0 if os.environ.get('HERMES_LANES_CHANGE_ONLY', '1').lower() not in ('0', 'false', 'off', 'no') else 1.0  # reversible start-to-start floor; trailing demand retained
HEARTBEAT_S = 30.0
_seen_cursor = None
_active_streams = 0  # accepted viewers in this backend process, including non-debug clients


def _refresh_cursor(cursor):
    """Invalidate shared GET caches once per source revision, not once per viewer."""
    global _seen_cursor, _generation
    with _lock:
        if cursor != _seen_cursor:
            _seen_cursor = cursor
            _generation += 1
            _cache.clear()
            _flow_cache.clear()


def _validate_view(hours, window, expanded):
    if isinstance(hours, bool) or hours not in WINDOWS or window not in FLOW_WINDOWS or type(expanded) is not bool:
        raise HTTPException(status_code=400, detail="invalid lanes hours, window or expanded")


def _ws_upgrade_authorized(ws):
    # Same canonical gate as Kanban /events, but fail closed if unavailable.
    try:
        from hermes_cli.web_server_chat import _ws_auth_ok
        return bool(_ws_auth_ok(ws))
    except ImportError:
        return False


def change_cursor():
    """Native source admission, followed by semantic—not WAL—revision comparison."""
    if _aurora_enabled():
        return ['aurora', int(time.monotonic() // AURORA_REFRESH_S), _aurora_generation]
    enabled = os.environ.get('HERMES_LANES_CHANGE_ONLY', '1').lower() not in ('0', 'false', 'off', 'no')
    source = _change_source.read(_capture_cursor) if enabled else _capture_cursor()[0]
    observation = _observations().cursor() if _observations.cache_info().currsize else None
    # Freshness is a clock transition even when a stopped source writes nothing.
    freshness = tuple(time.time() <= deadline for deadline in _governor_deadlines)
    return [source, observation, freshness]


_governor_deadlines = ()
_sibling_cursors = {}  # board path -> (settled file stamp, cursor entry)
# A stamp is trusted only once the board has been quiet this long, so a later
# write always moves mtime/ctime past it even on a coarse filesystem clock.
SIBLING_SETTLE_NS = 1_000_000_000


_shm_fds = {}  # -shm path -> [(st_dev, st_ino, fd)] held while the inode is linked
_shm_lock = threading.Lock()


def _release_unlinked_shm_locked(shm):
    """Drop retained fds for ``shm`` that are no longer ours or whose inode is
    unlinked; return the live list. Caller holds ``_shm_lock``."""
    held = _shm_fds.get(shm, [])
    for entry in list(held):
        try:
            f = os.fstat(entry[2])
        except OSError:
            f = None
        if f is None or (f.st_dev, f.st_ino) != (entry[0], entry[1]):
            # Not our fd any more (closed elsewhere, number maybe reused):
            # forget it, never close or read through a foreign fd.
            held.remove(entry)
            continue
        if f.st_nlink == 0:
            held.remove(entry)
            os.close(entry[2])
    if not held:
        _shm_fds.pop(shm, None)
    return held


def _release_unlisted_shm(listed):
    """Apply the same release rule to -shm fds of boards no longer stamped
    (removed or archived), so they go once SQLite unlinks that -shm. A still
    linked -shm keeps its fd: this process may hold a connection on it."""
    with _shm_lock:
        for shm in [s for s in _shm_fds if s not in listed]:
            _release_unlinked_shm_locked(shm)


def _shm_header(shm):
    """(dev, ino, 48-byte wal-index header) of a -shm file, or None if absent.

    SQLite holds its WAL write lock, read marks and DMS lock as fcntl locks on
    -shm, and POSIX drops every fcntl lock a process holds on an inode when any
    fd for that inode is closed. A live SQLite connection in this process may
    use this -shm, so an fd opened here is never closed while the inode is
    linked; it is kept and reused. Once fstat shows the inode unlinked, no
    connection can still lock it (SQLite unlinks -shm only after its last
    in-process user closes, holding the exclusive DMS lock), so it is closed.
    """
    with _shm_lock:
        held = _release_unlinked_shm_locked(shm)
        try:
            s = os.stat(shm)
        except FileNotFoundError:
            return None
        entry = next((e for e in held if (e[0], e[1]) == (s.st_dev, s.st_ino)), None)
        if entry is None:
            try:
                fd = os.open(shm, os.O_RDONLY)
            except FileNotFoundError:
                return None
            f = os.fstat(fd)
            # Keep the fd even if a replacement raced the stat: closing it
            # could release a live connection's locks on that inode too.
            entry = (f.st_dev, f.st_ino, fd)
            _shm_fds.setdefault(shm, held).append(entry)
        return entry[0], entry[1], os.pread(entry[2], 48, 0)


def _settled_stamp(path, now_ns=None):
    """File identity of a sibling board, or None while it may still be moving."""
    stamp = []
    for suffix in ('', '-wal', '-journal'):
        try:
            s = os.stat(path + suffix)
        except FileNotFoundError:
            stamp.append(None)
            continue
        except OSError:
            return None
        stamp.append((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
    newest = max((max(x[3], x[4]) for x in stamp if x), default=None)
    if newest is None:
        return None
    if (time.time_ns() if now_ns is None else now_ns) - newest < SIBLING_SETTLE_NS:
        return None
    # A WAL commit becomes visible only when the writer updates the wal-index
    # header in -shm, after the -wal fsync (synchronous=FULL) and through the
    # mmap, so it moves no file stat. The header bytes (iChange, mxFrame, salts,
    # checksum) do change on every commit: read them so a commit that lands
    # after its last -wal write is never hidden behind an unchanged stamp.
    try:
        stamp.append(_shm_header(path + '-shm'))
    except OSError:
        return None
    return tuple(stamp)


def _capture_cursor():
    """Read after a source notification (or initial demand), never an idle timer."""
    from pathlib import Path
    from hermes_constants import get_default_hermes_root
    try:
        from hermes_cli import kanban_activity_revision as activity
        from hermes_cli import kanban_worker_node as wn
        from hermes_cli.kanban_capacity_evidence import _board as board_of
    except ImportError:
        return None, ()
    mods = core()
    if mods is None:
        return None, ()
    kbc, _, cli = mods
    cursors, paths = [], []
    with kbc.connect_closing() as conn:
        current_board = board_of(conn)
        current_path = next(r[2] for r in conn.execute('PRAGMA database_list') if r[1] == 'main')
        # Cover configured replica creation/replacement even when opening it
        # fails transiently. Recovery must not depend on a local board write.
        replica_path = str(wn._replica_path(conn))
        paths.append(replica_path)
        def incarnation(path):
            try:
                stat = os.stat(path)
                return stat.st_dev, stat.st_ino
            except FileNotFoundError:
                return None
        # Take identity before opening: never label an old SQLite handle with
        # the replacement file's identity if an atomic rename races capture.
        replica_identity = incarnation(replica_path)
        replica = cli._fleet(conn, local=False)
        try:
            for db in (conn, replica):
                if db is not None:
                    path = next(row[2] for row in db.execute('PRAGMA database_list') if row[1] == 'main')
                    paths.append(path)
                    # Revision triggers explicitly omit heartbeat/claim clocks.
                    # Older boards still use event identity, never file write stamps.
                    revision = activity.read_key(db, activity.tables_for(path))
                    cursors.append((path, revision if revision is not None else tuple(
                        db.execute("SELECT coalesce(max(id),0) FROM task_events WHERE kind != 'heartbeat'").fetchone())))
            if incarnation(replica_path) != replica_identity:
                # Source keeps failed captures pending, even after the native
                # notification was consumed. Do not publish a mixed capture.
                raise RuntimeError('replica replaced during lanes cursor capture')
            # Stable through ordinary WAL/checkpoint writes, changes on replace
            # even when the new database has exactly the same revision counters.
            cursors.append(('replica-incarnation', replica_identity))
        finally:
            if replica is not None:
                replica.close()
    root = Path(get_default_hermes_root())
    for path in (root / 'config.yaml', root / 'kanban' / 'lanes-planner.json'):
        paths.append(str(path))
        try:
            stat = path.stat()
            cursors.append((stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            cursors.append(None)
    global _governor_deadlines
    from hermes_constants import get_hermes_home
    from hermes_cli import kanban_db as kb
    import json
    deadlines = []
    seen_siblings = {}
    paths.append(str(kb.boards_root()))
    for meta in kb.list_boards(include_archived=False):
        paths.append(str(kb.board_metadata_path(meta['slug'])))
        board_path = Path(current_path if meta['slug'] == current_board else meta['db_path'])
        if str(board_path) not in paths:
            paths.append(str(board_path))
            import sqlite3
            # Any board write wakes this capture; a quiet sibling whose files are
            # unchanged since a settled stamp keeps its last revision instead of
            # another connection open + read. Stamp before reading: a write that
            # lands during the read changes the next stamp, so it is reread.
            stamp = _settled_stamp(str(board_path))
            kept = _sibling_cursors.get(str(board_path))
            if stamp is not None and kept is not None and kept[0] == stamp:
                cursors.append(kept[1])
                seen_siblings[str(board_path)] = kept
            else:
                try:
                    with _sibling('board_merge').read_board(board_path, snapshot=False) as db:
                        revision = activity.read_key(db, activity.tables_for(board_path))
                        entry = (str(board_path), revision if revision is not None else tuple(
                            db.execute("SELECT coalesce(max(id),0) FROM task_events WHERE kind != 'heartbeat'").fetchone()))
                    cursors.append(entry)
                    if stamp is not None:
                        seen_siblings[str(board_path)] = (stamp, entry)
                except (OSError, RuntimeError, sqlite3.Error):
                    # Preserve the failed path in native coverage, including recovery
                    # writes/replacement; an unreadable sibling cannot hide healthy
                    # board revisions or terminate the shared stream. A failure is
                    # never kept: the next capture reads the board again.
                    cursors.append((str(board_path), 'unavailable'))
        paths.append(str(board_path) + '.governors.json')
    paths.append(str(Path(get_hermes_home()) / 'state/governors/mac-mini.json'))
    _sibling_cursors.clear()
    _sibling_cursors.update(seen_siblings)  # only boards still listed are kept
    if _shm_fds:
        _release_unlisted_shm({p + '-shm' for p in paths})
    for name in paths:
        if not name.endswith('.json') or not (name.endswith('.governors.json') or name.endswith('/mac-mini.json')):
            continue
        try:
            text = Path(name).read_text()
            doc = json.loads(text)
            stamp = doc.get('tick_at', doc.get('read_at'))
            if isinstance(stamp, (int, float)):
                cadence = doc.get('cadence_s', 60)
                # Core owns its receipt freshness bound. The device adapter has
                # no core receipt and retains the documented 3x cadence policy.
                if name.endswith('.governors.json'):
                    from hermes_cli.kanban_governors import freshness_bound
                    bound = freshness_bound(doc)
                else:
                    bound = 3 * cadence if isinstance(cadence, (int, float)) else None
                if isinstance(bound, (int, float)) and 0 <= bound < float('inf'):
                    deadlines.append(stamp + bound)
            # Ignore tick time while unchanged decisions remain fresh.
            cursors.append((name, {k: v for k, v in doc.items() if k not in
                                  ('tick_at', 'read_at', 'tick_completions', 'tick_gap_p95_s')}))
        except (OSError, ValueError, AttributeError, ImportError):
            cursors.append((name, None))
    _governor_deadlines = tuple(deadlines)
    return cursors, tuple(paths)


@router.websocket('/v1/lanes/stream')
async def stream_lanes(ws: WebSocket):
    global _active_streams
    if not _ws_upgrade_authorized(ws):
        await ws.close(code=1008)
        return
    try:
        params = (float(ws.query_params.get('hours', '6')), ws.query_params.get('window', '6h'),
                  ws.query_params.get('expanded', 'false').lower() == 'true')
        _validate_view(*params)
    except (ValueError, HTTPException):
        await ws.close(code=1008)
        return
    await ws.accept()
    debug = ws.query_params.get('debug', 'false').lower() == 'true'
    _active_streams += 1
    try:
        # Keep the census live, rather than freezing it in the helper namespace.
        class Context:
            def __getattr__(self, name):
                if name == '_projector_enabled':
                    return _projector_enabled and not _aurora_enabled()
                return globals()[name]
        await _stream_engine.run(Context(), ws, params, debug)
    except WebSocketDisconnect:
        return
    except (OSError, RuntimeError, TimeoutError):
        try:
            await ws.close(code=1013)
        except (RuntimeError, WebSocketDisconnect):
            pass
    finally:
        _active_streams -= 1


# Capture parent bytes once for the in-process compatibility fence. The child
# supervisor may recapture disk bytes after sync, gated by wire VERSION.
import importlib.util as _import_util
from pathlib import Path as _Path
_spec = _import_util.spec_from_file_location('lanes_rpc_identity', _Path(__file__).with_name('projector_identity.py'))
assert _spec is not None and _spec.loader is not None
_identity = _import_util.module_from_spec(_spec)
import sys as _hermes_sys
with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
    _identity._hermes_loading = True
    _prev_mod = _hermes_sys.modules.get(_spec.name)
    _hermes_sys.modules[_spec.name] = _identity
    try:
        _spec.loader.exec_module(_identity)
    except BaseException:
        if _prev_mod is None:
            _hermes_sys.modules.pop(_spec.name, None)
        else:
            _hermes_sys.modules[_spec.name] = _prev_mod
        raise
    finally:
        _identity.__dict__.pop('_hermes_loading', None)
_loaded_identity = _identity.capture(_Path(__file__).parent)
_change_source = _identity.load(_Path(__file__).with_name('change_source.py'), 'lanes_change_source').Source()
_rpc_client = _identity.load(_Path(__file__).with_name('projector_client.py'), 'lanes_rpc_client')
_stream_engine = _identity.load(_Path(__file__).with_name('stream_engine.py'), 'lanes_stream_engine')
_compat_fallback = _rpc_client.Fallback()
_projector_instance = None
_delivery_child_cursor = None  # unavailable reads are not new observations
_projector_init = threading.Lock()
_projector_enabled = (core() is not None) and (not _aurora_enabled())


def _projector():
    global _projector_instance
    with _projector_init:
        if _projector_instance is None:
            from types import SimpleNamespace
            _projector_instance = _rpc_client.Supervisor(
                SimpleNamespace(core=core, _lane_views=_lane_views, MIN_PROJECT_GAP_S=MIN_PROJECT_GAP_S), _loaded_identity)
        return _projector_instance
