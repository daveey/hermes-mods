"""Throughput dashboard REST routes (`/v1/series`, `/v1/value`, `/v1/sweeper`, `/v1/throttle*`, `/v1/budget`, `/v1/watch`).

- `GET /v1/series?range=1h|6h|24h|7d[&by=gateway|model]`: single-flight per `(range, by)` for 15 s (SWR),
  sourced directly from `hermes-llm` (`/v1/stats/throughput-store/*`) and Aurora CP card events.
- `GET / PUT /v1/throttle`, `PUT / DELETE /v1/throttle/burst`, `PUT /v1/throttle/pacing`: fleet pacing,
  burst, and subscription pool runway backed directly by `hermes-llm` (`/admin/v1/pacing`, `/v1/router/status`,
  `/admin/v1/accounts`).
- `GET /v1/budget[?factor=&hours=[&projection_only=1]]`: subscription pool overview, 7d provider token spend
  history, and burst projection from `hermes-llm`.
- `POST /v1/watch`: register 5 min snapshot interest (`plugin.throughput.snapshot`) and return catch-up snapshot.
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
    cards = importlib.import_module(p.__name__ + ".cards")
    series = importlib.import_module(p.__name__ + ".series")
    store_mod = importlib.import_module(p.__name__ + ".store")
    value_store_mod = importlib.import_module(p.__name__ + ".value_store")
    with _lock:
        if "store" not in _state:
            root = store_mod.hermes_root()
            _state.update(root=root, store=store_mod.Store(store_mod.series_path(root)),
                          cards=cards.Cards(root, known=_known_machines),
                          value_store=value_store_mod.ValueStore(value_store_mod.value_path(root)))
        else:
            if "value_store" not in _state and "root" in _state:
                _state["value_store"] = value_store_mod.ValueStore(value_store_mod.value_path(_state["root"]))
    return store_mod, series


def _registry():
    return None


_workers_lock = threading.Lock()
_workers_cache = None  # (monotonic at, names or None)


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
                store_mod = importlib.import_module(pkg().__name__ + '.store')
                cp = store_mod._load_helper_vars(str(Path(__file__).resolve().parents[2] / "aurora_cp.py"))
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


def _local_gateway(reg):
    import importlib
    store_mod = importlib.import_module(pkg().__name__ + '.store')
    return store_mod.local_name(_state.get('store'), reg)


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
        local = _local_gateway(reg)
    if local:
        names.add(local)
    return names


def _series_machines(reg):
    """Gateway names offered to ``series.build``: known machines, else the registry's (unfiltered) names."""
    known = _known_machines()
    if known is not None:
        return sorted(known)
    return list(((reg or {}).get("machines") or {}).keys())


def _control_plane(store_helper, root):
    """`get(path) -> dict` against Aurora Control Plane, resolved once; None when Aurora is unconfigured."""
    _ = store_helper
    store_mod = importlib.import_module(pkg().__name__ + ".store")
    with _lock:
        if "cp" not in _state:
            try:
                cfg = store_mod._aurora_throughput_config(store_mod.series_path(root))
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
_spend_payload, spend = importlib.import_module(pkg().__name__ + '.spend_api').register(router, globals())


