"""Background sampler: per-minute token and session counts for every gateway.

Two sources, one store (see store.py):

* **Board registry** (``hermes_cli.kanban_worker_node.registry()``): each machine's ``metrics`` may carry the
  cumulative counters ``tokens_io_total``, ``tokens_cache_total``, ``sessions_started_total`` and
  ``sessions_ended_total``. Each minute the sampler stores their deltas. A machine without them stores nothing,
  so the API reports its series as ``null`` (not 0).
* **This gateway's own state.db files** (root + ``profiles/*``), with the same definitions as those counters
  (io = input + output tokens, cache = cache read + cache write), so the local gateway has data before every
  machine reports them. Tokens are diffed per session: a session deleted between two samples contributes
  nothing (it never makes the total go negative), a new one contributes everything it has used.
  Sessions started/ended per minute are counted straight from ``sessions.started_at/ended_at``, which also
  backfills the retention window on first start.

One sampler per Hermes root: a non-blocking ``flock`` on ``cache/throughput/sampler.lock`` lets whichever
long-lived process (gateway, Desktop serve, dashboard) grabs it first do the work.
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Optional

from .store import RETENTION_S, Store, _aurora_guard, minute_of

log = logging.getLogger("hermes.plugins.throughput")

INTERVAL_S = 60
SESSION_RECOUNT_S = 15 * 60  # recount the last 15 minutes of session starts/ends each pass (late ended_at writes)
REGISTRY_COUNTERS = {
    "tokens_io_total": "tokens_io",
    "tokens_cache_total": "tokens_cache",
    "sessions_started_total": "sess_in",
    "sessions_ended_total": "sess_out",
}
THREAD_NAME = "throughput-sampler"


def _aurora_primary_enabled_for(root: Path) -> bool:
    """Compatibility predicate: throughput is permanently Aurora-only."""
    return True


def ro_connect(path: str | Path):
    """Retired compatibility entry point; never opens a local database."""
    raise RuntimeError("Local database reads are retired; Aurora is required")


def state_dbs(root: Path) -> list[Path]:
    """No local session stores are eligible after cutover."""
    return []


def token_state_dbs(root: Path) -> list[Path]:
    """Neither persistent nor ephemeral SQLite stores are eligible."""
    return []


def hermes_root() -> Path:
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root())
    except Exception:  # outside a Hermes runtime (tests pass a root explicitly)
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def series_path(root: Path) -> Path:
    return root / "cache" / "throughput" / "series.sqlite"


class _NoAccounting:
    """Stand-in for core's ``loop_accounting.Pass`` outside a Hermes runtime (or on an older core)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def skip(self):
        pass

    def change(self, changed=True):
        pass

    def fallback(self, fell_back=True):
        pass

    def rows(self, n):
        pass


def accounted_pass(name: str):
    """One P1 loop-accounting pass (core ``hermes_cli.loop_accounting``), or a no-op without it."""
    try:
        from hermes_cli.loop_accounting import pass_
    except Exception:  # outside a Hermes runtime, or a core without P1
        return _NoAccounting()
    return pass_(name)


def registry_models(raw) -> tuple[dict[str, float], dict[str, float]]:
    """``tokens_by_model`` ``{model: [io, cache]}`` -> ``({model: io}, {model: cache})``. Anything malformed (not a
    mapping, bad pair, negative/non-finite/bool numbers) is skipped per model and per kind, never raised."""
    io: dict[str, float] = {}
    cache: dict[str, float] = {}
    if not isinstance(raw, Mapping):
        return io, cache
    for model, pair in raw.items():
        if not isinstance(model, str) or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        for out, v in ((io, pair[0]), (cache, pair[1])):
            if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and v >= 0:
                out[model] = out.get(model, 0.0) + float(v)
    return io, cache


