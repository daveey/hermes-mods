"""Minute collector, singleton advisory flock and explicit shutdown ownership."""
import fcntl
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time

from . import collectors, github
from .registry import registry
from .store import Store, StoreUnavailable, open_store

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_worker = None


_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})


def _aurora_enabled(flag):
    if os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in _TRUTHY:
        return True
    return os.environ.get(flag, '').strip().lower() in _TRUTHY


def _aurora_cp_url():
    raw = (os.environ.get('HERMES_AURORA_CP_URL') or os.environ.get('HERMES_CONTROL_PLANE_URL') or '').strip()
    return (raw or 'http://127.0.0.1:8780').rstrip('/')


def _aurora_cp_token():
    return (
        os.environ.get('HERMES_AURORA_CP_TOKEN', '').strip()
        or os.environ.get('HERMES_CP_API_TOKEN', '').strip()
        or os.environ.get('HERMES_CONTROL_PLANE_TOKEN', '').strip()
        or None
    )


def home():
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except ImportError:
        return Path(os.environ.get('HERMES_HOME', str(Path.home() / '.hermes')))


def cycle(root, store=None, now=None, include_github=True):
    root = Path(root)
    now = time.time() if now is None else now
    store = store or open_store(root)
    aurora_primary = os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in _TRUTHY
    definitions = registry(root)
    for d in definitions:
        key = 'measured_since:' + d['id']
        if store.meta_get(key) is None:
            store.meta_set(key, now)
    config_path = root/'latency/sources.json'
    config = json.loads(config_path.read_text()) if config_path.exists() else {}
    host = socket.gethostname()
    gateway = config.get('gateway', host)
    # No home/path-derived navigation owners: deployments opt in explicitly.
    profile = config.get('profile')
    errors, counts = {}, {}

    def collect(name, fn):
        try:
            counts[name] = fn()
        except Exception as error:
            # Never persist bodies, queries, credentials or source exceptions.
            errors[name] = type(error).__name__
            _log.warning('latency source %s failed (%s)', name, type(error).__name__)
    since = now-30*86400
    selected = [d for d in definitions if d['source'] == 'state']
    state_path = root/'state.db'
    if not aurora_primary and state_path.exists() and selected:
        collect('state', lambda: collectors.collect_state(state_path, store, selected, since, now, host, config.get('gateway', 'unknown'), profile))
    if selected and _aurora_enabled('HERMES_AURORA_SESSIONS'):
        cp_url, cp_token = _aurora_cp_url(), _aurora_cp_token()
        shared_state_src = ('state:' + str(state_path.resolve())) if state_path.exists() else None
        collect('aurora_state', lambda: collectors.collect_aurora_state(
            cp_url, cp_token, store, selected, since, now, host, config.get('gateway', 'unknown'), profile,
            source_id=shared_state_src))
    boards = config.get('boards')
    if boards is None:
        boards = [root/'kanban.db']
    paths = {}
    for entry in boards:
        settings = entry if isinstance(entry, dict) else {'path': entry}
        path = Path(settings['path']).expanduser().resolve()
        if path.exists():
            paths.setdefault(path, settings)
    selected_board = [d for d in definitions if d['source'] == 'kanban']
    from . import decisions
    selected_decisions = decisions.definitions_for(definitions)
    for i, (path, settings) in enumerate(sorted(paths.items())):
        # Arbitrary external databases do not inherit this home's ownership.
        local = path == (root/'kanban.db').resolve()
        owner_gateway = settings.get('gateway', config.get('gateway', 'unknown') if local else 'unknown')
        owner_profile = settings.get('profile', profile if local else None)
        board = settings.get('board')
        if not aurora_primary:
            collect('kanban.'+str(i), lambda p=path, g=owner_gateway, pr=owner_profile, b=board:
                    collectors.collect_board(p, store, selected_board, since, now, host, g, pr, b))
        decision_board = board or ('default' if local else None)
        if not aurora_primary and selected_decisions and decision_board:
            collect('decisions.'+str(i), lambda p=path, g=owner_gateway, pr=owner_profile, b=decision_board:
                    decisions.collect(decisions.actions_path(root), p, b, store,
                                      selected_decisions, now, host, g, pr))
    if selected_board and _aurora_enabled('HERMES_AURORA_KANBAN'):
        cp_url, cp_token = _aurora_cp_url(), _aurora_cp_token()
        local_kanban = (root/'kanban.db').resolve()
        has_local_kanban = not aurora_primary and local_kanban in paths
        collect('aurora_kanban', lambda: collectors.collect_aurora_board(
            cp_url, cp_token, store, selected_board, since, now, host,
            config.get('gateway', 'unknown'), profile, 'default',
            source_id=('kanban:' + str(local_kanban)) if (has_local_kanban or local_kanban.exists()) else None,
            use_reconcile=not has_local_kanban))
    selected_journal = [d for d in definitions if d['source'] in ('request-stages', 'desktop') or d['kind'] == 'span']
    # Turn points are internal trace telemetry, not opt-in registry metrics.
    # Native gateways journal them even when no request-stage watch is defined.
    paths = [*root.glob('cache/latency/spans-*.jsonl'),
             *root.glob('logs/request-stages-*.jsonl*')]
    collect('journals', lambda: collectors.collect_journals(paths, store, selected_journal, now, host, gateway))
    if include_github and config.get('github'):
        collect('github', lambda: github.collect_github(root, store, definitions, config['github'], since, now, host, gateway))
    # Export failure must not prevent pruning or last_cycle bookkeeping.
    try:
        from .exporter import export_metrics, export_canonical
        export_metrics(store=store)
        export_canonical(store, now)
    except Exception:
        pass
    store.prune(now)
    result = dict(at=now, counts=counts, errors=errors)
    store.meta_set('last_cycle', result)
    return result


