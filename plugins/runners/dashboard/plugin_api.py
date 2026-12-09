"""Authenticated cached API. Importing this module never starts a collector.

Mounted by the dashboard at /api/plugins/runners. The core owns Host validation,
OAuth verification and token verification. No caller-selected profile/home is used.

Push (see FleetPusher at the end): while a client read GET /v1/fleet in the last FLEET_INTEREST_S, this process
checks its own (launch) profile's fleet every FLEET_CHECK_S and pushes ``plugin.runners.fleet``
``{feed, epoch, seq, at, profile, hash, fleet}`` when it changed (ignoring build and machine-report times), else
every FLEET_HEARTBEAT_S the fleet again if its reported loads/times moved or ``{..., heartbeat: true}``. The push
thread stops with the router's lifespan. GET /v1/fleet carries the same ``feed`` (host:pid), so a client can tell which connection a push
came from. A fleet over FLEET_PUSH_MAX_BYTES goes out as ``{changed: true}`` only (clients read it).

Cookie sessions require a same-origin Origin for refresh; native loopback session
and registered service tokens can omit Origin, but never send a foreign Origin.
"""
from copy import deepcopy
import importlib.util
from pathlib import Path

import sys
import threading
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

_lock = threading.RLock()


def _backend():
    # Dashboard loads this file by path, outside its package.
    with _lock:
        name = 'hermes_runners_backend'
        if name not in sys.modules:
            root = Path(__file__).resolve().parents[1]
            spec = importlib.util.spec_from_file_location(
                name, root / '__init__.py', submodule_search_locations=[str(root)])
            module = importlib.util.module_from_spec(spec)
            with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
            sys.modules[name] = module
        from hermes_runners_backend.config import ConfigFile
        from hermes_runners_backend.service import Service
        return ConfigFile, Service


def active_profile():
    from hermes_constants import get_hermes_home, profile_name_for_home
    return profile_name_for_home(get_hermes_home())


# One entry per profile home (bounded by the number of profiles; an entry is replaced when its
# file changes and dropped when it fails). A single shared entry made every other profile's poll
# (no runners.yaml -> FileNotFoundError) discard the owner's parsed config, so the owner re-parsed
# and re-validated it (~0.6 s) on each fleet poll. Never cache a Service or a response:
# snapshot owner/revision checks and profile authorization still run per request.
_config_cache = {}


def _signature(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
            stat.st_ctime_ns, stat.st_mode, stat.st_uid, stat.st_gid)


_home_locks = {}


def _home_lock(home):
    # Single-flight per profile home. The module-wide _lock is held only to look the lock up, so a
    # profile without runners.yaml (or with a warm cache) never queues behind another profile's parse.
    with _lock:
        return _home_locks.setdefault(home, threading.Lock())


def service(*, detached=True):
    """A Service on this profile's cached, validated config. ``detached=False`` hands it the cached config itself
    (no per-call deep copy): only for callers that never mutate it or anything it returns (see ``_ci_section``)."""
    from hermes_constants import get_hermes_home
    ConfigFile, Service = _backend()
    home = Path(get_hermes_home()).resolve()
    with _home_lock(home):
        try:
            path = home / 'runners.yaml'
            key = (home, active_profile(), _signature(path))
            cached = _config_cache.get(home)
            if cached is None or cached[0] != key:
                # Drop this home's previous owner/revision BEFORE parsing. An invalid,
                # missing or concurrently changed file must never use stale data.
                _config_cache.pop(home, None)
                config = ConfigFile(path).load()
                if _signature(path) != key[2]:
                    raise RuntimeError('configuration_changed')
                # The fingerprint keys the inventory memo (service.py): computed once per parsed config,
                # not marshalled on every request.
                _config_cache[home] = cached = (key, config, Service.config_fingerprint(config))
            # Detach mutable structures so responses/services cannot poison the
            # validated cache, including its owner epoch and config revision.
            config = deepcopy(cached[1]) if detached else cached[1]
        except Exception:
            _config_cache.pop(home, None)
            raise
    # Only the shared cached config may reuse its precomputed fingerprint. A detached copy is mutable by its
    # caller, so its memo key must come from the config actually in hand (fingerprint=None: Service computes it).
    return Service(home / 'runners/state.sqlite', config, fingerprint=None if detached else cached[2])


def _origin(value):
    # Reject URL syntax not legal in an Origin, including urlsplit's stripped controls.
    if not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('invalid origin')
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment or '?' in value or '#' in value):
        raise ValueError('invalid origin')
    return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)


def authorize(request: Request):
    try:
        from hermes_cli.web_server import _require_token, _has_valid_session_token
    except ImportError:
        raise HTTPException(503, 'auth_unavailable') from None
    token_authenticated = getattr(request.state, 'token_authenticated', False) is True
    if not token_authenticated:
        _require_token(request)
    # In OAuth-gated mode the loopback token must never override cookie policy.
    native = token_authenticated or (
        not getattr(request.app.state, 'auth_required', False)
        and _has_valid_session_token(request))
    origins = request.headers.getlist('origin')
    if origins:
        try:
            if len(origins) != 1 or _origin(origins[0]) != _origin(str(request.url.replace(path='', query='', fragment=''))):
                raise ValueError('cross origin')
        except ValueError:
            raise HTTPException(403, 'cross_origin') from None
    if request.headers.get('sec-fetch-site') in ('cross-site', 'same-site'):
        raise HTTPException(403, 'cross_origin')
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not origins and not native:
        raise HTTPException(403, 'origin_required')


from contextlib import asynccontextmanager


@asynccontextmanager
async def _lifespan(app):
    try:
        yield
    finally:
        try:
            await _drain_caps_job()
        finally:
            stop_fleet_pusher()  # plugin reload / server shutdown: no push thread outlives this router


router = APIRouter(prefix='/v1', dependencies=[Depends(authorize)], lifespan=_lifespan)


def invoke(operation, *args, **kwargs):
    try:
        backend = service()
        profile = active_profile()
        if not profile or backend.config['owner_profile'] != profile:
            raise HTTPException(403, 'owner_profile_mismatch')
        return getattr(backend, operation)(*args, **kwargs)
    except HTTPException:
        raise
    except KeyError:
        raise HTTPException(404, 'not_found') from None
    except ValueError:
        raise HTTPException(400, 'invalid_request') from None
    except (RuntimeError, OSError, RuntimeError, ImportError):
        raise HTTPException(503, 'unavailable') from None