def _aurora_workers_registry(root: Optional[Path]) -> Optional[Mapping]:
    """Read per-worker cumulative counters from Aurora CP ``GET /v1/workers/usage`` on the designated Aurora sampler.

    Replaces the retired ``hermes_cli.kanban_worker_node.registry()`` on current-core Aurora hosts so
    ``worker-a*`` (and other active Aurora workers) continue writing ``tokens_io`` / ``tokens_cache`` /
    ``sess_in`` / ``sess_out`` minute rows to ``aux_throughput_minutes``. Scoped to the host owning
    ``throughput-aurora-source.json`` so remote Desktop gateways do not duplicate fleet worker counter writes.
    """
    eff_root = Path(root) if root is not None else hermes_root()
    source = eff_root / "throughput-aurora-source.json"
    try:
        owner = json.loads(source.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    if not isinstance(owner, Mapping):
        return None
    me_gw = str(owner.get("gateway") or "").strip()
    if not me_gw or owner.get("scope") != "aurora_sessions":
        return None
    from . import store as store_mod

    cfg = store_mod._aurora_throughput_config(series_path(eff_root))
    if cfg is None:
        return {"me": me_gw, "machines": {}}
    url, token, _ns = cfg
    resp = store_mod._cp_request(url, token, "GET", "/v1/workers/usage")
    workers = resp.get("workers") if isinstance(resp, Mapping) else None
    if not isinstance(workers, list):
        return {"me": me_gw, "machines": {}}
    machines: dict[str, dict] = {}
    for w in workers:
        if not isinstance(w, Mapping):
            continue
        wid = str(w.get("worker_id") or "").strip()
        if not wid or wid == me_gw:
            continue
        if str(w.get("status") or "").strip().lower() == "offline":
            continue
        raw_seen = w.get("last_seen_at")
        at_ts: Optional[float] = None
        if isinstance(raw_seen, str) and raw_seen.strip():
            try:
                s = raw_seen.strip()
                if s.endswith("Z"):
                    s = s[:-1] + "+00:00"
                dt = datetime.fromisoformat(s)
                if dt.tzinfo is not None:
                    at_ts = dt.timestamp()
            except (ValueError, OverflowError):
                at_ts = None
        if at_ts is None:
            continue
        machines[wid] = {
            "metrics": {
                "at": at_ts,
                "tokens_io_total": w.get("tokens_io_total"),
                "tokens_cache_total": w.get("tokens_cache_total"),
                "tokens_by_model": w.get("tokens_by_model"),
                "sessions_started_total": w.get("runs_started_total"),
                "sessions_ended_total": w.get("runs_ended_total"),
            }
        }
    return {"me": me_gw, "machines": machines}


def default_registry(root: Optional[Path] = None) -> Optional[Mapping]:
    try:
        from hermes_cli import kanban_worker_node
    except ImportError:
        return _aurora_workers_registry(root)
    return kanban_worker_node.registry()


def local_name(store, reg: Optional[Mapping]) -> str:
    """Read this host's identity without consulting the retired fleet-global key."""
    host = socket.gethostname().split('.')[0]
    name = (reg or {}).get('me') or (store.get_meta('me:' + host) if store is not None else None)
    return str(name) if name else (host[len('hermes-'):] if host.startswith('hermes-') else host)


class Sampler:
    def __init__(self, root: Path, store: Optional[Store] = None, *,
                 registry: Callable[[], Optional[Mapping]] = default_registry,
                 clock: Callable[[], float] = time.time):
        self.root = Path(root)
        self.store = store or Store(series_path(self.root))
        self.registry = (lambda: default_registry(self.root)) if registry is default_registry else registry
        self.clock = clock
        self._snap: Optional[dict[str, dict[str, tuple[int, int]]]] = None  # {db: {sid: (io, cache)}}
        self._snap_minute: Optional[int] = None
        self._snap_dbs: set[str] = set()
        self._msnap: dict[str, dict[str, dict[str, tuple[int, int]]]] = {}  # {db: {sid: {model: (io, cache)}}}
        self._msnap_dbs: set[str] = set()
        self._last_prune = 0.0

    def me(self, reg: Optional[Mapping]) -> str:
        host = socket.gethostname().split(".")[0]
        # Aurora metadata is fleet-shared, unlike the old per-host SQLite meta.
        # A registry outage must not attribute this host's tokens to whichever
        # peer most recently wrote the global `me` key.
        key = "me:" + host
        name = (reg or {}).get("me")
        if name:
            self.store.set_meta(key, name)
            return str(name)
        return local_name(self.store, reg)







    def sample_registry(self, reg: Optional[Mapping], me: str, minute: int) -> None:
        for name, entry in ((reg or {}).get("machines") or {}).items():
            if name == me:
                continue  # the local gateway is sampled directly
            metrics = (entry or {}).get("metrics") or {}
            at = metrics.get("at")
            by_model = dict(zip(("tokens_io", "tokens_cache"), registry_models(metrics.get("tokens_by_model"))))
            for key, metric in REGISTRY_COUNTERS.items():
                value = metrics.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    continue
                at_f = float(at) if isinstance(at, (int, float)) else None
                if metric in by_model:  # a missing/invalid map just means everything is unreported
                    self.store.observe_token_counter(name, metric, minute, float(value), at_f, by_model[metric])
                    continue
                self.store.observe_counter(name, metric, minute, float(value), at_f)

    def sample_aurora(self, me: str, minute: int) -> None:
        """Sample an explicitly assigned Aurora session store, never a fleet total by accident.

        Aurora sessions have no execution-host column. An operator must establish
        that this CP's session store belongs to this gateway before opting in.
        Missing ownership, failed reads and malformed replies produce no sample.
        """
        from . import store as store_mod
        source = self.root / "throughput-aurora-source.json"
        try:
            owner = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        if owner != {"gateway": me, "scope": "aurora_sessions"}:
            raise ValueError("Aurora throughput session-store ownership mismatch")
        config = store_mod._aurora_throughput_config(self.store.path)
        if config is None:
            raise RuntimeError("Aurora sampling requires the Aurora throughput store")
        url, token, _namespace = config
        data = store_mod._cp_request(url, token, "GET", "/v1/usage/counters")
        if data.get("scope", "aurora_sessions") != "aurora_sessions" or data.get("profile_name") is not None:
            raise ValueError("Aurora usage counters returned a different source scope")
        # This endpoint aggregates only sessions, unlike /v1/workers/usage.
        # Require the deployed CP's fresh, timezone-qualified observation stamp.
        try:
            observed = datetime.fromisoformat(data["at"])
            age = self.clock() - observed.timestamp()
            if observed.tzinfo is None or not -5 <= age <= INTERVAL_S:
                raise ValueError("stale or timezone-less observation")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid Aurora usage observation timestamp") from exc
        for field in REGISTRY_COUNTERS:
            value = data.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("Invalid Aurora usage counter: " + field)
        models = data.get("tokens_by_model")
        if not isinstance(models, dict):
            raise ValueError("Aurora usage counters missing model breakdown")
        for pair in models.values():
            if not isinstance(pair, list) or len(pair) != 2 or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
                    for v in pair):
                raise ValueError("Invalid Aurora model usage counter")
        for axis, field in enumerate(("tokens_io_total", "tokens_cache_total")):
            if sum(pair[axis] for pair in models.values()) != data[field]:
                raise ValueError("Aurora model/scalar counters disagree")
        # Reuse persisted counter/reset/gap/model semantics. An empty skip-name
        # allows the local owner through the otherwise remote-only registry path.
        metrics = {**data, "at": self.clock()}
        self.sample_registry({"machines": {me: {"metrics": metrics}}}, "", minute)

    def sample_slots(self, me: str, now: float) -> None:
        """Busy and throttle-held card slot time for the slot gate's tokens-per-slot estimate (slotgate.py)."""
        from . import slotgate
        slotgate.sample(self.root, self.store, me, now, running=self.running())

    def write_fleet_limit(self, now: float) -> None:
        """The throttle facts the hub's worker autoscaler reads (slotgate.write_fleet_limit)."""
        from . import slotgate, throttle
        slotgate.write_fleet_limit(self.root, self.store.path, throttle.hub_db_path(), now)

    def running(self) -> Optional[int]:
        """This machine's running card count (core's count; None outside a Hermes runtime)."""
        from . import slotgate
        return slotgate.active_runs()

    def tick(self) -> None:
        now = self.clock()
        minute = minute_of(now)
        try:
            reg = self.registry()
        except Exception as exc:  # registry unreachable: local sampling still runs
            log.info("throughput: registry unavailable: %s", exc)
            reg = None
        me = self.me(reg)
        local_steps = (lambda: self.sample_aurora(me, minute),)
        for step in (*local_steps, lambda: self.sample_registry(reg, me, minute), lambda: self.sample_slots(me, now),
                     lambda: self.write_fleet_limit(now)):
            try:
                step()
            except Exception:
                log.exception("throughput: sample step failed")
        if now - self._last_prune > 3600:
            self.store.prune(now)
            self._last_prune = now


