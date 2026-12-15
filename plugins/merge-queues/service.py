"""The collector loop (one per Hermes root, picked by a file lock) and the GET /v1/status view.

``Service.ensure()`` starts the loop in this process when the plugin is configured; it never starts one when
``merge-queues.yaml`` (or ``config.yaml#merge_queues``) is absent. The loop holds
``<home>/merge-queues/collector.lock``; other processes only read the store. A refresh request from any process is a
store meta key the loop checks every few seconds (one GitHub poll, at most every ``REFRESH_MIN_S``).
"""
from __future__ import annotations

import json
import logging
import os
import socket
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("mods_db_errors.py")
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    if _storage_spec is None or _storage_spec.loader is None:
        raise ImportError("cannot load database error types")
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

try:
    from . import config as config_mod
    from .collector import Collector, next_interval
    from .github import GitHub, GitHubError
    from .bottlenecks import pool_short
    from .store import RANGES, Store
except ImportError:  # pragma: no cover
    import config as config_mod  # type: ignore
    from collector import Collector, next_interval  # type: ignore
    from github import GitHub, GitHubError  # type: ignore
    from bottlenecks import pool_short  # type: ignore
    from store import RANGES, Store  # type: ignore

log = logging.getLogger('hermes.plugins.merge_queues')
CONTRACT_VERSION = 1
FEED_ID = f'{socket.gethostname()}:{os.getpid()}'
REFRESH_MIN_S = 15
WAKE_SLICE_S = 3
LOCK_RETRY_S = 60
STALE_AFTER_S = 120
ERROR_BACKOFF_MAX_S = 600
SEVERITY_ORDER = {'blocked': 0, 'queued': 1, 'active': 2, 'idle': 3, 'error': 4}
PLUGIN_DIR = Path(__file__).resolve().parent
WATCHED_MODULES = (
    'service.py',
    'store.py',
    'pg_bridge.py',
    'collector.py',
    'train_backlog.py',
    'config.py',
    'bottlenecks.py',
    'github.py',
)


