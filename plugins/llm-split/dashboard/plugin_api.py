"""GET /api/plugins/llm-split/v1/split: ``core.snapshot`` (pools, quota share, traffic share + weights, mode).
PUT /api/plugins/llm-split/v1/split body ``{"mode": "auto"}`` or ``{"mode": "manual", "share": {pool: number, ...}}``:
writes the weights to every Hermes home on this host, answers the new snapshot; 400 on a bad body.

Loaded by path by the dashboard, outside its package: core.py is imported under a private name.
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Body, HTTPException

log = logging.getLogger("hermes.plugins.llm_split")
router = APIRouter()
_lock = threading.Lock()
NAME = "hermes_llm_split_core"

_SPLIT_TTL_S = 30.0
_SPLIT_STALE_TTL_S = 300.0
_SPLIT_CACHE_MAX = 64
_SPLIT_CACHE_LOCK = threading.Lock()
_SPLIT_GEN = 0
_SPLIT_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_SPLIT_REFRESHING: set[str] = set()


def _evict_oldest_locked(cache: dict, max_entries: int) -> None:
    while len(cache) > max_entries:
        oldest_key = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest_key, None)


def _invalidate_split_cache() -> None:
    global _SPLIT_GEN
    with _SPLIT_CACHE_LOCK:
        _SPLIT_GEN += 1
        _SPLIT_CACHE.clear()


def _refresh_split_cache(c, root: Path, key: str) -> Dict[str, Any]:
    with _SPLIT_CACHE_LOCK:
        start_gen = _SPLIT_GEN
    payload = c.snapshot(root)
    with _SPLIT_CACHE_LOCK:
        if _SPLIT_GEN == start_gen:
            _SPLIT_CACHE[key] = (time.monotonic(), payload)
            _evict_oldest_locked(_SPLIT_CACHE, _SPLIT_CACHE_MAX)
    return payload


def _schedule_split_refresh(c, root: Path, key: str) -> None:
    with _SPLIT_CACHE_LOCK:
        if key in _SPLIT_REFRESHING:
            return
        _SPLIT_REFRESHING.add(key)

    def _worker() -> None:
        try:
            _refresh_split_cache(c, root, key)
        except Exception:
            log.debug("llm-split: background split refresh failed", exc_info=True)
        finally:
            with _SPLIT_CACHE_LOCK:
                _SPLIT_REFRESHING.discard(key)

    threading.Thread(target=_worker, name="llm-split-refresh", daemon=True).start()


def _get_split_cached(c) -> Dict[str, Any]:
    root = c.hermes_root()
    key = str(Path(root).resolve())
    now = time.monotonic()
    stale_hit: Dict[str, Any] | None = None
    with _SPLIT_CACHE_LOCK:
        hit = _SPLIT_CACHE.get(key)
        if hit is not None:
            age = now - hit[0]
            if age < _SPLIT_TTL_S:
                return hit[1]
            if age < _SPLIT_STALE_TTL_S:
                stale_hit = hit[1]
    if stale_hit is not None:
        _schedule_split_refresh(c, root, key)
        return stale_hit
    return _refresh_split_cache(c, root, key)


def core():
    with _lock:
        mod = sys.modules.get(NAME)
        if mod is None:
            spec = importlib.util.spec_from_file_location(NAME, Path(__file__).resolve().parents[1] / "core.py")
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
            mod = sys.modules.setdefault(NAME, mod)
        return mod


@router.get("/ping")
def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 1}


@router.get("/v1/split")
async def get_split() -> Dict[str, Any]:
    c = core()
    return await asyncio.to_thread(_get_split_cached, c)


@router.put("/v1/split")
async def put_split(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    global _SPLIT_GEN
    c = core()
    mode = body.get("mode")
    share = body.get("share")
    root = c.hermes_root()
    key = str(Path(root).resolve())
    try:
        res = await asyncio.to_thread(c.apply, root, mode, share)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (OSError, RuntimeError) as e:
        # Preserve write/rollback diagnostics for the control's error display.
        raise HTTPException(status_code=500, detail=str(e))
    with _SPLIT_CACHE_LOCK:
        _SPLIT_GEN += 1
        _SPLIT_CACHE.clear()
        _SPLIT_CACHE[key] = (time.monotonic(), res)
        _evict_oldest_locked(_SPLIT_CACHE, _SPLIT_CACHE_MAX)
    return res
