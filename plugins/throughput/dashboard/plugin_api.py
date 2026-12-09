"""GET /api/plugins/throughput/v1/series?range=1h|6h|24h|7d[&by=gateway|model] (see ../series.py for the payload).
GET / PUT /api/plugins/throughput/v1/throttle: the fleet's token throttle level (../throttle.py) and the
subscription pools' runway (../runway.py). PUT body ``{"percent": 0..100}``.
PUT / DELETE /api/plugins/throughput/v1/throttle/burst: start a burst on the budget level (body ``{"factor": 1 < f <= 4,
"hours": 0 < h <= 24}``; 409 on a manual or expired level) or end it now.
PUT /api/plugins/throughput/v1/throttle/pacing: the budget pacing switch (body ``{"on": true|false}``, anything else a
400); answers with the GET /v1/throttle payload, whose ``pacing`` is ``{state, publisher, budget_seen}``.
GET /api/plugins/throughput/v1/budget[?factor=&hours=[&projection_only=1]]: this host's capacity model, the measured
spend per provider over 7 days (cached a minute per process) and the current burst, plus the cost of the given burst
(../budget_view.py); ``projection_only`` returns just the burst and its cost.

POST /api/plugins/throughput/v1/watch (body ``{"series": [{"range": "6h", "by": "gateway"}, ...], "advisory": bool}``):
register interest (5 min) and catch up: answers the current snapshot (below). GET /v1/throttle and /v1/series count as
interest too. Only GET /v1/throttle and a watch with ``advisory: true`` keep the per-minute slots advisory computing.
Push: ``plugin.throughput.snapshot`` ``{feed, epoch, seq, at, minute, interval_s, throttle, series, series_keys}`` once a
minute (right after the minute's advisory flight, advisory.py; at the latest ``PUSH_DEADLINE_S`` into the minute), once
when interest starts, and after every other finished advisory flight (a cold start), while a client showed interest
in the last ``INTEREST_S``. ``throttle`` is
the GET /v1/throttle payload, ``series`` the GET /v1/series payloads of the (range, by) views read or watched lately
(at most ``MAX_SERIES_KEYS``). JSON-safe; over ``PUSH_MAX_BYTES`` the series are sent by name only (``series_keys``).
``feed`` (host:pid) is also on the GET /v1/throttle payload, so a client can tell which connection a push is from.

Loaded by path by the dashboard, outside its package: the plugin package is imported under a private name.
Single-flight per (range, by) for 15 s; the slow work (sqlite reads, registry fetch) runs in a worker thread.
Requesting the series also starts the sampler in this process if no other process on this Hermes root runs it
(a file lock keeps it to one).
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Body, HTTPException, Query

from contextlib import asynccontextmanager

log = logging.getLogger("hermes.plugins.throughput")


@asynccontextmanager
async def lifespan(app):
    import importlib
    advisory = importlib.import_module(pkg().__name__ + ".advisory")
    advisory.start()
    try:
        yield
    finally:
        stop_pusher()
        await asyncio.to_thread(advisory.stop)


router = APIRouter(lifespan=lifespan)
CACHE_S = 15
_SERIES_STALE_TTL_S = 300.0
_VALUE_TTL_S = 30.0
_VALUE_STALE_TTL_S = 300.0
_CACHE_MAX = 64
_lock = threading.Lock()
_CACHE_GEN = 0
_range_locks: Dict[str, threading.Lock] = {}
_cache: Dict[str, tuple] = {}
_SERIES_REFRESHING: set[str] = set()
_VALUE_REFRESHING: set[str] = set()
_state: Dict[str, Any] = {}


def _evict_oldest_locked(cache: dict, max_entries: int) -> None:
    while len(cache) > max_entries:
        oldest_key = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest_key, None)


def pkg():
    """The plugin package (``__init__`` + submodules) under a private name."""
    name = "hermes_throughput_plugin"
    with _lock:
        mod = sys.modules.get(name)
        if mod is None:
            root = Path(__file__).resolve().parents[1]
            spec = importlib.util.spec_from_file_location(name, root / "__init__.py",
                                                          submodule_search_locations=[str(root)])
            mod = importlib.util.module_from_spec(spec)
            with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
            mod = sys.modules.setdefault(name, mod)
        return mod


def _services():
    p = pkg()
    import importlib
    sampler = importlib.import_module(p.__name__ + ".sampler")
    cards = importlib.import_module(p.__name__ + ".cards")
    series = importlib.import_module(p.__name__ + ".series")
    store_mod = importlib.import_module(p.__name__ + ".store")
    value_store_mod = importlib.import_module(p.__name__ + ".value_store")
    with _lock:
        if "store" not in _state:
            root = sampler.hermes_root()
            _state.update(root=root, store=store_mod.Store(sampler.series_path(root)),
                          cards=cards.Cards(root, known=_known_machines),
                          value_store=value_store_mod.ValueStore(value_store_mod.value_path(root)))
        else:
            if "value_store" not in _state and "root" in _state:
                _state["value_store"] = value_store_mod.ValueStore(value_store_mod.value_path(_state["root"]))
            # Upgrade a pre-cutover SQLite Store in place if aurora-cp.env/.env subsequently enabled Aurora.
            cur_store = _state.get("store")
            root = _state.get("root")
            if cur_store is not None and root is not None and getattr(cur_store, "_aurora", None) is None:
                if store_mod._aurora_throughput_config(sampler.series_path(root)) is not None:
                    _state["store"] = store_mod.Store(sampler.series_path(root))
                    _state.pop("cp", None)
    return sampler, series


def _registry():
    try:
        from hermes_cli import kanban_worker_node
        return kanban_worker_node.registry()
    except Exception:
        return None


_workers_lock = threading.Lock()
_workers_cache = None  # (monotonic at, names or None)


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


def _aurora_workers():
    """Worker ids registered in the Aurora control plane (stateless EC2 workers are not in the Board machine
    registry), probes excluded. Read at most once per 30 s; None when Aurora is off or unreadable."""
    global _workers_cache
    with _workers_lock:
        now = time.monotonic()
        if _workers_cache is not None and now - _workers_cache[0] < 30:
            return _workers_cache[1]
        names = None
        try:
            import importlib
            cards = importlib.import_module(pkg().__name__ + '.cards')
            workers = None
            try:
                from hermes_cli import aurora_kanban
                if aurora_kanban.is_primary() or aurora_kanban.is_enabled():
                    workers = aurora_kanban.AuroraKanbanClient().list_workers()
            except ImportError:
                cp = _load_helper_vars(str(Path(__file__).resolve().parents[2] / "aurora_cp.py"))
                root = _state.get("root") or Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")).expanduser()
                cfg = cp["config"](root, enable_keys=("HERMES_AURORA_PRIMARY", *cp["DEFAULT_ENABLE_KEYS"]))
                if cfg is not None:
                    base_url, token = cfg
                    resp = cp["get"](base_url, token, "/v1/workers", timeout=3.0)
                    workers = resp.get("workers") if isinstance(resp, dict) else None
            if isinstance(workers, list):
                names = {str(r['worker_id']) for r in workers
                         if isinstance(r, dict) and r.get('worker_id') and not cards.is_probe(
                             str(r['worker_id']), dict(r, labels=r.get('capabilities') or []))}
        except Exception:
            names = None
        _workers_cache = (now, names)
        return names


def _known_machines():
    """Real gateways: the Board machine registry, Aurora workers and this gateway, probes excluded. None when
    neither registry can be read (then only the actor/probe/card-id rules apply, nobody is hidden for it)."""
    import importlib
    cards = importlib.import_module(pkg().__name__ + '.cards')
    reg = _registry()
    workers = _aurora_workers()
    if reg is None and workers is None:
        return None
    names = {n for n, e in ((reg or {}).get("machines") or {}).items() if not cards.is_probe(n, e or {})}
    names |= workers or set()
    local = (reg or {}).get('me')
    if not local and _state.get('store') is not None:
        local = _state['store'].get_meta('me')
    if local:
        names.add(local)
    return names


def _series_machines(reg):
    """Gateway names offered to ``series.build``: known machines, else the registry's (unfiltered) names."""
    known = _known_machines()
    if known is not None:
        return sorted(known)
    return list(((reg or {}).get("machines") or {}).keys())