@router.get('/enrollment')
def enrollment(request: Request = None):
    """Profile-local capability discovery; never opens state or starts collection."""
    profile = active_profile()
    try:
        backend = service()
    except FileNotFoundError:
        return dict(contract_version=1, profile=profile, enrolled=False, capabilities=[])
    except (ValueError, RuntimeError, OSError, ImportError):
        raise HTTPException(503, 'configuration_unavailable') from None
    if not profile or backend.config['owner_profile'] != profile:
        raise HTTPException(403, 'owner_profile_mismatch')
    enabled = backend.config['features']['repair_sessions'] and optional_principal(request) is not None
    try:
        refresh = getattr(backend, 'supports_refresh', lambda: True)()
    except (ValueError, RuntimeError, OSError, ImportError):
        raise HTTPException(503, 'configuration_unavailable') from None
    capabilities = ['inventory', 'inspect'] + (['refresh'] if refresh else [])
    if enabled:
        capabilities += (['verify'] if refresh else []) + ['maintenance']
    return dict(contract_version=1, profile=profile, enrolled=True,
                capabilities=capabilities,
                features=dict(repair_sessions=False), repair_session_policy='retired')


@router.get('/inventory')
def inventory():
    return invoke('inventory')


def _fleet():
    # Pure module with no package imports; load it by path like the backend.
    with _lock:
        name = 'hermes_runners_fleet'
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / 'fleet.py')
            module = importlib.util.module_from_spec(spec)
            with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
            sys.modules[name] = module
        return sys.modules[name]


def _waiting_cards(fleet, shadow_dir, boards=None):
    """Use the machine-wide dispatcher's profile policy, not the polled UI profile."""
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from hermes_cli.kanban_db import kanban_home
    from hermes_cli.kanban_db_dispatch import _profile_exists_fn
    token = set_hermes_home_override(kanban_home())
    try:
        return fleet.waiting_cards(shadow_dir, _profile_exists_fn(), boards=boards)
    finally:
        reset_hermes_home_override(token)


def _queue_context(boards=None):
    """Best-effort per-card governor holds from core kanban_governors."""
    holds = {}
    try:
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override
        from hermes_cli.kanban_db import kanban_home
        token = set_hermes_home_override(kanban_home())
    except Exception:
        return holds
    try:
        try:
            from hermes_cli import kanban_governors, kanban_sync_client as ksc
            for slug, db_path in ksc.board_paths():
                if boards is not None and slug not in boards:
                    continue
                snap_path = Path(str(db_path) + getattr(kanban_governors, 'SUFFIX', '.governors.json'))
                doc = kanban_governors._read(snap_path) if hasattr(kanban_governors, '_read') else None
                if not isinstance(doc, dict):
                    continue
                try:
                    age = time.time() - float(doc.get('tick_at') or 0)
                    if not 0 <= age <= kanban_governors.freshness_bound(doc):
                        continue
                except (ValueError, TypeError):
                    continue
                cards = doc.get('cards')
                if isinstance(cards, dict):
                    for tid, entry in cards.items():
                        if isinstance(entry, dict):
                            holds[(slug, tid)] = entry
        except Exception:
            pass
    finally:
        reset_hermes_home_override(token)
    return holds


def _classify_queue(fleet, shadow_dir, boards=None, *, now_ms=None, leases=None):
    """Classify claimable waiting, parked (scheduled/deps), and held (paced/refusal) cards."""
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from hermes_cli.kanban_db import kanban_home
    from hermes_cli.kanban_db_dispatch import _profile_exists_fn
    holds = _queue_context(boards)
    token = set_hermes_home_override(kanban_home())
    try:
        return fleet.classify_queue(
            shadow_dir,
            _profile_exists_fn(),
            boards=boards,
            now_ms=now_ms,
            leases=leases,
            holds=holds,
        )
    finally:
        reset_hermes_home_override(token)


def _synced_boards():
    """Slugs this gateway syncs (core ``board_paths``, under the Kanban home), or None when unknown.

    The sync loop refreshes only these replicas (when it runs here); any other file in the shadow dir
    is a frozen copy of a board dropped from ``kanban.sync.boards``. None makes the scan fall back to
    every replica. The home override is defensive: current core resolves ``kanban_home()`` from the
    environment, not the per-request profile.
    """
    try:
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override
        from hermes_cli import kanban_sync_client as ksc
        from hermes_cli.kanban_db import kanban_home
        token = set_hermes_home_override(kanban_home())
        try:
            return {slug for slug, _ in ksc.board_paths()}
        finally:
            reset_hermes_home_override(token)
    except Exception as exc:  # older core without board_paths, or a refused override: every-replica scan
        logging.getLogger(__name__).warning('runners fleet: synced board list unavailable, scanning every replica: %s', exc)
        return None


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


_AURORA_CP_CACHE = None


def _aurora_cp():
    global _AURORA_CP_CACHE
    if _AURORA_CP_CACHE is None:
        _AURORA_CP_CACHE = _load_helper_vars(str(Path(__file__).resolve().parents[2] / 'aurora_cp.py'))
    return _AURORA_CP_CACHE


_AURORA_CAP_ALIASES = {
    'ssh:mini': 'capability:ssh-mini',
    'capability:ssh-mini': 'ssh:mini',
    'core:ship': 'capability:core-ship',
    'capability:core-ship': 'core:ship',
}


def _expand_aurora_labels(name, raw_labels):
    """Expand worker capabilities to match Aurora CP claim-time placement rules."""
    labels = {str(lbl).strip() for lbl in (raw_labels or ()) if str(lbl).strip()}
    if name == 'vetter-hub':
        labels.add('machine:vetter-hub')
        labels.add('machine:hermes-hub')
    else:
        labels.discard('machine:hub')
        labels.discard('machine:hermes-hub')
        if name:
            labels.add(f'machine:{name}')
    expanded = set(labels)
    for cap in labels:
        alias = _AURORA_CAP_ALIASES.get(cap)
        if alias:
            expanded.add(alias)
        if cap.startswith('capability:'):
            expanded.add(cap[len('capability:'):])
        elif ':' not in cap:
            expanded.add(f'capability:{cap}')
    return expanded


def _parse_aurora_runs_on(raw_req):
    if raw_req is None:
        return []
    if isinstance(raw_req, str):
        s = raw_req.strip()
        if not s:
            return []
        if s.startswith('['):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except ValueError:
                pass
        return [part.strip() for part in s.split(',') if part.strip()]
    if isinstance(raw_req, (list, tuple, set)):
        return [str(x).strip() for x in raw_req if str(x).strip()]
    return []


