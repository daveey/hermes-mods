"""Read-only adapters for the panel reducer's extra inputs. Canonical ask
reconciliation belongs to source admission, not presentation reads.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
import threading
from pathlib import Path

log = logging.getLogger('session-panel')
_LOCK = threading.RLock()


def _obj(value):
    if isinstance(value, dict):
        return value
    try:
        value = json.loads(value or '{}')
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def process_inputs(session, lineage, profile):
    """Capture actual process probes, never renew a carried observation's lease."""
    annotated = {'id': session, 'profile': profile, '_lineage_ids': list(lineage)}
    try:
        producer = importlib.import_module('hermes_cli.process_session_activity')
    except ImportError:
        return []
    # A checkpoint birth can arrive inside the sidebar adapter's three-second
    # cache. This admitted producer pass must probe, not certify that old cache.
    producer._invalidate_cache()
    producer.annotate_background_activity([annotated])
    details = {r.get('id'): r for r in annotated.get('background_processes') or []}
    items = []
    for obs in annotated.get('execution_observations') or []:
        identity = _obj(obs.get('identity'))
        if identity.get('kind') != 'process':
            continue
        wid = identity.get('work_id')
        if not wid:
            raise ValueError('process inventory identity unavailable')
        proc = details.get(wid) or {}
        item = {'id': wid, 'work_id': wid, 'gateway': identity.get('gateway'),
                'profile': identity.get('profile'), 'execution_observations': [obs],
                'title': proc.get('command') or 'Background process'}
        if proc.get('started_at') is not None:
            item['started_at'] = proc['started_at']
        items.append(item)
    return items


# The fields of a processes.json entry that runtime_inputs reads for a chat: core's process inventory
# (hermes_cli.process_session_activity._collect, from process_inputs above and refresh_outcome's process
# items) and, on newer core, refresh_outcome's foreign-checkpoint status (hermes_state_process_checkpoint).
# tests/test_runtime_fingerprint.py fails if runtime_inputs reads a field missing here, or the file
# through another module.
PROCESS_CHECKPOINT_FIELDS = ('pid_scope', 'pid', 'host_start_time', 'session_id', 'command', 'started_at',
                             'session_key', 'parent_session_id', 'owner_task_id', 'task_id', 'sandbox_key')


def invalidate_process_cache():
    try:
        importlib.import_module('hermes_cli.process_session_activity')._invalidate_cache()
    except ImportError:
        pass


def checkpoint_paths():
    """The process checkpoints core's inventory reads (its own `_checkpoint_paths`)."""
    try:
        return importlib.import_module('hermes_cli.process_session_activity')._checkpoint_paths()
    except ImportError:
        return ()


def process_fingerprints(lineages, core_lineage=None):
    """session -> a hashable value that changes whenever the processes.json evidence runtime_inputs reads
    for that chat may have: the read fields of every host entry core attributes to the chat's lineage
    (core's own `_owner_ids`), per checkpoint file (the file names the entry's profile). None when the
    chat owns no entry. A kernel probe (pid still alive) is not a file field: the producer's timed
    re-probe of a chat holding processes covers it. Sandbox-scope (non-host) entries count too: core's
    checkpoint status reads them. `core_lineage` (session -> ids) adds the compression lineage
    refresh_outcome reads to the panel lineage."""
    try:
        producer = importlib.import_module('hermes_cli.process_session_activity')
    except ImportError:
        return {session: None for session in lineages}
    by_owner = {}
    for path in producer._checkpoint_paths():
        try:
            entries = json.loads(path.read_text(encoding='utf-8-sig'))
        except Exception:
            continue  # core reads an unreadable checkpoint as no entries; so does this
        for item in entries if isinstance(entries, list) else ():
            if not isinstance(item, dict):
                continue
            evidence = (str(path), json.dumps([item.get(k) for k in PROCESS_CHECKPOINT_FIELDS], default=str))
            for owner in producer._owner_ids(item):
                by_owner.setdefault(owner, set()).add(evidence)
    out = {}
    for session, lineage in lineages.items():
        ids = dict.fromkeys([session, *lineage, *((core_lineage or {}).get(session) or ())])
        found = set().union(*(by_owner.get(i, ()) for i in ids))
        out[session] = tuple(sorted(found)) if found else None
    return out