def _concurrency_guidance(
    *,
    now: float | None = None,
    throttle_status: Dict[str, Any] | None = None,
    value_summary: Dict[str, Any] | None = None,
    product_summary: Dict[str, Any] | None = None,
) -> Dict[str, Any] | None:
    try:
        import importlib
        store_mod, _ = _services()
        concurrency = importlib.import_module(pkg().__name__ + ".concurrency")
        root = _state["root"]
        series_db = store_mod.series_path(root)
        cur_now = time.time() if now is None else now
        return concurrency.evaluate(
            root,
            series_db,
            now=cur_now,
            throttle_status=throttle_status,
            value_summary=value_summary,
            product_summary=product_summary,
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
    _, series = _services()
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
    local = _local_gateway(reg)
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
    local = _local_gateway(reg)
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
                local = _local_gateway(reg)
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


class BurstRefused(ValueError):
    """Raised when a burst raise is requested while budget pacing is off or under a manual limit."""


_PACING_SHADOW_LOCK = threading.Lock()
_PACING_SHADOW: Dict[str, Dict[str, Any]] = {}


def _read_effective_pacing(store_mod, root: Path) -> tuple[Dict[str, Any], Dict[str, Any] | None, list[dict[str, Any]] | None]:
    st_body = store_mod.get_router_status()
    pacing = store_mod.get_pacing()
    if pacing is None and isinstance(st_body, dict) and isinstance(st_body.get("pacing"), dict):
        pacing = dict(st_body["pacing"])
    accounts = store_mod.get_vault_accounts()
    key = str(root)
    with _PACING_SHADOW_LOCK:
        if isinstance(pacing, dict) and "mode" in pacing:
            prev = _PACING_SHADOW.get(key) or {}
            merged = {**prev, **pacing}
            _PACING_SHADOW[key] = merged
            return dict(merged), st_body, accounts
        shadow = dict(_PACING_SHADOW.get(key) or {"mode": "auto_budget", "manual_tok_per_min": 0})
    return shadow, st_body, accounts


def _write_effective_pacing(store_mod, root: Path, payload: Dict[str, Any], *, extra: Dict[str, Any] | None = None) -> None:
    now = time.time()
    key = str(root)
    res = store_mod.put_pacing(payload)
    with _PACING_SHADOW_LOCK:
        cur = dict(_PACING_SHADOW.get(key) or {})
        cur.update(payload)
        if isinstance(res, dict):
            cur.update(res)
        if extra:
            cur.update(extra)
        cur["set_at"] = now
        _PACING_SHADOW[key] = cur


def throttle_payload(now: float | None = None, interest: bool = True) -> Dict[str, Any]:
    """Fleet pacing, burst, subscription pool runway, and concurrency guidance from `hermes-llm`."""
    store_mod, _ = _services()
    import importlib
    root = _state["root"]
    now = time.time() if now is None else now
    if interest:
        _touch_advisory_interest()
    reg = _registry()
    scope = _local_gateway(reg)
    pacing, st_body, accounts = _read_effective_pacing(store_mod, root)
    p_mode = str(pacing.get("mode") or "auto_budget")
    ref_s = store_mod.reference_rate_per_s(_state["store"], now)

    rates = ((st_body or {}).get("summary") or {}).get("rates") or {}
    rate_s = round(float(rates["io_tok_per_min_1m"]) / 60.0, 2) if isinstance(rates.get("io_tok_per_min_1m"), (int, float)) else None

    burst = store_mod.burst_from_pacing(pacing, now)
    if p_mode == "pause_background":
        mode, cap_s, user_cap_s, percent = "manual", 0.0, 0.0, 100.0
        pacing_state = "off" if pacing.get("pacing_off") else "on"
    elif p_mode == "manual_cap":
        mode = "manual"
        cap_s = round(max(0, int(pacing.get("manual_tok_per_min") or 0)) / 60.0, 2)
        user_cap_s = cap_s
        if isinstance(pacing.get("slider_percent"), (int, float)):
            percent = float(pacing["slider_percent"])
        else:
            percent = 0.0 if ref_s <= 0 else round(max(0.001, min(100.0, (1.0 - cap_s / ref_s) * 100.0)), 3)
        pacing_state = "off" if pacing.get("pacing_off") else "on"
    elif p_mode == "unlimited":
        mode, cap_s, user_cap_s, percent, pacing_state = "manual", None, None, 0.0, "off"
    else:  # auto_budget or burst
        mode, cap_s, user_cap_s, percent, pacing_state = "auto", None, None, 0.0, "on"

    holding = cap_s == 0.0 or bool(cap_s is not None and rate_s is not None and rate_s >= cap_s)
    set_at = store_mod.parse_iso_epoch(pacing.get("updated_at")) or pacing.get("set_at")
    llm_live = st_body is not None or accounts is not None

    out: Dict[str, Any] = {
        "mode": mode,
        "percent": percent,
        "cap_per_s": cap_s,
        "user_cap_per_s": user_cap_s,
        "rate_per_s": rate_s,
        "reference_per_s": ref_s,
        "holding": holding,
        "scope": scope,
        "fleet": bool(llm_live),
        "gateways": [{"name": scope, "seen": set_at is not None}],
        "set_at": set_at,
        "set_by": "hermes-llm" if llm_live else None,
        "pacing": {
            "state": pacing_state if (llm_live or set_at is not None) else "on",
            "publisher": "hermes-llm" if pacing_state == "on" else None,
            "budget_seen": True,
        },
        "burst": burst,
        "budget": {"burst_factor": burst["factor"] if burst else 1.0, "state": "ok"} if mode == "auto" else None,
        "pools": store_mod.pools_from_hermes_llm(accounts, st_body, p_mode),
        "slots": None,
        "slot_gate": None,
    }
    try:
        slots = importlib.import_module(pkg().__name__ + ".slots")
        out["slots"] = slots.payload(root, store_mod.series_path(root), out["cap_per_s"], cards=_state["cards"],
                                     now=now, interest=interest)
    except Exception:
        out["slots"] = None
    try:
        slots = importlib.import_module(pkg().__name__ + ".slots")
        cp = _control_plane(store_mod, root)
        extra = slots.control_plane_payload(_state["store"], cp, out["cap_per_s"], now) if cp else None
        if extra:
            if out["slots"]:
                for name, row in extra["gateways"].items():
                    out["slots"]["gateways"].setdefault(name, row)
            else:
                out["slots"] = extra
    except Exception:
        pass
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


# UI-only advisory cache: never persists hysteresis or alters scheduler admission.
# Value reads cross the Aurora SQL bridge; rebuilding them for each poll is costly.
_CONCURRENCY_TTL_S = 15.0
# Desktop polls can be a minute apart. A 60s stale bound makes every such
# poll cold (the previous build also took time), bypassing background refresh.
# Match the bounded series/value SWR window; the payload retains its real `at`.
_CONCURRENCY_STALE_TTL_S = 300.0
_CONCURRENCY_CACHE: dict = {}
_CONCURRENCY_CACHE_LOCK = threading.Lock()
_CONCURRENCY_FLIGHT_LOCK = threading.Lock()
_CONCURRENCY_REFRESHING: set = set()


def _refresh_concurrency_cache(key):
    with _CONCURRENCY_FLIGHT_LOCK:
        with _CONCURRENCY_CACHE_LOCK:
            hit = _CONCURRENCY_CACHE.get(key)
            if hit is not None and time.monotonic() - hit[0] < _CONCURRENCY_TTL_S:
                return hit[1]
        payload = concurrency_payload()
        with _CONCURRENCY_CACHE_LOCK:
            _CONCURRENCY_CACHE[key] = (time.monotonic(), payload)
            _evict_oldest_locked(_CONCURRENCY_CACHE, _CACHE_MAX)
        return payload


def _get_concurrency_cached():
    _services()
    key = _throttle_cache_key()
    with _CONCURRENCY_CACHE_LOCK:
        hit = _CONCURRENCY_CACHE.get(key)
        age = time.monotonic() - hit[0] if hit is not None else float("inf")
        if hit is not None and age < _CONCURRENCY_TTL_S:
            return hit[1]
        stale = hit[1] if hit is not None and age < _CONCURRENCY_STALE_TTL_S else None
        launch = stale is not None and key not in _CONCURRENCY_REFRESHING
        if launch:
            _CONCURRENCY_REFRESHING.add(key)
    if stale is None:
        return _refresh_concurrency_cache(key)
    if launch:
        def refresh():
            try:
                _refresh_concurrency_cache(key)
            except Exception:
                log.debug("throughput: concurrency refresh failed", exc_info=True)
            finally:
                with _CONCURRENCY_CACHE_LOCK:
                    _CONCURRENCY_REFRESHING.discard(key)
        threading.Thread(target=refresh, name="throughput-concurrency-refresh", daemon=True).start()
    return stale


@router.get("/v1/concurrency")
async def get_concurrency() -> Dict[str, Any]:
    note_interest()
    try:
        return await asyncio.to_thread(_get_concurrency_cached)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def set_cap(cap_per_min: Any) -> Dict[str, Any]:
    """Set fleet token cap in tokens/min (`None` restores `auto_budget` unless pacing was toggled off)."""
    if cap_per_min is not None and (isinstance(cap_per_min, bool) or not isinstance(cap_per_min, (int, float))
                                    or cap_per_min != cap_per_min or not 0 <= cap_per_min < 1e12):
        raise ValueError("cap_per_min must be a number of tokens per minute >= 0, or null for no cap")
    store_mod, _ = _services()
    root = _state["root"]
    pacing, _, _ = _read_effective_pacing(store_mod, root)
    pacing_off = pacing.get("mode") == "unlimited" or bool(pacing.get("pacing_off"))
    payload = store_mod.pacing_for_cap(cap_per_min, pacing_off=pacing_off)
    _write_effective_pacing(store_mod, root, payload, extra={"slider_percent": None, "pacing_off": pacing_off})
    return _refresh_throttle_cache(bump_gen=True)


def set_throttle(percent: Any) -> Dict[str, Any]:
    if isinstance(percent, bool) or not isinstance(percent, (int, float)) or not 0 <= percent <= 100:
        raise ValueError("percent must be a number from 0 to 100")
    store_mod, _ = _services()
    root = _state["root"]
    now = time.time()
    pacing, _, _ = _read_effective_pacing(store_mod, root)
    pacing_off = pacing.get("mode") == "unlimited" or bool(pacing.get("pacing_off"))
    ref_s = store_mod.reference_rate_per_s(_state["store"], now)
    payload = store_mod.pacing_for_throttle(float(percent), pacing_off=pacing_off, ref_per_s=ref_s)
    _write_effective_pacing(store_mod, root, payload, extra={"slider_percent": float(percent), "pacing_off": pacing_off})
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
    return (str(_state.get("root") or ""), os.environ.get("HERMES_LLM_URL") or "")


def _refresh_throttle_cache(*, bump_gen: bool = False, interest: bool | None = None) -> Dict[str, Any]:
    global _THROTTLE_GEN
    key = _throttle_cache_key()
    with _THROTTLE_CACHE_LOCK:
        if bump_gen:
            _THROTTLE_GEN += 1
        start_gen = _THROTTLE_GEN
    payload = throttle_payload() if interest is None else throttle_payload(interest=interest)
    with _THROTTLE_CACHE_LOCK:
        if _THROTTLE_GEN == start_gen:
            _THROTTLE_CACHE[key] = (time.monotonic(), payload, True, (0, 0))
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
    stale_hit: Dict[str, Any] | None = None
    with _THROTTLE_CACHE_LOCK:
        hit = _THROTTLE_CACHE.get(key)
        if hit is not None:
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
        if "cap_per_min" in body:
            return await asyncio.to_thread(set_cap, body.get("cap_per_min"))
        return await asyncio.to_thread(set_throttle, body.get("percent"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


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
    store_mod, _ = _services()
    root = _state["root"]
    pacing, _, _ = _read_effective_pacing(store_mod, root)
    if str(pacing.get("mode") or "auto_budget") in ("manual_cap", "pause_background", "unlimited"):
        raise BurstRefused("cannot raise a manual or disabled budget limit; switch to Budget first")
    now = time.time()
    until_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + hours * 3600.0))
    _write_effective_pacing(
        store_mod,
        root,
        {"mode": "burst", "burst_multiplier": factor, "burst_duration_sec": hours * 3600.0},
        extra={"burst_until": until_iso, "pacing_off": False},
    )
    return _refresh_throttle_cache(bump_gen=True)


def clear_burst() -> Dict[str, Any]:
    store_mod, _ = _services()
    root = _state["root"]
    _write_effective_pacing(store_mod, root, {"mode": "auto_budget"}, extra={"burst_until": None, "pacing_off": False})
    return _refresh_throttle_cache(bump_gen=True)


def set_pacing(on: Any) -> Dict[str, Any]:
    if not isinstance(on, bool):
        raise ValueError("on must be true or false")
    store_mod, _ = _services()
    root = _state["root"]
    _write_effective_pacing(
        store_mod,
        root,
        {"mode": "auto_budget" if on else "unlimited"},
        extra={"pacing_off": not on, "slider_percent": None, "burst_until": None},
    )
    return _refresh_throttle_cache(bump_gen=True)


@router.put("/v1/throttle/pacing")
async def put_pacing(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(set_pacing, body.get("on"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/v1/throttle/burst")
async def put_burst(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(set_burst, body.get("factor"), body.get("hours"))
    except BurstRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/v1/throttle/burst")
async def delete_burst() -> Dict[str, Any]:
    return await asyncio.to_thread(clear_burst)


HISTORY_CACHE_S = 60.0
_history_lock = threading.Lock()
_history_cache: Dict[str, tuple] = {}


def cached_history(store, key_id: str, now: float, clock=time.monotonic) -> Dict[str, Any]:
    store_mod, _ = _services()
    with _history_lock:
        hit = _history_cache.get(key_id)
        if hit is not None and 0 <= clock() - hit[0] < HISTORY_CACHE_S:
            return hit[1]
        value = store_mod.provider_history(store, now)
        _history_cache[key_id] = (clock(), value)
        return value


def budget_payload(factor: float | None = None, hours: float | None = None, now: float | None = None,
                   projection_only: bool = False) -> Dict[str, Any]:
    """Subscription pool overview, 7d provider spend history, and burst projection from `hermes-llm`."""
    store_mod, _ = _services()
    root = _state["root"]
    now = time.time() if now is None else now
    pacing, st_body, accounts = _read_effective_pacing(store_mod, root)
    return store_mod.build_budget_overview(
        pacing,
        st_body,
        accounts,
        lambda: cached_history(_state["store"], str(store_mod.series_path(root)), now),
        now=now,
        factor=factor,
        hours=hours,
        projection_only=projection_only,
    )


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