# --- process lifecycle ---------------------------------------------------------------------------------

_start_lock = threading.Lock()
_state: dict = {}


def eligible_process(argv: Optional[list[str]] = None, env: Optional[Mapping[str, str]] = None) -> bool:
    """Long-lived server processes only: ``hermes gateway …``, ``hermes serve …`` (Desktop), ``hermes dashboard``.
    Never a CLI chat, a Kanban worker, an ephemeral worker run (``--idle-exit``), or a one-shot command."""
    import sys
    argv = list(sys.argv if argv is None else argv)
    env = os.environ if env is None else env
    if (
        env.get("HERMES_KANBAN_TASK")
        or env.get("HERMES_KANBAN_WORKER_TASK")
        or env.get("HERMES_CONTROL_PLANE_RUN_ID")
        or env.get("HERMES_WORKER_RUN_ID")
        or env.get("HERMES_VETTER_RUN")
        or "--idle-exit" in argv
    ):
        return False
    hermes_home = str(env.get("HERMES_HOME") or "").replace("\\", "/")
    if "/hermes-worker/work/" in hermes_home or "/hermes-work/" in hermes_home:
        return False
    role = next((a for a in argv[1:] if not a.startswith("-")), "")
    return role in ("gateway", "serve", "dashboard")


def _stop_stale_threads() -> None:
    """A plugin reload re-runs this module; stop the previous module's sampler so it releases the lock."""
    for t in threading.enumerate():
        if t.name == THREAD_NAME and t is not _state.get("thread") and t.is_alive():
            ev = (getattr(t, "_args", None) or (None,))[0]
            if isinstance(ev, threading.Event):
                ev.set()