class Worker:
    lock_retry_seconds = 60
    def __init__(self, root):
        self.root = Path(root)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name='latency-collector', daemon=True)

    def run(self):
        folder = self.root/'cache/latency'
        folder.mkdir(parents=True, exist_ok=True)
        with (folder/'collector.lock').open('a+') as lock:
            while not self.stop_event.is_set():
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.stop_event.wait(self.lock_retry_seconds)
            else:
                return
            last_github = float('-inf')
            last_failure_key = None
            while not self.stop_event.is_set():
                try:
                    store = open_store(self.root)
                    due = time.monotonic()-last_github >= 600
                    if due:
                        # Bound failed attempts too; a source error must not
                        # turn the ten-minute remote scan into a minute loop.
                        last_github = time.monotonic()
                    result = cycle(self.root, store, include_github=due)
                    if last_failure_key is not None:
                        _log.info('latency collector recovered')
                        last_failure_key = None
                except Exception as exc:
                    if isinstance(exc, StoreUnavailable) and exc.reason == 'missing_driver':
                        reason = 'missing_driver'
                    elif isinstance(exc, ImportError):
                        reason = 'missing_driver'
                    else:
                        reason = None
                    failure_key = (type(exc).__name__, reason)
                    if failure_key != last_failure_key:
                        if reason == 'missing_driver':
                            _log.warning(
                                'latency collector disabled: psycopg is not installed in this Python environment; '
                                'retrying in 60s (further identical failures suppressed)'
                            )
                        else:
                            _log.warning(
                                'latency collector cycle failed; retrying in 60s '
                                '(further identical failures suppressed)'
                            )
                        last_failure_key = failure_key
                    else:
                        _log.debug(
                            'latency collector cycle still failing (%s); retrying in 60s',
                            reason or type(exc).__name__,
                        )
                self.stop_event.wait(60)

    def stop(self):
        self.stop_event.set()
        if self.thread is not threading.current_thread():
            self.thread.join(timeout=3)


def eligible_process():
    return bool({'serve', 'gateway', 'dashboard'} & set(sys.argv)) or 'tui_gateway.server' in sys.modules


def start(root=None):
    global _worker
    with _lock:
        if _worker is None or not _worker.thread.is_alive():
            _worker = Worker(root or home())
            _worker.thread.start()


def stop():
    global _worker
    with _lock:
        worker, _worker = _worker, None
    if worker:
        worker.stop()