def _control_plane(sampler, root):
    """``get(path) -> dict`` against the Aurora Control Plane this gateway's throughput store uses (the same
    config and transport as the sampler's Aurora reads), resolved once; None when the store is not on Aurora."""
    store_mod = importlib.import_module(pkg().__name__ + ".store")  # pkg() takes _lock: resolve it first
    with _lock:
        if "cp" not in _state:
            try:
                cfg = store_mod._aurora_throughput_config(sampler.series_path(root))
                if cfg is None:
                    _state["cp"] = None
                else:
                    url, token, _ns = cfg
                    _state["cp"] = lambda path, params=None: store_mod._cp_request(url, token, "GET", path,
                                                                                   params=params)
            except Exception:
                _state["cp"] = None
        return _state["cp"]


BYS = ("gateway", "model")


def _concurrency_guidance(
    *,
    now: float | None = None,
    throttle_status: Dict[str, Any] | None = None,
    value_summary: Dict[str, Any] | None = None,
    product_summary: Dict[str, Any] | None = None,
) -> Dict[str, Any] | None:
    try:
        import importlib
        sampler, _ = _services()
        concurrency = importlib.import_module(pkg().__name__ + ".concurrency")
        slotgate = importlib.import_module(pkg().__name__ + ".slotgate")
        throttle = importlib.import_module(pkg().__name__ + ".throttle")
        root = _state["root"]
        series_db = sampler.series_path(root)
        cur_now = time.time() if now is None else now
        hub_db = throttle.hub_db_path()
        st = throttle_status
        if st is None:
            st = throttle.status(root, series_db, cur_now, hub_db)
        sg_cap = slotgate.fleet_allowance(root, st.get("cap_per_s"), cur_now)
        return concurrency.evaluate(
            root,
            series_db,
            hub_db=hub_db,
            now=cur_now,
            throttle_status=st,
            value_summary=value_summary,
            product_summary=product_summary,
            slotgate_allowed=sg_cap,
            persist=False,
        )
    except Exception:
        return None


_UNSET = object()
_last_inconsistency_sig: tuple[Any, ...] | None = None


def check_storage_consistency(
    root: Path,
    store: Any,
    cards_obj: Any = None,
    value_store: Any = None,
) -> bool:
    """Verify ``store``, ``cards``, and ``value`` agree on Aurora Control Plane backing."""
    global _last_inconsistency_sig
    import importlib

    p = pkg()
    cards_mod = importlib.import_module(p.__name__ + ".cards")
    store_mod = importlib.import_module(p.__name__ + ".store")
    value_scorer = importlib.import_module(p.__name__ + ".value_scorer")
    guard = store_mod._aurora_guard()

    store_aurora = bool(getattr(store, "_aurora", None))
    cards_aurora = cards_mod._aurora_cards_config(root) is not None
    explicit_vs = getattr(value_store, "_aurora", _UNSET) if value_store is not None else _UNSET
    if explicit_vs is not _UNSET:
        value_aurora = bool(explicit_vs)
        value_opted_out = False
    else:
        value_opted_out = guard["env_value"]("HERMES_AURORA_VALUE", root).lower() in guard["FALSY"]
        value_aurora = value_scorer.aurora_config(root) is not None

    consistent = (
        (store_aurora == cards_aurora)
        if value_opted_out
        else (store_aurora == cards_aurora == value_aurora)
    )
    if not consistent:
        sig = (str(root), store_aurora, cards_aurora, value_aurora, value_opted_out)
        if sig != _last_inconsistency_sig:
            _last_inconsistency_sig = sig
            log.warning(
                "throughput HUD storage backend mismatch for %s: store_aurora=%s cards_aurora=%s value_aurora=%s",
                root,
                store_aurora,
                cards_aurora,
                value_aurora,
            )
    else:
        _last_inconsistency_sig = None
    return consistent