def _loop(stop: threading.Event, root: Path) -> None:
    lock_path = series_path(root).parent / "sampler.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        while not stop.is_set():
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if stop.wait(30):  # another process samples this root; take over if it exits
                    return
        sampler = Sampler(root)
        log.info("throughput: sampling %s every %ss (pid %s)", series_path(root), INTERVAL_S, os.getpid())
        while not stop.is_set():
            try:
                sampler.tick()
            except Exception:
                log.exception("throughput: tick failed")
            try:
                from . import throttle
                # the budget-publish host turns core's capacity model into the fleet level (throttle.py)
                throttle.publish_budget_if_enabled(root, throttle.hub_db_path())
            except Exception:
                log.exception("throughput: budget publication failed")
            try:
                from . import throttle
                throttle.note_seen(root, throttle.hub_db_path())  # acknowledge the fleet level this gateway obeys
            except Exception:
                log.exception("throughput: throttle acknowledgement failed")
            now = time.time()
            if stop.wait(INTERVAL_S - (now % INTERVAL_S) + 2):  # just after each minute boundary
                return
    finally:
        os.close(fd)  # releases the flock


def start(root: Optional[Path] = None, *, replace_stale: bool = True) -> bool:
    """Start the sampler thread once per process. True when a thread was started now.

    ``replace_stale`` (plugin load/reload): stop a sampler a previous load of this module left running.
    Without it (the REST API, a second import of this file under another name) any live sampler thread in
    the process counts as running."""
    with _start_lock:
        t = _state.get("thread")
        if t is not None and t.is_alive():
            return False
        if replace_stale:
            _stop_stale_threads()
        elif any(x.name == THREAD_NAME and x.is_alive() for x in threading.enumerate()):
            return False
        stop = threading.Event()
        t = threading.Thread(target=_loop, args=(stop, Path(root) if root else hermes_root()),
                             name=THREAD_NAME, daemon=True)
        _state.update(thread=t, stop=stop)
        t.start()
        return True


def stop() -> None:
    ev = _state.get("stop")
    if ev is not None:
        ev.set()