def _code_fingerprint(plugin_dir: Optional[Path] = None) -> tuple:
    base = plugin_dir if plugin_dir is not None else PLUGIN_DIR
    sig = []
    for name in WATCHED_MODULES:
        try:
            st = (base / name).stat()
            sig.append((name, st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            sig.append((name, None, None, None))
    return tuple(sig)


class Service:
    def __init__(self, home: Optional[Path] = None, *, github_factory=GitHub, clock=time.time):
        self.home = Path(home or config_mod.hermes_home())
        self.dir = self.home / 'merge-queues'
        self.clock = clock
        self.github_factory = github_factory
        self._cfg: config_mod.Config = config_mod.Config()
        self._cfg_sig = None
        self._cfg_error: Optional[str] = None
        self._store: Optional[Store] = None
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lockfile = None
        self._code_fp: tuple = _code_fingerprint()
        self._stale_code = False
        self.collecting = False
        self.interval_s: Optional[int] = None
        self.collector: Optional[Collector] = None

    # -- config / store --------------------------------------------------------------------------------------
    def config(self):
        sig = config_mod.signature(self.home)
        with self._lock:
            if sig != self._cfg_sig:
                self._cfg_sig = sig
                try:
                    self._cfg, self._cfg_error = config_mod.load(self.home), None
                except config_mod.ConfigError as e:
                    self._cfg, self._cfg_error = config_mod.Config(), str(e)[:200]
            return self._cfg

    @property
    def config_error(self):
        return self._cfg_error

    def store(self) -> Store:
        with self._lock:
            if self._store is None:
                self._store = Store(self.dir / 'history.sqlite', clock=self.clock)
            return self._store

    # -- collector loop --------------------------------------------------------------------------------------
    def ensure(self) -> bool:
        """Start the loop thread in this process if configured. True when a loop runs here."""
        if not self.config().configured:
            return False
        with self._lock:
            if self._stale_code or self._code_changed():
                self._stale_code = True
                return False
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='merge-queues-collector', daemon=True)
            self._thread.start()
            return True

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _code_changed(self) -> bool:
        return self._code_fp is not None and _code_fingerprint() != self._code_fp

    def _acquire(self) -> bool:
        import fcntl
        self.dir.mkdir(parents=True, exist_ok=True)
        f = open(self.dir / 'collector.lock', 'a+')
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        f.seek(0)
        f.truncate()
        f.write(FEED_ID)
        f.flush()
        self._lockfile = f
        return True

    def _release(self):
        f, self._lockfile = self._lockfile, None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass

    def _run(self):
        try:
            while not self._stop.is_set():
                if not self.config().configured:
                    return  # unconfigured: no polling at all
                if self._code_changed():
                    self._stale_code = True
                    log.info('merge-queues plugin code changed on disk; refusing to acquire collector.lock')
                    return
                if self._acquire():
                    break
                self._stop.wait(LOCK_RETRY_S)  # another process on this root collects
            if self._stop.is_set():
                return
            self.collecting = True
            self.collector = Collector(self.github_factory())
            failures = 0
            while not self._stop.is_set():
                if self._code_changed():
                    self._stale_code = True
                    log.info('merge-queues plugin code changed on disk; releasing collector.lock to yield')
                    return
                cfg = self.config()
                if not cfg.configured:
                    return
                active = False
                try:
                    active = self.poll_once(cfg)
                    failures = 0
                except Exception as e:  # noqa: BLE001 -- keep the loop; record why the data is stale
                    failures += 1
                    try:
                        self.store().set_meta('last_error', dict(at=self.clock(), error=_reason(e)))
                    except Exception as record_error:  # diagnostic storage may be the failed dependency
                        log.info('merge-queues error record unavailable: %s', _reason(record_error))
                    log.info('merge-queues poll failed: %s', _reason(e))
                rate = self.collector.gh.rate.lowest() if self.collector else None
                interval = next_interval(cfg, active=active, remaining=rate)
                if failures:
                    interval = min(ERROR_BACKOFF_MAX_S, interval * 2 ** min(failures - 1, 4))
                self.interval_s = interval
                self._sleep(interval)
        finally:
            self.collecting = False
            self._release()

    def _sleep(self, interval):
        deadline = time.monotonic() + interval
        if self._code_changed():
            return
        try:
            store = self.store()
            seen = store.get_meta('refresh_requested_at', 0) or 0
            while not self._stop.is_set():
                if self._code_changed():
                    return
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                if self._wake.wait(min(WAKE_SLICE_S, left)):
                    self._wake.clear()
                    return
                if self._code_changed():
                    return
                req = store.get_meta('refresh_requested_at', 0) or 0
                if req > seen:
                    return
        except storage.Error as e:
            # Refresh is optional. Keep the collector lock and local backoff when
            # CP is down; stop()/local refresh still interrupt this wait.
            log.info('merge-queues refresh read unavailable: %s', _reason(e))
            self._wake.wait(max(0, deadline - time.monotonic()))
            self._wake.clear()

    def poll_once(self, cfg=None) -> bool:
        cfg = cfg or self.config()
        if self.collector is None:
            self.collector = Collector(self.github_factory())
        snap = self.collector.collect(cfg)
        active = any(r.get('depth') for r in snap['repos'])
        self.interval_s = next_interval(cfg, active=active, remaining=self.collector.gh.rate.lowest())
        snap['poll_interval_s'] = self.interval_s
        self.store().record(snap)
        self.store().set_meta('last_error', None)
        self.store().set_meta('last_poll_at', snap['generated_at'])
        return active

    def request_refresh(self) -> Dict:
        """Ask the collecting process for an immediate poll. Rate-limited to one per REFRESH_MIN_S on this root."""
        store = self.store()
        now = self.clock()
        last = store.get_meta('refresh_requested_at', 0) or 0
        if now - last < REFRESH_MIN_S:
            return dict(accepted=False, retry_after_s=int(REFRESH_MIN_S - (now - last)) + 1)
        store.set_meta('refresh_requested_at', now)
        self._wake.set()
        return dict(accepted=True, retry_after_s=REFRESH_MIN_S)

    # -- view ------------------------------------------------------------------------------------------------
    def status(self, range_key: str = '24h') -> Dict:
        if range_key not in RANGES:
            raise ValueError('range')
        cfg = self.config()
        now = self.clock()
        base = dict(contract_version=CONTRACT_VERSION, feed=FEED_ID, range=range_key, configured=cfg.configured,
                    config_error=self.config_error, collecting_here=self.collecting)
        if not cfg.configured:
            return dict(base, generated_at=None, stale=False, stale_reason='not_configured' if not self.config_error else 'config_error',
                        rate_limit=None, summary=_empty_summary(), bottlenecks=[], repos=[], time_breakdown={})
        store = self.store()
        range_s = RANGES[range_key]
        latest_rows, throughput_rows, job_rows, peak_rows, error_rows = store.status_rows(range_s, now)
        latest: Dict[str, Any] = store.latest(rows=latest_rows) or {}
        names = [r.repo for r in cfg.repos]
        snap_repos = {r['repo']: r for r in (latest or {}).get('repos') or []}
        train_repos = {
            rc.repo for rc in cfg.repos
            if (snap_repos.get(rc.repo) or {}).get('mode', rc.mode) == 'merge_train'
        }
        tp = store.throughput(names, range_s, now, train_repos=train_repos, rows=throughput_rows)
        tb = store.time_breakdown(names, range_s, now, rows=job_rows)
        peaks = store.peaks(names, range_s, now, rows=peak_rows)
        last_error = json.loads(error_rows[0][0]) if error_rows else None
        generated = latest.get('generated_at') if latest else None
        stale_reason = None
        if generated is None:
            stale_reason = (last_error or {}).get('error') or 'collecting'
        elif now - generated > max(STALE_AFTER_S, 2 * (latest.get('poll_interval_s') or 0) + 60):
            stale_reason = (last_error or {}).get('error') or 'no_recent_poll'
        elif last_error:
            stale_reason = last_error.get('error')
        bottlenecks = (latest or {}).get('bottlenecks') or []
        repos = []
        for rc in cfg.repos:
            r: Dict[str, Any] = dict(snap_repos.get(rc.repo) or dict(repo=rc.repo, branch=rc.branch, mode=rc.mode, entries=[], depth=0,
                                                       oldest_wait_s=None, main_health=None, runner_wait={}, error=None,
                                                       url=f'https://github.com/{rc.repo}'))
            if r.get('entries') and generated:  # waits keep growing between polls
                for e in r['entries']:
                    if e.get('enqueued_at'):
                        e['wait_s'] = max(0, int(now - e['enqueued_at']))
                waits = [e['wait_s'] for e in r['entries'] if e.get('wait_s') is not None]
                r['oldest_wait_s'] = max(waits) if waits else None
            r['throughput'] = tp.get(rc.repo)
            r['history'] = peaks.get(rc.repo)
            r['severity'] = _repo_severity(r, bottlenecks)
            repos.append(r)
        repos.sort(key=lambda r: (
            1 if r.get('mode') == 'pr_queue' else 0,
            SEVERITY_ORDER.get(r['severity'], 9),
            -(r.get('depth') or 0),
            r['repo'].lower(),
        ))
        summary = _summary(repos, tp.get('*') or {}, bottlenecks, stale_reason, generated, now)
        return dict(base, generated_at=generated, stale=bool(stale_reason), stale_reason=stale_reason,
                    rate_limit=(latest or {}).get('rate_limit'), poll_interval_s=(latest or {}).get('poll_interval_s'),
                    summary=summary, bottlenecks=bottlenecks, repos=repos, time_breakdown=tb)


def _reason(e) -> str:
    if isinstance(e, GitHubError):
        return str(e)[:160]
    return type(e).__name__


def _empty_summary():
    return dict(total_queued=0, manual_open=0, oldest_wait_s=None, merged=0, merged_6h=0, merged_24h=0, merges_per_hour=0.0,
                cycle_median_s=None, cycle_p90_s=None, runner_wait=[], severity='ok', repos=0, blocked_repos=0)


def _repo_severity(r, bottlenecks) -> str:
    if r.get('error') and not r.get('entries'):
        return 'error'
    mine = [b for b in bottlenecks if b.get('repo') == r['repo']]
    has_blocked = any(
        e.get('state') in ('UNMERGEABLE', 'LOCKED')
        and (r.get('mode') != 'merge_train' or e.get('alarm', True))
        for e in r.get('entries') or []
    )
    if has_blocked or any(b['severity'] == 'red' for b in mine) or (r.get('main_health') or {}).get('state') == 'failure':
        return 'blocked'
    if r.get('depth'):
        return 'queued' if mine else 'active'
    return 'idle'


def _summary(repos, tp, bottlenecks, stale_reason, generated, now):
    pools: Dict[str, Dict] = {}
    for r in repos:
        for pool, w in (r.get('runner_wait') or {}).items():
            p = pools.setdefault(pool, dict(pool=pool, short=pool_short(pool), queued=0, in_progress=0, max_wait_s=0,
                                            median_wait_s=None))
            p['queued'] += int(w.get('queued') or 0)
            p['in_progress'] += int(w.get('in_progress') or 0)
            p['max_wait_s'] = max(p['max_wait_s'], int(w.get('max_wait_s') or 0))
            if w.get('median_wait_s') is not None:
                p['median_wait_s'] = max(p['median_wait_s'] or 0, int(w['median_wait_s']))
    # Ready-but-not-auto-merge PRs of a PR queue are listed as manual_open and do not count as "backed up" queued items or waiting time.
    waits = [e['wait_s'] for r in repos for e in r.get('entries') or []
             if e.get('alarm', True) and e.get('wait_s') is not None]
    manual_open = sum(
        1 for r in repos if r.get('mode') == 'pr_queue'
        for e in (r.get('entries') or []) if e.get('alarm') is False
    )
    total_queued = max(0, sum(int(r.get('depth') or 0) for r in repos) - manual_open)
    severity = 'ok'
    if any(b['severity'] == 'red' for b in bottlenecks):
        severity = 'bad'
    elif bottlenecks or (stale_reason and generated and now - generated > STALE_AFTER_S):
        severity = 'warn'
    return dict(total_queued=total_queued, manual_open=manual_open, oldest_wait_s=max(waits) if waits else None,
                merged=tp.get('merged', 0), merged_6h=tp.get('merged_6h', 0), merged_24h=tp.get('merged_24h', 0),
                merges_per_hour=tp.get('merges_per_hour', 0.0), cycle_median_s=tp.get('cycle_median_s'),
                cycle_p90_s=tp.get('cycle_p90_s'),
                runner_wait=sorted(pools.values(), key=lambda p: (-p['queued'], -p['max_wait_s'], p['pool'])),
                severity=severity, repos=len(repos), blocked_repos=sum(1 for r in repos if r['severity'] == 'blocked'))