def read(reader, session, lineage):
    out = {'outcome_json': {}, 'requests': [], 'subagents': [], 'processes': [], 'rentals': [], 'input_errors': []}
    db = reader.conn(reader.state_db())
    home = reader.state_db().parent
    known_absent = False
    try:
        if db is None and hasattr(reader, '_aurora_session_outcomes'):
            aurora_outcomes = reader._aurora_session_outcomes([session])
            if aurora_outcomes is not None:
                known_absent = session not in aurora_outcomes
                out['outcome_json'] = _obj(aurora_outcomes.get(session))
        else:
            row = db.execute('SELECT outcome_json FROM sessions WHERE id=?', (session,)).fetchone() if db else None
            known_absent = db is not None and row is None
            out['outcome_json'] = _obj(row['outcome_json']) if row else {}
    except Exception:
        out['input_errors'].append('session outcome unavailable')
        log.debug('panel outcome unavailable', exc_info=True)
    # Read the current frozen revision, but overlay its CURRENT lifecycle. A revision
    # body still says open after withdrawal; reading body alone resurrects old asks.
    profile = home.name if home.parent.name == 'profiles' else 'default'
    # Like the fast lane, a successfully queried absent own row has no
    # request authority. Do not resurrect surviving store rows for deleted chats.
    canonical = [] if known_absent else None
    direct_aurora = bool(getattr(reader, '_use_direct_aurora_asks', lambda: False)())
    if not known_absent and hasattr(reader, 'user_step_requests'):
        try:
            canonical = reader.user_step_requests(session, lineage)
        except Exception:
            if getattr(reader, 'home_context', None) is not None:
                raise  # explicit refusal cannot become a raw-store fallback
            out['input_errors'].append('aurora asks unavailable' if direct_aurora else 'user-steps requests unavailable')
            log.debug('panel canonical requests unavailable', exc_info=True)
    store = reader.conn(home / 'user-steps' / 'actions.sqlite3') if (canonical is None and not direct_aurora) else None
    out['profile'] = profile
    explicit = getattr(reader, 'home_context', None) is not None
    if explicit:
        ident = reader._home_identity()
        out['gateway'] = ident.get('gateway') or ''
        install = ident.get('install_id')
        out['gateway_aliases'] = [f'install:{install}'] if install else []
    else:
        try:
            out['gateway'] = reader.ksc.load_identity().gateway
            # user-steps owns local requests as `install:<id>`: the same gateway under its other name.
            try:
                from hermes_cli.install_identity import get_install_id
                install = get_install_id()
                out['gateway_aliases'] = [f'install:{install}'] if install else []
            except Exception:
                out['gateway_aliases'] = []
        except (AttributeError, OSError, ValueError, RuntimeError):
            # Core raises SyncUnavailable (RuntimeError) on standalone/unenrolled
            # installs. Missing hub identity must not discard the local panel inputs.
            out['gateway'] = ''
    if canonical is not None:
        out['requests'] = canonical
    elif store is not None:
        try:
            marks = ','.join('?' for _ in lineage)
            rows = store.execute('SELECT r.state,r.resolution,v.body FROM requests r JOIN revisions v '
                                 'ON r.namespace=v.namespace AND r.id=v.id AND r.revision=v.revision '
                                 f'WHERE r.session IN ({marks}) ORDER BY r.rowid', tuple(lineage)).fetchall()
            for row in rows:
                body = _obj(row['body'])
                body.update(state=row['state'], resolution=_obj(row['resolution']) if row['resolution'] else None)
                # The path is profile-scoped and owner is still verified against its own row.
                owner = _obj(body.get('owner'))
                if owner.get('storedSessionId') in lineage and owner.get('profile', 'default') == profile:
                    out['requests'].append(body)
        except Exception:
            out['input_errors'].append('user-steps requests unavailable')
            log.debug('panel requests unavailable', exc_info=True)
    profile = home.name if home.parent.name == 'profiles' else 'default'
    annotated = {'id': session, 'profile': profile, '_lineage_ids': list(lineage)}
    if explicit:
        out['input_errors'].extend(['subagent inventory adapter unavailable',
                                    'process inventory adapter unavailable',
                                    'rental inventory adapter unavailable'])
    else:
        for module_name, fn_name in (('hermes_cli.subagent_session_activity', 'annotate_subagent_activity'),
                                      ('hermes_cli.process_session_activity', 'annotate_background_activity')):
            try:
                mod = importlib.import_module(module_name)
            except ModuleNotFoundError as exc:
                if exc.name in (module_name, module_name.split('.', 1)[0]):
                    continue
                out['input_errors'].append(module_name.rsplit('.', 1)[-1] + ' unavailable')
                log.debug('panel runtime unavailable', exc_info=True)
                continue
            except Exception:
                out['input_errors'].append(module_name.rsplit('.', 1)[-1] + ' unavailable')
                log.debug('panel runtime unavailable', exc_info=True)
                continue
            try:
                getattr(mod, fn_name)([annotated])
            except Exception:
                out['input_errors'].append(module_name.rsplit('.', 1)[-1] + ' unavailable')
                log.debug('panel runtime unavailable', exc_info=True)
        observations = annotated.get('execution_observations') or []
        processes = {r.get('id'): r for r in annotated.get('background_processes') or []}
        subagent_titles: dict[str, str | None] = {}
        subagent_title_errors: set[str] = set()
        if db is None:
            subagent_wids = list(dict.fromkeys(
                _obj(obs.get('identity')).get('work_id')
                for obs in observations
                if _obj(obs.get('identity')).get('kind') == 'subagent' and _obj(obs.get('identity')).get('work_id')
            ))
            if subagent_wids:
                try:
                    from hermes_cli import aurora_sessions as _as
                    aurora_enabled = bool(_as.is_aurora_primary_enabled())
                except Exception:
                    aurora_enabled = False
                    subagent_title_errors.update(subagent_wids)
                if aurora_enabled:
                    batch_fn = getattr(_as, 'get_sessions_batch', None)
                    if callable(batch_fn):
                        try:
                            fetched = batch_fn(subagent_wids)
                            if not isinstance(fetched, dict):
                                raise TypeError(f'get_sessions_batch returned {type(fetched).__name__}')
                            for swid in subagent_wids:
                                srow = fetched.get(swid)
                                subagent_titles[swid] = srow.get('title') if isinstance(srow, dict) else None
                        except Exception:
                            subagent_title_errors.update(subagent_wids)
                    else:
                        for swid in subagent_wids:
                            try:
                                srow = _as.get_session(swid)
                                subagent_titles[swid] = srow.get('title') if isinstance(srow, dict) else None
                            except Exception:
                                subagent_title_errors.add(swid)
        for obs in observations:
            identity = _obj(obs.get('identity'))
            kind, wid = identity.get('kind'), identity.get('work_id')
            if kind not in ('subagent', 'process'):
                continue
            if not wid:
                out['input_errors'].append(f'{kind} inventory unknown: {obs.get("unknown_reason") or "missing identity"}')
            item = {'id': wid or f'{kind}-unknown', 'work_id': wid, 'gateway': identity.get('gateway'),
                    'profile': identity.get('profile'), 'execution_observations': [obs]}
            if kind == 'subagent':
                title = None
                if db is not None:
                    try:
                        row = db.execute('SELECT title FROM sessions WHERE id=?', (wid,)).fetchone()
                        title = row['title'] if row and row['title'] else None
                    except Exception:
                        out['input_errors'].append('subagent title unavailable')
                elif wid:
                    if wid in subagent_title_errors:
                        out['input_errors'].append('subagent title unavailable')
                    else:
                        title = subagent_titles.get(wid)
                item['title'] = title or 'Sub-agent'
            else:
                proc = processes.get(wid) or {}
                item['title'] = proc.get('command') or 'Background process'
                if proc.get('started_at') is not None:
                    item['started_at'] = proc['started_at']
            out['subagents' if kind == 'subagent' else 'processes'].append(item)
        # Reuse the rentals API's shared service/snapshot, not another cloud collector.
        try:
            name = '_session_panel_rentals_api'
            with _LOCK:
                api = sys.modules.get(name)
                if api is None:
                    path = Path(__file__).resolve().parents[1] / 'compute-rentals' / 'dashboard' / 'plugin_api.py'
                    spec = importlib.util.spec_from_file_location(name, path)
                    assert spec is not None and spec.loader is not None
                    api = importlib.util.module_from_spec(spec)
                    sys.modules[name] = api
                    try:
                        spec.loader.exec_module(api)
                    except BaseException:
                        sys.modules.pop(name, None)
                        raise
            service = api._plugin().get_service()
            service.start_refresh()
            for sid in lineage:
                inventory = service.inventory(session_id=sid, profile=profile, refresh=False)
                for machine in inventory.get('machines') or []:
                    if any(o.get('gateway_id') == inventory.get('gateway_id') and o.get('profile') == profile and o.get('session_id') == sid for o in machine.get('ownership') or []):
                        out['rentals'].append({**machine, 'id': machine['key'], 'title': machine.get('display_name') or machine.get('provider_id') or 'machine'})
        except Exception:
            out['input_errors'].append('rentals unavailable')
            log.debug('panel rentals unavailable', exc_info=True)
    return out