def _aurora_eligible(card, name, machines):
    """Placement matcher for Aurora CP workers (returns None when card fits, reason otherwise)."""
    entry = machines.get(name) if isinstance(machines, dict) else None
    if entry is None:
        return 'unknown_machine'
    labels = _expand_aurora_labels(name, entry.get('labels'))
    req = _parse_aurora_runs_on(card.get('runs_on'))
    if any(cap not in labels for cap in req):
        return 'missing_capability'
    assignee = str(card.get('assignee') or '').strip()
    if assignee:
        if assignee == name or (assignee == 'hermes-hub' and name == 'vetter-hub'):
            return None
        if assignee in ('vetter-hub', 'hermes-hub') or (isinstance(machines, dict) and assignee in machines):
            return 'assignee_mismatch'
        if assignee.startswith(('profile:', 'machine:', 'pool:')):
            if assignee not in labels:
                return 'assignee_mismatch'
        elif f'profile:{assignee}' not in labels:
            return 'assignee_mismatch'
    return None


def _aurora_cp_gateway_section(fleet, now_ms):
    """Build the fleet gateway section directly from Aurora Control Plane HTTP API."""
    import socket
    cp = _aurora_cp()
    hermes_root = Path(os.environ.get('HERMES_HOME') or (Path.home() / '.hermes')).expanduser()
    cfg = cp['config'](hermes_root, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
    if cfg is None:
        return None
    base_url, token = cfg
    resp = cp['get'](base_url, token, '/v1/workers', timeout=5.0)
    workers = resp.get('workers') if isinstance(resp, dict) else []
    parse_ts = cp['parse_ts']
    machines = {}
    for w in workers if isinstance(workers, list) else []:
        if not isinstance(w, dict) or not w.get('worker_id'):
            continue
        wid = str(w['worker_id'])
        seen_s = parse_ts(w.get('last_seen_at'))
        drain_at_s = parse_ts(w.get('drain_requested_at'))
        meta = w.get('metadata') if isinstance(w.get('metadata'), dict) else {}
        raw_metrics = meta.get('metrics') if isinstance(meta.get('metrics'), dict) else None
        if raw_metrics is not None:
            raw_at = raw_metrics.get('at')
            if isinstance(raw_at, str):
                metrics_s = parse_ts(raw_at)
                raw_metrics = {**raw_metrics, 'at': metrics_s * 1000.0} if metrics_s is not None else None
            elif isinstance(raw_at, (int, float)) and 0 < raw_at < 1e11:
                raw_metrics = {**raw_metrics, 'at': raw_at * 1000.0}
        entry = {
            'max_card_runs': w.get('max_slots'),
            'last_seen': seen_s * 1000.0 if seen_s is not None else None,
            'host_type': w.get('host_type'),
            'labels': list(w.get('capabilities') or []),
            'hold': bool(w.get('draining')),
            'hold_reason': w.get('drain_reason'),
            'hold_owner': w.get('drain_owner'),
            'hold_at': drain_at_s * 1000.0 if drain_at_s is not None else None,
            'metrics': raw_metrics,
            'state': 'active',
        }
        for k in ('health_guard', 'claim_blocked_reason', 'claim_errors', 'ambiguous_claim_hold', 'claim_hold_reason'):
            v = w.get(k) if w.get(k) is not None else meta.get(k)
            if v is not None:
                entry[k] = v
        machines[wid] = entry
    host = socket.gethostname().split('.')[0]
    me = cp['normalize_gateway'](host)
    leases = []
    try:
        for card in cp['list_cards'](base_url, token, status='running', limit=500, timeout=5.0):
            holder = (
                card.get('lease_owner')
                or card.get('worker_id')
                or card.get('lease_holder')
                or (card.get('metadata') or {}).get('worker_id')
            )
            # CP's worker registry, not historical leases, owns machine membership.
            if not holder or str(holder) not in machines:
                continue
            started_s = parse_ts(
                card.get('current_run_started_at')
                or card.get('started_at')
                or card.get('updated_at')
            )
            leases.append({
                'holder': str(holder),
                'board': str(card.get('lane') or card.get('board') or 'default'),
                'task': str(card.get('id') or ''),
                'title': str(card.get('title') or ''),
                'started_at': started_s * 1000.0 if started_s is not None else None,
            })
    except Exception as exc:
        logging.getLogger(__name__).warning('runners fleet: aurora_cp running cards fetch failed: %s', exc)
    waiting = None
    parked = []
    held = []
    try:
        ready_cards = cp['list_cards'](base_url, token, status='ready', limit=500, timeout=5.0)
        waiting = []
        for c in ready_cards:
            entry = {
                'id': str(c.get('id') or ''),
                'task': str(c.get('id') or ''),
                'board': str(c.get('lane') or c.get('board') or 'default'),
                'title': str(c.get('title') or ''),
                'status': 'ready',
                'runs_on': c.get('required_capabilities') or c.get('runs_on'),
                'assignee': c.get('assignee'),
            }
            if (c.get('unmet_dependencies') or 0) > 0:
                parked.append({**entry, 'label': 'parked', 'wait': 'dependency_wait'})
            elif c.get('effectively_deferred') or c.get('is_deferred'):
                parked.append({**entry, 'label': 'parked', 'wait': 'deferred'})
            elif c.get('block_kind'):
                held.append({**entry, 'hold_reason': str(c['block_kind'])})
            else:
                waiting.append(entry)
    except Exception as exc:
        logging.getLogger(__name__).warning('runners fleet: aurora_cp ready cards fetch failed: %s', exc)
        waiting = None
    registry = {'me': me, 'machines': machines}
    return fleet.gateway_workers(registry, leases, now_ms, registry_age_s=0.0,
                                 local_cap=_local_cap(), eligible=_aurora_eligible,
                                 waiting=waiting, parked=parked or None, held=held or None)


def _gateway_section(*, queue_classifier=None):
    import time
    fleet = _fleet()
    now_ms = int(time.time() * 1000)
    aurora_primary = os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in ('1', 'true', 'yes', 'on')
    use_aurora = aurora_primary or os.environ.get('HERMES_AURORA_KANBAN') == '1'
    if use_aurora:
        try:
            section = _aurora_cp_gateway_section(fleet, now_ms)
            if section is not None:
                # Launch intentions remain timeline events until CP registers the worker;
                # the ledger cannot supply authoritative slots or fresh host metrics.
                return fleet.with_worker_events(section, fleet.scaler_ledger_path(), time.time(),
                                                include_launching=False)
        except Exception as exc:
            logging.getLogger(__name__).warning('runners fleet: aurora_cp fallback failed: %s', exc)
            if aurora_primary:
                raise
    try:
        from hermes_cli import kanban_sync_client as ksc, kanban_worker_node as node
    except ImportError:
        section = fleet.gateway_workers(None, [], now_ms, local_cap=_local_cap())
        return fleet.with_worker_events(section, fleet.scaler_ledger_path(), now_ms / 1000)
    boards = _synced_boards()
    shadow_dir = ksc.shadow_path('x').parent
    leases = fleet.live_leases(shadow_dir, now_ms, boards=boards)
    registry = node.registry()  # core caches it for REGISTRY_TTL_S; a failed read keeps the last value
    read_at = node._REGISTRY.get('at')
    age = time.monotonic() - read_at if registry is not None and read_at is not None else None
    parked = None
    held = None
    classify = queue_classifier or _classify_queue
    classified = classify(fleet, shadow_dir, boards, now_ms=now_ms, leases=leases)
    if classified is None:
        waiting = None
    else:
        waiting = classified['waiting']
        parked = classified['parked']
        held = classified['held']
    section = fleet.gateway_workers(registry, leases, now_ms, registry_age_s=age,
                                    local_cap=_local_cap(), eligible=node.eligible,
                                    waiting=waiting, parked=parked, held=held)
    # Worker lifecycle events for the panel's timeline: a read-only look at the autoscaler's ledger,
    # [] on every host that has none.
    return fleet.with_worker_events(section, fleet.scaler_ledger_path(), now_ms / 1000)


# (path, signature) -> parsed ``kanban.max_in_progress``. The cap is machine-wide, so one entry
# serves every profile route; re-parsing the (large) config with pure-Python YAML cost ~0.15 s of
# GIL-held CPU per fleet build, ten times per poll burst.
_cap_cache = None
_cap_lock = threading.Lock()


def _safe_load_yaml(text):
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        from ruamel.yaml import YAML
        return YAML(typ='safe').load(text)


def _configured_cap(path):
    try:
        sig = _signature(path)
    except OSError:
        return None
    global _cap_cache
    with _cap_lock:
        if _cap_cache is not None and _cap_cache[0] == (path, sig):
            return _cap_cache[1]
    try:
        raw = (_safe_load_yaml(path.read_text()) or {})
        raw = (raw.get('kanban') or {}).get('max_in_progress')
        configured = int(raw) if raw is not None and int(raw) > 0 else None
    except Exception:
        return None  # unreadable/invalid: never cached, retried next build
    if _signature(path) == sig:  # changed while parsing: do not cache
        with _cap_lock:
            _cap_cache = ((path, sig), configured)
    return configured


def _local_cap():
    """This machine's dispatcher cap: ``kanban.max_in_progress`` in the kanban home's config.yaml.

    The dispatcher and the board are machine-wide (kanban_home), not per profile. Reading the
    active profile's config gave the memory-derived default (8 on the hub) to every non-default
    profile route, and the panel showed whichever profile answered last.
    """
    override = os.environ.get('HERMES_KANBAN_HOME', '').strip()
    if override:
        home = Path(override).expanduser()
    else:
        from hermes_constants import get_default_hermes_root
        home = get_default_hermes_root()
    configured = _configured_cap(home / 'config.yaml')
    return configured if configured is not None else _default_local_cap()


def _default_local_cap():
    """Core's memory-derived policy without importing its retired board engine.

    512 MiB/worker, floor 2, ceiling 8; unknown memory leaves the cap unset.
    Explicit machine configuration always wins.
    """
    try:
        from gateway.lifecycle_ledger import sample_memory
        sample = sample_memory() or {}
    except Exception:
        return None
    total = sample.get('mem_total_kib')
    if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
        return None
    return max(2, min((total // 1024) // 512, 8))


def _ci_section():
    fleet = _fleet()
    try:
        # Read-only from here on (config, inventory, snapshot): the cached config itself, not a deep copy.
        backend = service(detached=False)
    except FileNotFoundError:
        return dict(state='not_configured', machines=[])
    if backend.config['owner_profile'] != active_profile():
        return dict(state='unavailable', reason='owner_profile_mismatch', machines=[])
    import time
    # Both reads are read-only: the shared memo, not a per-call copy (service.py, card L).
    # ci_workers publishes os/provider/size from raw labels before platform labels are stripped.
    return fleet.ci_workers(backend.inventory(shared=True), fleet.host_load(backend._snapshot(), time.time()))


FLEET_CACHE_S = 5
# An expired value younger than this is served while a background rebuild runs; older, the poll waits.
FLEET_STALE_MAX_S = 120
# profile -> dict(at, value, lock, gen). Each profile has its own entry and its own single-flight lock, so
# the Desktop's concurrent per-profile polls neither evict each other (a scalar cache keyed by the
# last profile missed on every other profile) nor queue behind one global build lock.
_fleet_cache = {}
_fleet_guard = threading.Lock()  # protects the dict only; never held while building


def _fleet_entry(profile):
    with _fleet_guard:
        return _fleet_cache.setdefault(profile, dict(at=None, value=None, lock=threading.Lock(), gen=0))


# The gateway section is machine-wide (board replicas, registry, kanban-home cap: no profile input),
# so it has ONE entry and one single-flight lock shared by every profile route. Per-profile entries
# rebuilt it ten times per Desktop poll burst (a 15 s poll never hits a 5 s cache), concurrently:
# 65 ms alone became 1.3-2.4 s of GIL convoy for all ten polls at once.
_gateway_cache = dict(at=None, value=None, lock=threading.Lock(), gen=0)


def _fleet_invalidate():
    # ``gen`` drops the result of a rebuild already running: it may have read the state before the change.
    with _fleet_guard:
        for entry in list(_fleet_cache.values()) + [_gateway_cache]:
            entry.update(at=None, value=None, gen=entry.get('gen', 0) + 1)


def _section(build):
    try:
        return build()
    except (RuntimeError, OSError, RuntimeError, ImportError, ValueError, KeyError) as exc:
        return dict(state='unavailable', reason=type(exc).__name__, machines=[])


_rebuild_local = threading.local()  # set inside a background rebuild: nested sections build fresh, inline
_rebuilds = set()  # running background rebuild threads (tests join them)
_rebuilds_guard = threading.Lock()


def _store(entry, gen, value):
    import time
    with _fleet_guard:
        if entry.get('gen', 0) == gen:  # not invalidated while building
            entry.update(at=time.monotonic(), value=value)


def _rebuild_in_background(entry, build, gen):
    """Runs with ``entry['lock']`` already held by the poll that started it; releases it when done.

    The build runs in a copy of the poll's context: the profile home is a context-local override
    (hermes_constants), and a bare thread would build (and owner-check) the CI section as the process home.
    """
    import contextvars
    ctx = contextvars.copy_context()

    def run():
        _rebuild_local.active = True
        try:
            _store(entry, gen, build())
        except Exception:  # noqa: BLE001 -- keep serving the previous value; the next poll retries
            import logging
            logging.getLogger(__name__).warning('runners fleet: background rebuild failed', exc_info=True)
        finally:
            entry['lock'].release()
            with _rebuilds_guard:
                _rebuilds.discard(threading.current_thread())
    thread = threading.Thread(target=ctx.run, args=(run,), name='runners-fleet-rebuild', daemon=True)
    with _rebuilds_guard:
        _rebuilds.add(thread)
    try:
        thread.start()
    except BaseException:
        with _rebuilds_guard:
            _rebuilds.discard(thread)
        entry['lock'].release()
        raise


def _join_rebuilds(timeout=None):
    with _rebuilds_guard:
        threads = list(_rebuilds)
    for t in threads:
        t.join(timeout)


def _gateway_unavailable(value):
    """Recognize a negative gateway section and the profile envelope containing it."""
    return (isinstance(value, dict) and
            (value.get('state') == 'unavailable' or
             isinstance(value.get('gateways'), dict) and
             value['gateways'].get('state') == 'unavailable'))


def _cached(entry, build):
    """``entry``'s value while younger than FLEET_CACHE_S; else one build at a time (single-flight).

    Stale-while-revalidate: an expired value younger than FLEET_STALE_MAX_S is returned at once and the
    rebuild runs on a background thread (one per entry). The Desktop polls every ~15 s with a 5 s budget, so
    almost every poll is the one that finds the entry expired; building inline put the whole build (a Board
    ``GET /v2/machines`` registry refresh with a 30 s HTTP timeout, CPU stretched by /api/sessions bursts)
    on that poll: hub 2026-11-03 00:01:42Z took 11.2 s with the worker in the registry fetch, and Desktop
    timed out at 5 s (also 00:32:58Z, 02:56:23Z). Concurrent pollers likewise get the previous value instead of
    parking AnyIO workers on the lock (t_01a18b4b710b722e). A cold entry (first poll, after
    ``_fleet_invalidate``) or one past FLEET_STALE_MAX_S still waits, so a create is read back; a rebuild
    that was running across an invalidation does not store its value (``gen``).
    Gateway-unavailable sections and envelopes keep only the ordinary five-second
    negative TTL; after it they refresh inline. Applying healthy-data SWR to
    errors made a completed upstream restart look unavailable for another poll.
    """
    import time
    at, value = entry['at'], entry['value']
    age = None if value is None or at is None else time.monotonic() - at
    if age is not None and age < FLEET_CACHE_S:
        return value
    lock = entry['lock']
    if (age is not None and age < FLEET_STALE_MAX_S and not _gateway_unavailable(value)
            and not getattr(_rebuild_local, 'active', False)):
        if lock.acquire(blocking=False):
            _rebuild_in_background(entry, build, entry.get('gen', 0))
        return value
    lock.acquire()
    try:
        at, value = entry['at'], entry['value']
        if value is not None and at is not None and time.monotonic() - at < FLEET_CACHE_S:
            return value
        gen = entry.get('gen', 0)
        value = build()
        _store(entry, gen, value)
        return value
    finally:
        lock.release()


def _shared_gateway_section():
    return _cached(_gateway_cache, lambda: _section(_gateway_section))


def _run_workers(args, timeout=45):
    """Run the scaler CLI once: (returncode, stdout). Missing CLI -> 404, timeout/OS error -> 503."""
    import os
    import shutil
    import subprocess
    command = shutil.which('hermes-workers')
    if command is None:
        local = Path.home() / '.local/bin/hermes-workers'
        command = str(local) if local.is_file() else None
    if command is None:
        raise HTTPException(404, 'scaler_unsupported')
    # The CLI is a separate program on its own interpreter (#!/usr/bin/python3). This server's
    # PYTHON* settings (the launcher's PYTHONPATH to its 3.14 site-packages) break the CLI's AWS
    # imports there: status then answers asg=null and the limits read fails closed with 503.
    env = {key: value for key, value in os.environ.items() if not key.startswith('PYTHON')}
    try:
        result = subprocess.run([command, *args, '--json'], capture_output=True,
                                text=True, timeout=timeout, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise HTTPException(503, 'scaler_unavailable') from None
    return result.returncode, result.stdout


def _workers_command(args, *, caps=False):
    """The scaler CLI owns host detection, locking, validation and all writes."""
    import json
    from types import SimpleNamespace
    returncode, stdout = _run_workers(args)
    result = SimpleNamespace(returncode=returncode, stdout=stdout)
    if result.returncode == 3:
        raise HTTPException(404, 'scaler_unsupported')
    try:
        body = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise HTTPException(503, 'invalid_scaler_response') from None
    if not isinstance(body, dict):
        raise HTTPException(503, 'invalid_scaler_response')
    if caps and result.returncode == 2 and body.get('ok') is False:
        if body.get('contract_version') == 1:
            _caps_response(body, mutation=True, ok=False)
            errors = [row['error'] for row in body['slots'] if row.get('error')]
            if errors:
                raise HTTPException(400, '; '.join(errors))
        if isinstance(body.get('error'), str):
            raise HTTPException(400, body['error'])
    if result.returncode == 2 and body.get('ok') is False and isinstance(body.get('error'), str):
        raise HTTPException(400, body['error'])
    if result.returncode != 0:
        raise HTTPException(503, 'scaler_unavailable')
    return body


SCALER_MAX_WORKERS = 10


def _limits_response(body):
    values = {key: body.get(key) for key in ('min', 'max', 'active')}
    asg = body.get('asg')
    asg_max = body.get('asg_max') if 'asg_max' in body else (asg.get('max') if isinstance(asg, dict) else None)
    if (not all(type(v) is int for v in values.values())
            or not 0 <= values['min'] <= values['max'] <= SCALER_MAX_WORKERS
            or not 0 <= values['active'] <= SCALER_MAX_WORKERS
            or type(asg_max) is not int or not 0 <= asg_max <= SCALER_MAX_WORKERS):
        raise HTTPException(503, 'invalid_scaler_response')
    return dict(contract_version=1, ok=True, **values, asg_max=asg_max)


def _cap(value):
    return type(value) is int and 1 <= value <= 32


def _cap_slot(value):
    import re
    return isinstance(value, str) and re.fullmatch(r'worker-a[1-9][0-9]*', value) is not None


def _caps_response(body, *, mutation=False, ok=True):
    default = body.get('default') if mutation else body.get('cap_default')
    rows = body.get('slots')
    if (not _cap(default) or not isinstance(rows, list)
            or (mutation and (type(body.get('contract_version')) is not int
                or body['contract_version'] != 1 or body.get('ok') is not ok))):
        raise HTTPException(503, 'invalid_scaler_response')
    seen, slots, overrides = set(), [], {}
    for row in rows:
        if (not isinstance(row, dict) or not _cap_slot(row.get('slot'))
                or row['slot'] in seen or not _cap(row.get('cap'))
                or type(row.get('override')) is not bool
                or (not row['override'] and row['cap'] != default)
                or (mutation and (type(row.get('applied')) is not bool or 'error' not in row
                    or (row['error'] is not None and not isinstance(row['error'], str))))):
            raise HTTPException(503, 'invalid_scaler_response')
        seen.add(row['slot'])
        if (row.get('delivery') not in ('delivered', 'pending', 'failed', 'not_live')
                or (row.get('adopted') is not None and type(row['adopted']) is not bool)
                or 'adopted' not in row or 'error' not in row
                or (row['error'] is not None and not isinstance(row['error'], str))):
            raise HTTPException(503, 'invalid_scaler_response')
        slots.append({key: row[key] for key in ('slot', 'cap', 'override', 'delivery', 'adopted', 'error')})
        if row['override']:
            overrides[row['slot']] = row['cap']
    if mutation:
        if not isinstance(body.get('overrides'), dict) or not all(
                _cap_slot(key) and _cap(value) for key, value in body['overrides'].items()):
            raise HTTPException(503, 'invalid_scaler_response')
        for row in rows:
            if ((row['override'] and body['overrides'].get(row['slot']) != row['cap'])
                    or (not row['override'] and row['slot'] in body['overrides'])):
                raise HTTPException(503, 'invalid_scaler_response')
        return body
    return dict(contract_version=1, ok=True, default=default, overrides=overrides, slots=slots)


CAPS_APPLY_TIMEOUT_S = 600
_caps_job_lock = threading.Lock()
_caps_save_lock = threading.Lock()
_caps_job: dict = {'thread': None, 'generation': 0, 'running': False}
_caps_stopping = False
_caps_active_saves = 0


async def _drain_caps_job():
    """Close admission and drain saves plus delivery before router replacement, even on cancellation."""
    import asyncio
    global _caps_stopping
    with _caps_job_lock:
        _caps_stopping = True
    cancelled = None
    while True:
        with _caps_job_lock:
            thread = _caps_job['thread']
            active = _caps_active_saves or (thread is not None and thread.is_alive())
        if not active:
            break
        try:
            await asyncio.sleep(.05)
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled


def _caps_run_job():
    """One delivery at a time; newer saves coalesce to current desire, never stale argv or retry.

    The generation is an explicit-save signal, not a retry queue. Each attempt reads the CLI's
    current desired config. A failed attempt ends unless another successful save requested delivery.
    """
    while True:
        with _caps_job_lock:
            generation = _caps_job['generation']
        try:
            _run_workers(['cap', '--deliver'], timeout=CAPS_APPLY_TIMEOUT_S)
        except Exception:
            # Status owns per-slot outcomes. Delivery must never turn a successful save into an error.
            logging.getLogger(__name__).warning('Slot delivery unavailable; no automatic retry', exc_info=True)
        with _caps_job_lock:
            if generation == _caps_job['generation']:
                _caps_job['running'] = False
                return


@router.get('/scaler/caps')
def scaler_caps():
    return _caps_response(_workers_command(['status'], caps=True))


@router.post('/scaler/caps')
def set_scaler_caps(payload: dict):
    """Save/read back synchronously; deliver latest desired config independently of the HTTP request."""
    global _caps_active_saves
    keys = set(payload)
    if keys == {'all'} and _cap(payload['all']):
        args = ['--all', str(payload['all'])]
    elif keys == {'slot', 'cap'} and _cap_slot(payload['slot']) and _cap(payload['cap']):
        args = ['--slot', payload['slot'], str(payload['cap'])]
    elif keys == {'slot', 'clear'} and _cap_slot(payload['slot']) and payload['clear'] is True:
        args = ['--slot', payload['slot'], '--clear']
    else:
        raise HTTPException(400, 'expected all:1..32, slot/cap:1..32 or slot/clear:true')
    with _caps_job_lock:
        if _caps_stopping:
            raise HTTPException(503, 'scaler router is shutting down')
        _caps_active_saves += 1
    try:
        # Serialize only short saves, never guest I/O. Each POST returns its own saved envelope.
        with _caps_save_lock:
            saved = _caps_response(_workers_command(['cap', *args, '--no-deliver'], caps=True), mutation=True)
            with _caps_job_lock:
                _caps_job['generation'] += 1
                if not _caps_job['running']:
                    thread = threading.Thread(target=_caps_run_job, name='runners-caps-delivery', daemon=True)
                    _caps_job.update(thread=thread, running=True)
                    try:
                        thread.start()
                    except Exception:
                        _caps_job.update(thread=None, running=False)
                        logging.getLogger(__name__).warning('Slot delivery could not start; save retained', exc_info=True)
            return saved
    finally:
        with _caps_job_lock:
            _caps_active_saves -= 1


@router.get('/scaler/limits')
def scaler_limits():
    return _limits_response(_workers_command(['status']))


@router.post('/scaler/limits')
def set_scaler_limits(payload: dict):
    if (set(payload) != {'min', 'max'}
            or type(payload['min']) is not int or type(payload['max']) is not int
            or not 0 <= payload['min'] <= payload['max'] <= SCALER_MAX_WORKERS):
        raise HTTPException(400, f'limits must be integers with 0 <= min <= max <= {SCALER_MAX_WORKERS}')
    body = _workers_command(['scale', '--min', str(payload['min']), '--max', str(payload['max'])])
    if body.get('ok') is not True:
        raise HTTPException(503, 'invalid_scaler_response')
    return _limits_response(body)


@router.get('/fleet')
def fleet_view():
    """Machines and slots: gateway workers (Board registry + leases) and CI workers (collector).

    One build per FLEET_CACHE_S per profile, single-flight per profile (a poll arriving during a rebuild gets
    the previous value, see ``_cached``); the machine-wide gateway
    section inside it is built once per FLEET_CACHE_S for all profiles (_shared_gateway_section), so
    a poll burst over every profile costs one registry/replica read plus one CI projection each.
    """
    profile = active_profile()
    fleet_pusher().note()
    body = _cached(_fleet_entry(profile), lambda: _build_fleet(profile))
    # ``hash`` is what this process's pushes call the same fleet: a heartbeat with it confirms this answer is current.
    return {**body, 'feed': FEED_ID, 'hash': fleet_digest(_json_safe(body))}


def _build_fleet(profile):
    sections = dict(gateways=_shared_gateway_section(), ci=_section(_ci_section))
    from datetime import datetime, timezone
    return dict(contract_version=1, profile=profile,
                generated_at=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'), **sections)


@router.get('/runners/{runner_id}')
def inspect(runner_id: str, request: Request, history_limit: int = 100):
    return invoke('inspect', runner_id, history_limit, principal=optional_principal(request))


@router.post('/refresh')
def refresh(payload: dict):
    return invoke('refresh', payload)


def repair_principal(request):
    # Match core _transport_auth_user_id exactly. Loopback/service tokens are
    # not login identities, even when they authorize inventory reads.
    session = getattr(request.state, 'session', None)
    provider, user = getattr(session, 'provider', None), getattr(session, 'user_id', None)
    if not all(isinstance(v, str) and v.strip() for v in (provider, user)):
        raise HTTPException(403, 'authenticated_principal_required')
    return f'{provider.strip()}:{user.strip()}'


def optional_principal(request):
    if request is None:
        return None
    try:
        return repair_principal(request)
    except HTTPException:
        return None


def repair_domain(backend):
    _backend()
    from hermes_runners_backend.repairs import domain_for
    return domain_for(backend)


def repair_invoke(request, operation, payload):
    principal = repair_principal(request)
    # Product retirement: refuse before opening the domain or reserving a host.
    # Old Desktop clients cannot turn a failed start into a stranded reservation.
    if operation == 'reserve':
        raise HTTPException(410, 'repair_sessions_retired')
    try:
        backend = service()
        if backend.config['owner_profile'] != active_profile():
            raise HTTPException(403, 'owner_profile_mismatch')
        domain = repair_domain(backend)
        if operation == 'list':
            return dict(meta=backend.inventory()['meta'], data=domain.list(principal=principal))
        elif operation == 'reconcile':
            repair = domain.reconcile(payload, principal=principal)
            repair = domain.reconcile_verification(payload, principal=principal)
        elif operation == 'maintenance_revision':
            domain._check(principal)
            return dict(meta=backend.inventory()['meta'], data=dict(revision=domain.maintenance_revision()))
        elif operation == 'verify':
            return domain.verify(payload, principal=principal)
        elif operation == 'maintenance':
            return dict(meta=backend.inventory()['meta'], data=domain.maintenance(payload))
        else:
            raise ValueError('unsupported_operation')
        return dict(meta=backend.inventory()['meta'], data=dict(
            repair=repair, owner_route=None, route_status='unresolved'))
    except HTTPException:
        raise
    except PermissionError:
        raise HTTPException(403, 'repair_access_denied') from None
    except KeyError:
        raise HTTPException(404, 'not_found') from None
    except ValueError:
        raise HTTPException(409, 'invalid_or_conflicting_request') from None
    except (RuntimeError, OSError, RuntimeError, ImportError, NotImplementedError):
        raise HTTPException(503, 'repair_runtime_unavailable') from None


@router.get('/repairs')
def repair_list(request: Request):
    return repair_invoke(request, 'list', None)


@router.post('/repairs', status_code=202)
def repair_create(request: Request, payload: dict):
    return repair_invoke(request, 'reserve', payload)


@router.get('/repairs/{repair_id}')
def repair_lookup(request: Request, repair_id: str):
    return repair_invoke(request, 'reconcile', repair_id)


@router.post('/repairs/{repair_id}/verify', status_code=202)
def repair_verify(request: Request, repair_id: str, payload: dict):
    if 'repair_id' in payload:
        raise HTTPException(400, 'path_identity_only')
    return repair_invoke(request, 'verify', dict(payload, repair_id=repair_id))


@router.post('/maintenance')
def maintenance(request: Request, payload: dict):
    return repair_invoke(request, 'maintenance', payload)


@router.get('/maintenance')
def maintenance_version(request: Request):
    # Separate overlay CAS revision; do not mutate owner/config identity and
    # invalidate existing repair associations whenever maintenance changes.
    return repair_invoke(request, 'maintenance_revision', None)


# ---------------------------------------------------------------- dispatch (phase G)

def jobs_domain(backend):
    _backend()
    from hermes_constants import get_hermes_home
    from hermes_runners_backend.jobs import domain_for
    return domain_for(backend, Path(get_hermes_home()).resolve())


def _start_background(fn):
    threading.Thread(target=fn, name='runners-job-reconcile', daemon=True).start()


def _job_error(exc):
    # Matched by contract shape: the module may be loaded under the disk or package name.
    return type(exc).__name__ == 'JobError' and callable(getattr(exc, 'error', None))


def jobs_invoke(operation, *args, request=None, **kwargs):
    try:
        backend = service()
        if backend.config['owner_profile'] != active_profile():
            raise HTTPException(403, 'owner_profile_mismatch')
        domain = jobs_domain(backend)
        if operation == 'submit':
            # Dispatch needs an authenticated login principal; canary mode is never reachable here.
            return domain.submit(*args, principal=repair_principal(request))
        if operation == 'get':
            return domain.get(*args, background=_start_background)
        return domain.workflows()
    except HTTPException:
        raise
    except Exception as exc:
        if _job_error(exc):
            headers = {'Retry-After': str(exc.retry_after)} if exc.retry_after else None
            raise HTTPException(exc.status, exc.error(), headers=headers) from None
        if isinstance(exc, (ValueError, KeyError)):
            raise HTTPException(422, dict(code='invalid_request', retryable=False, reason_code='invalid_request')) from None
        if isinstance(exc, (RuntimeError, OSError, RuntimeError, ImportError)):
            raise HTTPException(503, 'unavailable') from None
        raise


@router.get('/workflows')
def workflows():
    return jobs_invoke('workflows')


@router.post('/jobs', status_code=202)
def job_submit(request: Request, payload: dict):
    return jobs_invoke('submit', payload, request=request)


@router.get('/jobs/{job_id}')
def job_lookup(job_id: str):
    return jobs_invoke('get', job_id)


# ── push: the launch profile's fleet, when it changes ──────────────────────────────────────────────────────────────
import hashlib  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import time as _time  # noqa: E402
import uuid  # noqa: E402

FEED_ID = f'{socket.gethostname()}:{os.getpid()}'
FLEET_INTEREST_S = 300.0   # no GET /v1/fleet for 5 min: no checks, no pushes
FLEET_CHECK_S = 15.0       # the Desktop's old poll cadence, now once per process instead of per window and route
FLEET_HEARTBEAT_S = 60.0   # with nothing changed, clients still hear from us this often (their trust lasts 2 min)
FLEET_PUSH_MAX_BYTES = 256 * 1024
# Fields that move with the clock, not with the fleet: a rebuild stamps them anew (fleet.py ``with_worker_events``
# ``events_since = now - 24 h``, ``generated_at``). Left in the digest, every 15 s check would push the whole fleet.
_VOLATILE = frozenset(('generated_at', 'events_since'))
# Also left out of the *change* digest (they move every ~30 s as machines report): last_seen, load and CI
# observation times. They still reach clients: a fleet whose full digest moved is sent in place of the heartbeat
# (at most every FLEET_HEARTBEAT_S), so load bars are at most ~60-80 s old (heartbeat + one check) without a push
# every check. NOTE: ``_without`` drops these keys at ANY depth, by name: a future field that carries real state
# under one of these names would reach clients only with that once-a-minute refresh (up to ~75 s late), not at once.
# Name real state differently, or narrow this to paths.
_REPORTED = frozenset(('last_seen', 'load', 'observed_at'))
_push_log = logging.getLogger('hermes.plugins.runners')


def _json_safe(v):
    if isinstance(v, float):
        return v if v == v and v not in (float('inf'), float('-inf')) else None
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_json_safe(x) for x in v]
    return str(v)


def _without(v, keys):
    """``v`` without any dict key in ``keys``, at every depth (matched by name only, see _REPORTED)."""
    if isinstance(v, dict):
        return {k: _without(x, keys) for k, x in v.items() if k not in keys}
    if isinstance(v, list):
        return [_without(x, keys) for x in v]
    return v


def fleet_digest(fleet, ignore=_VOLATILE):
    """One fleet's identity, ignoring fields that only say when it was built (at any depth)."""
    return hashlib.sha1(json.dumps(_without(fleet, ignore), sort_keys=True, default=str).encode()).hexdigest()


def fleet_change_digest(fleet):
    """What makes a push worth sending at once: the fleet without build times and machine report times."""
    return fleet_digest(fleet, _VOLATILE | _REPORTED)


class FleetPusher:
    """``build()`` -> (profile, fleet body); ``emit(payload)`` delivers one push. Tests drive ``step()``."""

    def __init__(self, emit, build, clock=_time.monotonic, wall=_time.time):
        self.emit, self.build, self.clock, self.wall = emit, build, clock, wall
        self.epoch = uuid.uuid4().hex[:12]
        self.seq = itertools.count(1)
        self.lock = threading.Lock()
        self.interest_at = float('-inf')
        self.last_hash = None     # full digest of the fleet clients last got (heartbeats name it)
        self.last_change = None   # its change digest
        self.last_push = float('-inf')
        self.stopped = threading.Event()
        self.thread = None

    @staticmethod
    def can_push():
        return 'tui_gateway.server' in sys.modules  # only the serving process has windows to push to

    def note(self):
        with self.lock:
            self.interest_at = self.clock()
            if (not self.stopped.is_set() and self.can_push()
                    and (self.thread is None or not self.thread.is_alive())):
                self.thread = threading.Thread(target=self.run, name='runners-fleet-push', daemon=True)
                self.thread.start()

    def interested(self):
        return self.clock() - self.interest_at < FLEET_INTEREST_S

    def step(self):
        """One check: push the fleet when it changed, a heartbeat when one is due. Returns what was pushed or None."""
        if not self.interested():
            return None
        profile, fleet = self.build()
        fleet = _json_safe(fleet)
        digest, change = fleet_digest(fleet), fleet_change_digest(fleet)
        now = self.clock()
        due = now - self.last_push >= FLEET_HEARTBEAT_S
        base = dict(feed=FEED_ID, epoch=self.epoch, at=self.wall(), profile=profile, hash=digest)
        if change != self.last_change or (due and digest != self.last_hash):
            body = dict(base, seq=next(self.seq), fleet=fleet)
            if len(json.dumps(body)) > FLEET_PUSH_MAX_BYTES:
                body = dict(base, seq=body['seq'], fleet=None, changed=True)
        elif due:
            body = dict(base, seq=next(self.seq), heartbeat=True)
        else:
            return None
        self.emit(body)
        self.last_hash, self.last_change, self.last_push = digest, change, now
        return body

    def run(self):
        while not self.stopped.is_set():
            with self.lock:
                if not self.interested():
                    self.thread = None
                    return
            started = self.clock()
            try:
                self.step()
            except Exception:  # noqa: BLE001 -- no transport or a broken build: try again next check
                _push_log.debug('runners fleet push failed', exc_info=True)
            self.stopped.wait(max(1.0, FLEET_CHECK_S - (self.clock() - started)))

    def stop(self):
        self.stopped.set()


_fleet_pusher = {}
_fleet_pusher_lock = threading.Lock()


def _emit_fleet(body):
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event('runners', 'fleet', body)


def _launch_fleet():
    profile = active_profile()  # the push thread has no request scope: this process's own profile
    return profile, _cached(_fleet_entry(profile), lambda: _build_fleet(profile))


def fleet_pusher():
    with _fleet_pusher_lock:
        p = _fleet_pusher.get('p')
        if p is None or p.stopped.is_set():
            p = _fleet_pusher['p'] = FleetPusher(_emit_fleet, _launch_fleet)
        return p


def stop_fleet_pusher():
    with _fleet_pusher_lock:
        p = _fleet_pusher.pop('p', None)
    if p is not None:
        p.stop()