def build(range_key: str, by: str = "gateway") -> Dict[str, Any]:
    sampler, series = _services()
    try:
        sampler.start(_state["root"], replace_stale=False)  # no-op when a sampler thread already runs here
    except Exception:
        pass
    try:
        import importlib
        value_scorer = importlib.import_module(pkg().__name__ + ".value_scorer")
        value_scorer.start(_state["root"], replace_stale=False)
    except Exception:
        pass
    consistent = check_storage_consistency(
        _state["root"],
        _state["store"],
        _state.get("cards"),
        _state.get("value_store"),
    )
    reg = _registry()
    machines = _series_machines(reg)
    local = (reg or {}).get("me") or _state["store"].get_meta("me") or "local"
    value_summary = None
    try:
        import importlib
        vseries = importlib.import_module(pkg().__name__ + ".value_series")
        vs = _state.get("value_store")
        if vs is not None:
            value_summary = vseries.chip_summary(vs, token_store=_state.get("store"))
            # Keep chip attribution on its trailing 1h window, independently of
            # the selected chart range. Reuse the ledger's bounded 60s cache.
            ledger = vs.efficiency_ledger(3600)
            value_summary["waste_token_share_pct"] = (
                (ledger.get("totals") or {}).get("waste_token_share_pct") if ledger else None
            )
    except Exception:
        pass
    card_events = _state["cards"].events()
    if by != "gateway":
        out = series.build(_state["store"], card_events, machines, local, range_key, by=by, value_summary=value_summary)
    else:
        out = series.build(_state["store"], card_events, machines, local, range_key, value_summary=value_summary)
    # Series and value expose the same efficiency window, not the chip's 1h window.
    import importlib
    try:
        vs = _state.get("value_store")
        if vs is not None:
            vseries = importlib.import_module(pkg().__name__ + ".value_series")
            efficiency = vseries.efficiency_summary(vs, out["since"], out["now"])
            out.update(efficiency)
            out["product_summary"].update(efficiency)
    except Exception:
        log.debug("throughput: efficiency summary unavailable", exc_info=True)
    out["storage_consistent"] = consistent
    if value_summary is not None:
        out["value_summary"] = value_summary
    cg = _concurrency_guidance(value_summary=value_summary, product_summary=out.get("product_summary"))
    if cg is not None:
        out["concurrency_guidance"] = cg
    out["sweeper_api"] = True
    return out


def value_build(range_key: str, now: float | None = None) -> Dict[str, Any]:
    sampler, _ = _services()
    import importlib
    try:
        value_scorer = importlib.import_module(pkg().__name__ + ".value_scorer")
        value_scorer.start(_state["root"], replace_stale=False)
    except Exception:
        pass
    vseries = importlib.import_module(pkg().__name__ + ".value_series")
    reg = _registry()
    machines = list(((reg or {}).get("machines") or {}).keys())
    local = (reg or {}).get("me") or _state["store"].get_meta("me") or "local"
    out = vseries.build(
        _state["value_store"],
        range_key,
        machines=machines,
        local=local,
        token_store=_state.get("store"),
        now=now,
    )
    cg = _concurrency_guidance(now=now, value_summary=out.get("summary"))
    if cg is not None:
        out["concurrency_guidance"] = cg
    return out


def _refresh_value_cache(key: str, range_key: str) -> Dict[str, Any]:
    with _lock:
        rlock = _range_locks.setdefault(key, threading.Lock())
        start_gen = _CACHE_GEN
    with rlock:
        with _lock:
            start_gen = _CACHE_GEN
        payload = value_build(range_key)
        with _lock:
            if _CACHE_GEN == start_gen:
                _cache[key] = (time.monotonic(), payload)
                _evict_oldest_locked(_cache, _CACHE_MAX)
        return payload


def _schedule_value_refresh(key: str, range_key: str) -> None:
    with _lock:
        if key in _VALUE_REFRESHING:
            return
        _VALUE_REFRESHING.add(key)

    def _worker() -> None:
        try:
            _refresh_value_cache(key, range_key)
        except Exception:
            log.debug("throughput: background value refresh failed for %s", key, exc_info=True)
        finally:
            with _lock:
                _VALUE_REFRESHING.discard(key)

    threading.Thread(target=_worker, name="throughput-value-refresh", daemon=True).start()


def cached_value(range_key: str, now: float | None = None, *, swr: bool = False) -> Dict[str, Any]:
    key = f"value|{range_key}"
    ttl = _VALUE_TTL_S if swr else CACHE_S
    now_m = time.monotonic() if now is None else now
    if swr:
        stale_hit: Dict[str, Any] | None = None
        with _lock:
            hit = _cache.get(key)
            if hit is not None:
                age = now_m - hit[0]
                if age < ttl:
                    return hit[1]
                if age < _VALUE_STALE_TTL_S:
                    stale_hit = hit[1]
        if stale_hit is not None:
            _schedule_value_refresh(key, range_key)
            return stale_hit
    with _lock:
        rlock = _range_locks.setdefault(key, threading.Lock())
    with rlock:
        now_m = time.monotonic() if now is None else now
        with _lock:
            hit = _cache.get(key)
            if hit and now_m - hit[0] < ttl:
                return hit[1]
            start_gen = _CACHE_GEN
        payload = value_build(range_key)
        with _lock:
            if _CACHE_GEN == start_gen:
                _cache[key] = (time.monotonic(), payload)
                _evict_oldest_locked(_cache, _CACHE_MAX)
        return payload


def _invalidate_value_cache() -> None:
    global _CACHE_GEN
    with _lock:
        _CACHE_GEN += 1
        for k in list(_cache):
            if k.startswith("value|") or k in ("1h", "6h", "24h", "7d") or k.endswith("|model"):
                _cache.pop(k, None)


def apply_value_override(body: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    raw_id = body.get("item_id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("item_id is required")
    score = body.get("score")
    reason = str(body.get("reason") or "").strip()
    _services()
    import importlib
    vs_mod = importlib.import_module(pkg().__name__ + ".value_store")
    raw_s = raw_id.strip()
    item_id = vs_mod.make_item_id("card" if raw_s.startswith("t_") else "session", raw_s)
    res = _state["value_store"].apply_override(
        item_id,
        score,
        reason,
        title=body.get("title") if isinstance(body.get("title"), str) else None,
        gateway=body.get("gateway") if isinstance(body.get("gateway"), str) else None,
    )
    _invalidate_value_cache()
    return res


def _refresh_series_cache(key: str, range_key: str, by: str) -> Dict[str, Any]:
    with _lock:
        rlock = _range_locks.setdefault(key, threading.Lock())
    with rlock:
        with _lock:
            start_gen = _CACHE_GEN
        payload = build(range_key) if by == "gateway" else build(range_key, by)
        with _lock:
            if _CACHE_GEN == start_gen:
                _cache[key] = (time.monotonic(), payload)
                _evict_oldest_locked(_cache, _CACHE_MAX)
        return payload


def _schedule_series_refresh(key: str, range_key: str, by: str) -> None:
    with _lock:
        if key in _SERIES_REFRESHING:
            return
        _SERIES_REFRESHING.add(key)

    def _worker() -> None:
        try:
            _refresh_series_cache(key, range_key, by)
        except Exception:
            log.debug("throughput: background series refresh failed for %s", key, exc_info=True)
        finally:
            with _lock:
                _SERIES_REFRESHING.discard(key)

    threading.Thread(target=_worker, name="throughput-series-refresh", daemon=True).start()


def cached(range_key: str, by: str = "gateway", now: float | None = None, *, swr: bool = False) -> Dict[str, Any]:
    key = range_key if by == "gateway" else f"{range_key}|{by}"  # the default keeps its plain range key
    now_m = time.monotonic() if now is None else now
    if swr:
        stale_hit: Dict[str, Any] | None = None
        with _lock:
            hit = _cache.get(key)
            if hit is not None:
                age = now_m - hit[0]
                if age < CACHE_S:
                    return hit[1]
                if age < _SERIES_STALE_TTL_S:
                    stale_hit = hit[1]
        if stale_hit is not None:
            _schedule_series_refresh(key, range_key, by)
            return stale_hit
    with _lock:
        rlock = _range_locks.setdefault(key, threading.Lock())
    with rlock:  # single flight: concurrent requests for one (range, by) wait for the same build
        now_m = time.monotonic() if now is None else now
        with _lock:
            hit = _cache.get(key)
            if hit and now_m - hit[0] < CACHE_S:
                return hit[1]
            start_gen = _CACHE_GEN
        payload = build(range_key) if by == "gateway" else build(range_key, by)
        with _lock:
            if _CACHE_GEN == start_gen:
                _cache[key] = (time.monotonic(), payload)
                _evict_oldest_locked(_cache, _CACHE_MAX)
        return payload


_ORIG_CACHED = cached
_ORIG_CACHED_VALUE = cached_value


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 1}


@router.get("/v1/series")
async def get_series(range: str = Query("6h"), by: str = Query("gateway")) -> Dict[str, Any]:  # noqa: A002
    if range not in ("1h", "6h", "24h", "7d"):
        raise HTTPException(status_code=400, detail="range must be 1h, 6h, 24h or 7d")
    if by not in BYS:
        raise HTTPException(status_code=400, detail="by must be gateway or model")
    note_interest([(range, by)])
    return await asyncio.to_thread(lambda: cached(range, by, swr=True))


@router.get("/v1/value")
async def get_value(range: str = Query("6h")) -> Dict[str, Any]:  # noqa: A002
    if range not in ("1h", "6h", "24h", "7d"):
        raise HTTPException(status_code=400, detail="range must be 1h, 6h, 24h or 7d")
    note_interest([(range, "gateway")])
    return await asyncio.to_thread(lambda: cached_value(range, swr=True))


def sweeper_build(range_key: str, now: float | None = None) -> Dict[str, Any]:
    _services()
    import importlib
    sw = importlib.import_module(pkg().__name__ + ".sweeper_series")
    return sw.build(range_key, root=_state.get("root"), now=now)


def cached_sweeper(range_key: str, now: float | None = None) -> Dict[str, Any]:
    key = f"sweeper|{range_key}"
    with _lock:
        rlock = _range_locks.setdefault(key, threading.Lock())
    with rlock:
        now_m = time.monotonic() if now is None else now
        hit = _cache.get(key)
        if hit and now_m - hit[0] < CACHE_S:
            return hit[1]
        payload = sweeper_build(range_key)
        _cache[key] = (time.monotonic(), payload)
        return payload


@router.get("/v1/sweeper")
async def get_sweeper(range: str = Query("6h")) -> Dict[str, Any]:  # noqa: A002
    if range not in ("1h", "6h", "24h", "7d"):
        raise HTTPException(status_code=400, detail="range must be 1h, 6h, 24h or 7d")
    return await asyncio.to_thread(cached_sweeper, range)


def value_item_payload(raw_id: str) -> Dict[str, Any]:
    _services()
    import importlib
    vseries = importlib.import_module(pkg().__name__ + ".value_series")
    out = vseries.item_detail(_state["value_store"], raw_id, root=_state.get("root"))
    if out.get("kind") == "session":
        item = out.get("item") or {}
        st = item.get("status")
        has_pending_cards = int(out.get("linked_pending_count") or 0) > 0
        needs_score = (
            not out.get("found")
            or st in ("pending", "estimated")
            or has_pending_cards
        )
        if needs_score:
            try:
                vscorer = importlib.import_module(pkg().__name__ + ".value_scorer")
                reg = _registry()
                local = (reg or {}).get("me") or _state["store"].get_meta("me") or "local"
                vscorer.request_score_session(_state["root"], raw_id, local_gw=local)
            except Exception:
                pass
    return out


@router.get("/v1/value/item")
async def get_value_item(id: str = Query(...)) -> Dict[str, Any]:  # noqa: A002
    try:
        return await asyncio.to_thread(value_item_payload, id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def calibration_candidates_payload(limit: int) -> Dict[str, Any]:
    _services()
    import importlib
    vseries = importlib.import_module(pkg().__name__ + ".value_series")
    vs = _state["value_store"]
    return {
        "candidates": vseries.calibration_candidates(vs, limit),
        "calibration_count": vs.stats(0)["calibration_count"],
    }


@router.get("/v1/value/calibration-candidates")
async def get_calibration_candidates(limit: int = Query(12, ge=1, le=50)) -> Dict[str, Any]:
    return await asyncio.to_thread(calibration_candidates_payload, limit)


@router.post("/v1/value/override")
async def post_value_override(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(apply_value_override, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def throttle_payload(now: float | None = None, interest: bool = True) -> Dict[str, Any]:
    """Level, cap and measured rate (tokens/s, in+out) the fleet obeys, plus each pool's runway. ``fleet`` is false
    on a host without the hermes-hub link (the level then applies to ``scope``, this gateway, alone);
    ``gateways`` lists this and every running gateway with whether it has acknowledged the current level."""
    sampler, _ = _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    runway = importlib.import_module(pkg().__name__ + ".runway")
    root = _state["root"]
    now = time.time() if now is None else now
    hub_db = throttle.hub_db_path()
    reg = _registry()
    scope = (reg or {}).get("me") or _state["store"].get_meta("me") or "local"
    out = throttle.status(root, sampler.series_path(root), now, hub_db, me=scope)
    out["scope"] = scope
    out["fleet"] = hub_db.is_file()
    out["gateways"] = throttle.gateways(root, hub_db, now, out["scope"])
    out["pools"] = runway.pools(runway.pacing_path(root), now)
    try:  # advisory (the Runners panel crosses out slots a limit will not let run): never fail the route
        slots = importlib.import_module(pkg().__name__ + ".slots")
        out["slots"] = slots.payload(root, sampler.series_path(root), out["cap_per_s"], cards=_state["cards"],
                                     now=now, interest=interest)
    except Exception:
        out["slots"] = None
    try:  # control-plane workers run cards from Aurora, not the Board replicas: their cost per slot comes from there
        slots = importlib.import_module(pkg().__name__ + ".slots")
        cp = _control_plane(sampler, root)
        extra = slots.control_plane_payload(_state["store"], cp, out["cap_per_s"], now) if cp else None
        if extra:
            if out["slots"]:
                for name, row in extra["gateways"].items():
                    out["slots"]["gateways"].setdefault(name, row)
            else:
                out["slots"] = extra
    except Exception:
        pass
    try:  # this gateway's enforced slot limit (slotgate.py): what its start gate obeys
        slotgate = importlib.import_module(pkg().__name__ + ".slotgate")
        gate = slotgate.local(root, sampler.series_path(root), out["cap_per_s"], now)
        gate["running"] = slotgate.active_runs()
        out["slot_gate"] = gate
        # This gateway's crossed-out slots are the ones its gate enforces; other rows stay advisory estimates
        # (their held time is not published, so their cost per slot counts throttled slots too).
        for name, row in ((out.get("slots") or {}).get("gateways") or {}).items():
            row["enforced"] = name == out["scope"]
            if row["enforced"]:
                row.update(allowed=gate["allowed"], tokens_per_slot_per_s=gate["per_slot_per_s"],
                           cost_source=gate["source"])
    except Exception:
        out["slot_gate"] = None
    out["concurrency_guidance"] = _concurrency_guidance(now=now, throttle_status=out)
    out["now"] = now
    out["feed"] = FEED_ID
    return out


def concurrency_payload(now: float | None = None) -> Dict[str, Any]:
    _services()
    cg = _concurrency_guidance(now=now)
    if cg is None:
        raise RuntimeError("concurrency guidance unavailable")
    return cg


@router.get("/v1/concurrency")
async def get_concurrency() -> Dict[str, Any]:
    note_interest()
    try:
        return await asyncio.to_thread(concurrency_payload)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def set_cap(cap_per_min: Any) -> Dict[str, Any]:
    """A person sets the fleet's token cap in tokens per minute (None = no cap of their own; the budget alone
    then caps on a budget fleet). Stored as a ``manual`` level stamped after the level in force."""
    if cap_per_min is not None and (isinstance(cap_per_min, bool) or not isinstance(cap_per_min, (int, float))
                                    or cap_per_min != cap_per_min or not 0 <= cap_per_min < 1e12):
        raise ValueError("cap_per_min must be a number of tokens per minute >= 0, or null for no cap")
    sampler, _ = _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    root, hub_db, now = _state["root"], throttle.hub_db_path(), time.time()
    level = throttle.effective(root, hub_db, now)
    stamp = max(now, level["set_at"] + 0.002)  # 2 ms: stamps round to 1 ms
    throttle.write_cap(root, None if cap_per_min is None else cap_per_min / 60.0, stamp, level)
    throttle.note_seen(root, hub_db, stamp)
    return _refresh_throttle_cache(bump_gen=True)


def set_throttle(percent: Any) -> Dict[str, Any]:
    if isinstance(percent, bool) or not isinstance(percent, (int, float)) or not 0 <= percent <= 100:
        raise ValueError("percent must be a number from 0 to 100")
    sampler, _ = _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    root, hub_db, now = _state["root"], throttle.hub_db_path(), time.time()
    # Stamp it after the level in force, so a gateway whose clock runs ahead cannot outrank this newer setting.
    level = throttle.effective(root, hub_db, now)
    stamp = _stamp_after(level, now)
    # On a budget level only percent and set_at change: the pool caps (reserve holds) stay in force fleet-wide.
    throttle.set_level(root, level, percent, stamp, throttle.reference_rate(sampler.series_path(root), now))
    throttle.note_seen(root, hub_db, stamp)
    return _refresh_throttle_cache(bump_gen=True)


_THROTTLE_TTL_S = 15.0
_THROTTLE_STALE_TTL_S = 300.0
_THROTTLE_CACHE_MAX = 64
_THROTTLE_CACHE_LOCK = threading.Lock()
_THROTTLE_GEN = 0
_THROTTLE_CACHE: dict[tuple[str, str], tuple[float, Dict[str, Any], bool, tuple[int, int]]] = {}
_THROTTLE_REFRESHING: set[tuple[str, str]] = set()


def _touch_advisory_interest() -> None:
    try:
        root = _state.get("root")
        if root is None:
            return
        import importlib
        advisory = importlib.import_module(pkg().__name__ + ".advisory")
        with advisory._lock:
            if advisory._stopped:
                return
            owner = advisory._owners.setdefault(str(root), advisory.Owner(str(root)))
        with owner.lock:
            if not owner.cancel.is_set():
                owner.last_read = time.monotonic()
                owner.wake.set()
                if owner.prepare is not None and (owner.scheduler is None or not owner.scheduler.is_alive()):
                    owner.scheduler = threading.Thread(
                        target=owner.schedule,
                        daemon=True,
                        name="throughput-advisory-schedule",
                    )
                    owner.scheduler.start()
    except Exception:
        pass


def _throttle_cache_key() -> tuple[str, str]:
    return (str(_state.get("root") or ""), os.environ.get("HERMES_HUB_STATE") or "")


def _hub_db_sig(hub_dir: str) -> tuple[int, int]:
    if not hub_dir:
        return (0, 0)
    try:
        st = (Path(hub_dir) / "hub.db").stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _has_reference_cache() -> bool:
    try:
        import importlib
        mod = importlib.import_module(pkg().__name__ + ".throttle")
        return bool(getattr(mod, "_reference_cache", None))
    except Exception:
        return False


def _refresh_throttle_cache(*, bump_gen: bool = False, interest: bool | None = None) -> Dict[str, Any]:
    global _THROTTLE_GEN
    key = _throttle_cache_key()
    with _THROTTLE_CACHE_LOCK:
        if bump_gen:
            _THROTTLE_GEN += 1
        start_gen = _THROTTLE_GEN
    hub_sig = _hub_db_sig(key[1])
    payload = throttle_payload() if interest is None else throttle_payload(interest=interest)
    ref_present = _has_reference_cache()
    with _THROTTLE_CACHE_LOCK:
        if _THROTTLE_GEN == start_gen:
            _THROTTLE_CACHE[key] = (time.monotonic(), payload, ref_present, hub_sig)
            _evict_oldest_locked(_THROTTLE_CACHE, _THROTTLE_CACHE_MAX)
    return payload


def _schedule_throttle_refresh(key: tuple[str, str], *, interest: bool | None = None) -> None:
    with _THROTTLE_CACHE_LOCK:
        if key in _THROTTLE_REFRESHING:
            return
        _THROTTLE_REFRESHING.add(key)

    def _worker() -> None:
        try:
            _refresh_throttle_cache(interest=interest)
        except Exception:
            log.debug("throughput: background throttle refresh failed", exc_info=True)
        finally:
            with _THROTTLE_CACHE_LOCK:
                _THROTTLE_REFRESHING.discard(key)

    threading.Thread(target=_worker, name="throughput-throttle-refresh", daemon=True).start()


def _get_throttle_cached(*, interest: bool | None = None) -> Dict[str, Any]:
    key = _throttle_cache_key()
    now = time.monotonic()
    ref_now = _has_reference_cache()
    hub_sig = _hub_db_sig(key[1])
    stale_hit: Dict[str, Any] | None = None
    with _THROTTLE_CACHE_LOCK:
        hit = _THROTTLE_CACHE.get(key)
        if hit is not None and not (hit[2] and not ref_now) and hit[3] == hub_sig:
            age = now - hit[0]
            if age < _THROTTLE_TTL_S:
                if interest is not False:
                    _touch_advisory_interest()
                return hit[1]
            if age < _THROTTLE_STALE_TTL_S:
                stale_hit = hit[1]
    if stale_hit is not None:
        if interest is not False:
            _touch_advisory_interest()
        _schedule_throttle_refresh(key, interest=interest)
        return stale_hit
    return _refresh_throttle_cache(interest=interest)


@router.get("/v1/throttle")
async def get_throttle() -> Dict[str, Any]:
    note_interest()
    return await asyncio.to_thread(_get_throttle_cached)


@router.put("/v1/throttle")
async def put_throttle(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        if "cap_per_min" in body:  # a person's absolute cap (the Runners panel's tokens/min field, the CLI)
            return await asyncio.to_thread(set_cap, body.get("cap_per_min"))
        return await asyncio.to_thread(set_throttle, body.get("percent"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _stamp_after(level, now: float) -> float:
    """A ``set_at`` after the level in force (2 ms: stamps round to 1 ms), so a gateway whose clock runs ahead
    cannot outrank this newer setting."""
    return max(now, level["set_at"] + 0.002)


def _burst_args(factor: Any, hours: Any) -> tuple[float, float]:
    for value in (factor, hours):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            raise ValueError("factor and hours must be numbers")
    if not 1 < factor <= 4:
        raise ValueError("factor must be above 1 and at most 4")
    if not 0 < hours <= 24:
        raise ValueError("hours must be above 0 and at most 24")
    return float(factor), float(hours)


def set_burst(factor: Any, hours: Any) -> Dict[str, Any]:
    factor, hours = _burst_args(factor, hours)
    _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    root, hub_db, now = _state["root"], throttle.hub_db_path(), time.time()
    level = throttle.effective(root, hub_db, now)
    stamp = _stamp_after(level, now)
    throttle.set_burst(root, level, factor, hours * 3600.0, stamp)  # BurstRefused on a manual or expired level
    throttle.note_seen(root, hub_db, stamp)
    return _refresh_throttle_cache(bump_gen=True)


def clear_burst() -> Dict[str, Any]:
    _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    root, hub_db, now = _state["root"], throttle.hub_db_path(), time.time()
    level = throttle.effective(root, hub_db, now)
    stamp = _stamp_after(level, now)
    if throttle.clear_burst(root, level, stamp):
        throttle.note_seen(root, hub_db, stamp)
    return _refresh_throttle_cache(bump_gen=True)


def set_pacing(on: Any) -> Dict[str, Any]:
    """The budget pacing switch: ``on`` false stores an explicit manual level (the publisher stops), true a level the
    publisher folds into a budget level on its next pass (``throttle.set_pacing``); asking for the state already in
    force writes nothing. Stamped after the level in force, like the slider."""
    if not isinstance(on, bool):
        raise ValueError("on must be true or false")
    sampler, _ = _services()
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    root, hub_db, now = _state["root"], throttle.hub_db_path(), time.time()
    level = throttle.effective(root, hub_db, now)
    stamp = throttle.set_pacing(root, level, on, now, throttle.reference_rate(sampler.series_path(root), now))
    if stamp is not None:
        throttle.note_seen(root, hub_db, stamp)
    return _refresh_throttle_cache(bump_gen=True)


@router.put("/v1/throttle/pacing")
async def put_pacing(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(set_pacing, body.get("on"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/v1/throttle/burst")
async def put_burst(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    import importlib
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    try:
        return await asyncio.to_thread(set_burst, body.get("factor"), body.get("hours"))
    except throttle.BurstRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/v1/throttle/burst")
async def delete_burst() -> Dict[str, Any]:
    return await asyncio.to_thread(clear_burst)


HISTORY_CACHE_S = 60.0  # the 7-day hourly history moves by one bucket an hour: re-read it at most once a minute
_history_lock = threading.Lock()
_history_cache: Dict[str, tuple] = {}


def cached_history(view, series_db, now: float, clock=time.monotonic) -> Dict[str, Any]:
    """``budget_view.history`` for this process, re-read at most every ``HISTORY_CACHE_S`` per series db (single
    flight: concurrent callers wait for one read)."""
    key = str(series_db)
    with _history_lock:  # the read is ~0.2 s on a large series; one at a time is fine for one panel
        hit = _history_cache.get(key)
        if hit is not None and 0 <= clock() - hit[0] < HISTORY_CACHE_S:
            return hit[1]
        value = view.history(series_db, now)
        _history_cache[key] = (clock(), value)
        return value


def budget_payload(factor: float | None = None, hours: float | None = None, now: float | None = None,
                   projection_only: bool = False) -> Dict[str, Any]:
    """``{now, computed_at, margin_s, global_rate_tokens_per_s, pools, events, curve, history, burst, projection}``:
    one read of this host's ``llm_pacing.json`` and the 7-day series slice (``cached_history``, at most once a
    minute). ``projection`` is the cost of a ``factor`` x burst for ``hours`` (``budget_view.project``), or None when
    no burst was asked about. ``projection_only``: just ``{now, computed_at, burst, projection}`` (the panel asks
    this when only its burst pick changes; it reads no series)."""
    sampler, _ = _services()
    import importlib
    import json
    throttle = importlib.import_module(pkg().__name__ + ".throttle")
    runway = importlib.import_module(pkg().__name__ + ".runway")
    view = importlib.import_module(pkg().__name__ + ".budget_view")
    root = _state["root"]
    now = time.time() if now is None else now
    try:
        data = json.loads(runway.pacing_path(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = None
    v2 = data.get("v2") if isinstance(data, dict) else None
    chart = view.chart_v2(v2)
    if projection_only:
        out: Dict[str, Any] = {"now": now, "computed_at": chart["computed_at"]}
    else:
        out = {"now": now, **chart, "history": cached_history(view, sampler.series_path(root), now)}
    out["burst"] = throttle.burst_status(throttle.effective(root, throttle.hub_db_path(), now), now)
    out["projection"] = None
    if factor is not None:
        out["projection"] = {"factor": factor, "hours": hours, "pools": view.project(v2, factor, hours * 3600.0, now)}
    return out


@router.get("/v1/budget")
async def get_budget(factor: float | None = Query(None), hours: float | None = Query(None),
                     projection_only: bool = Query(False)) -> Dict[str, Any]:
    if (factor is None) != (hours is None):
        raise HTTPException(status_code=400, detail="give both factor and hours, or neither")
    if projection_only and factor is None:
        raise HTTPException(status_code=400, detail="projection_only needs factor and hours")
    if factor is not None:
        try:
            factor, hours = _burst_args(factor, hours)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return await asyncio.to_thread(budget_payload, factor, hours, None, projection_only)


# ── push: one snapshot a minute while someone looks ──────────────────────────────────────────────────────────────────
import itertools  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import uuid  # noqa: E402

PLUGIN_ID = "throughput"
PUSH_EVENT = "snapshot"
FEED_ID = f"{socket.gethostname()}:{os.getpid()}"
INTEREST_S = 300.0  # a client that neither read nor watched for 5 min gets no pushes and causes no computation
PUSH_DEADLINE_S = 20.0  # push by this far into a minute even if its advisory flight has not finished
PUSH_MAX_BYTES = 256 * 1024
MAX_SERIES_KEYS = 4
_log = logging.getLogger("hermes.plugins.throughput")


def json_safe(v):
    """``v`` as plain JSON: non-finite floats become null, unknown types their str(), keys strings."""
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [json_safe(x) for x in v]
    return str(v)


def series_key(range_key: str, by: str) -> str:
    return f"{range_key}|{by}"


class Pusher:
    """Interest, the push thread and its snapshots for this process. ``emit(payload)`` delivers one push; ``clock`` is
    monotonic, ``wall`` the minute clock. Tests drive ``step()`` directly."""

    def __init__(self, emit, build_throttle, build_series, clock=time.monotonic, wall=time.time, build_value=None):
        self.emit = emit
        self.build_throttle = build_throttle
        self.build_series = build_series
        self.build_value = build_value
        self.clock = clock
        self.wall = wall
        self.epoch = uuid.uuid4().hex[:12]
        self.seq = itertools.count(1)
        self.lock = threading.Lock()
        self.interest_at = float("-inf")
        self.keys: Dict[str, float] = {}  # "range|by" -> last interest
        self.pushed_minute = None
        self.kick = threading.Event()
        self.stopped = threading.Event()
        self.thread = None
        self.pushes = 0

    def note(self, keys=()) -> None:
        now = self.clock()
        with self.lock:
            self.interest_at = now
            for r, by in keys:
                self.keys[series_key(r, by)] = now
            for k, at in list(self.keys.items()):
                if now - at >= INTEREST_S:
                    self.keys.pop(k)
            while len(self.keys) > MAX_SERIES_KEYS:
                self.keys.pop(min(self.keys, key=self.keys.get))
            start = (not self.stopped.is_set() and self.can_push()
                     and (self.thread is None or not self.thread.is_alive()))
            if start:
                self.thread = threading.Thread(target=self.run, name="throughput-push", daemon=True)
                self.thread.start()

    def interested(self) -> bool:
        return self.clock() - self.interest_at < INTEREST_S

    @staticmethod
    def can_push() -> bool:
        """Only a process whose gateway transport is loaded (``hermes serve``, the one the Desktop talks to) has anyone
        to push to; elsewhere (tests, a CLI importing the router) no thread starts."""
        return "tui_gateway.server" in sys.modules

    def snapshot(self, build_throttle=None, build_series=None, build_value=None) -> Dict[str, Any]:
        """The push body (also the catch-up answer). The push's reads record no interest (they must not keep
        themselves alive); the watch passes its own ``build_throttle`` and SWR series/value builders."""
        with self.lock:
            keys = sorted(k for k, at in self.keys.items() if self.clock() - at < INTEREST_S)
        try:
            throttle = (build_throttle or self.build_throttle)()
        except Exception:
            _log.debug("throughput push: throttle unavailable", exc_info=True)
            throttle = None
        series_fn = build_series or self.build_series
        value_fn = build_value if build_value is not None else self.build_value
        series = {}
        value_views = {}
        for k in keys:
            r, by = k.split("|", 1)
            try:
                series[k] = series_fn(r, by)
            except Exception:
                _log.debug("throughput push: series %s unavailable", k, exc_info=True)
            if value_fn is not None and by == "gateway" and r not in value_views:
                try:
                    value_views[r] = value_fn(r)
                except Exception:
                    _log.debug("throughput push: value %s unavailable", r, exc_info=True)
        now = self.wall()
        out = {"feed": FEED_ID, "epoch": self.epoch, "at": now, "minute": int(now // 60) * 60, "interval_s": 60,
               "throttle": throttle, "series": series, "series_keys": sorted(series)}
        if value_views:
            out["value"] = value_views
            out["value_keys"] = sorted(value_views)
        return out

    def push(self) -> Dict[str, Any]:
        body = json_safe(self.snapshot())
        body["seq"] = next(self.seq)
        if len(json.dumps(body)) > PUSH_MAX_BYTES:
            body["series"] = {}  # names stay in series_keys: clients read those views themselves
            if "value" in body:
                body["value"] = {}
        self.emit(body)
        self.pushes += 1
        return body

    def step(self, kicked: bool) -> bool:
        """One decision: push when the minute's advisory flight finished (``kicked``) or this minute has no push yet
        at ``PUSH_DEADLINE_S``. True when it pushed."""
        if not self.interested():
            return False
        wall = self.wall()
        minute = int(wall // 60)
        due = kicked or (self.pushed_minute != minute and wall - minute * 60 >= PUSH_DEADLINE_S) \
            or self.pushed_minute is None
        if not due:
            return False
        try:
            self.push()
        except Exception:  # no transport (a CLI-imported router) or a broken build: the next minute tries again
            _log.debug("throughput push failed", exc_info=True)
        self.pushed_minute = minute
        return True

    def wait_s(self) -> float:
        if self.pushed_minute is None:
            return 0.0  # interest just started: push at once
        wall = self.wall()
        minute = int(wall // 60) * 60
        target = minute + PUSH_DEADLINE_S if self.pushed_minute != minute // 60 else minute + 60 + PUSH_DEADLINE_S
        return max(0.5, min(target - wall, INTEREST_S))

    def run(self) -> None:
        while not self.stopped.is_set():
            if not self.interested():
                with self.lock:
                    if not self.interested():
                        self.thread = None
                        return
            kicked = self.kick.wait(self.wait_s())
            self.kick.clear()
            if self.stopped.is_set():
                return
            self.step(kicked)

    def on_flight(self, root, ok) -> None:
        if root == str(_state.get("root")):
            self.kick.set()

    def stop(self) -> None:
        self.stopped.set()
        self.kick.set()


_pusher_lock = threading.Lock()
_pusher: Dict[str, Any] = {}


def _emit(body: Dict[str, Any]) -> None:
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, PUSH_EVENT, body)


def pusher() -> Pusher:
    with _pusher_lock:
        p = _pusher.get("p")
        if p is None or p.stopped.is_set():
            import importlib
            _services()
            advisory = importlib.import_module(pkg().__name__ + ".advisory")
            p = Pusher(_emit, lambda: throttle_payload(interest=False), cached, build_value=cached_value)
            p.off = advisory.subscribe(p.on_flight)
            _pusher["p"] = p
        return p


def stop_pusher() -> None:
    with _pusher_lock:
        p = _pusher.pop("p", None)
    if p is not None:
        p.stop()
        off = getattr(p, "off", None)
        if callable(off):
            off()


def note_interest(keys=()) -> None:
    try:
        pusher().note(keys)
    except Exception:  # interest is best effort: the route still answers
        _log.debug("throughput push: interest not recorded", exc_info=True)


@router.post("/v1/watch")
async def watch(body: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    keys = []
    for item in (body or {}).get("series") or []:
        if isinstance(item, dict) and item.get("range") in ("1h", "6h", "24h", "7d") and item.get("by", "gateway") in BYS:
            keys.append((item["range"], item.get("by", "gateway")))
    p = pusher()
    p.note(keys[:MAX_SERIES_KEYS])
    # ``advisory: true`` (a client that shows slot limits) keeps the per-minute slots advisory alive, like a GET
    # /v1/throttle; a client that only charts series does not.
    advisory = bool((body or {}).get("advisory"))
    series_fn = (lambda r, by="gateway": cached(r, by, swr=True)) if cached is _ORIG_CACHED else cached
    value_fn = (lambda r: cached_value(r, swr=True)) if cached_value is _ORIG_CACHED_VALUE else cached_value
    snap = await asyncio.to_thread(
        p.snapshot,
        lambda: _get_throttle_cached(interest=advisory),
        series_fn,
        value_fn,
    )
    return json_safe({**snap, "seq": None, "interest_s": INTEREST_S})
