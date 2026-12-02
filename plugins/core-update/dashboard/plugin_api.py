"""GET /api/plugins/core-update/{status,version,ping}, POST /{restart,update,blocker}."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, Tuple

from fastapi import APIRouter, Body

router = APIRouter()
_CORE = Path(__file__).resolve().parents[1] / "core.py"
_VERSION = _CORE.with_name("version.py")
_CORE_LOCK = threading.Lock()
_VERSION_LOCK = threading.Lock()
_VIEW_TTL_S = 5.0
_VIEW_LOCK = threading.Lock()
_VIEW_CACHE: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}
_VIEW_INFLIGHT: Dict[Tuple[Any, ...], Tuple[threading.Event, list]] = {}


def _load_published(key: str, path: Path):
    load_key = f"_{key}__loading"
    spec = importlib.util.spec_from_file_location(load_key, path)
    mod = importlib.util.module_from_spec(spec)
    with sys.__dict__.setdefault("_hermes_mods_load_lock", threading.RLock()):
        mod._hermes_loading = True
        _prev_mod = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            mod.__dict__.pop("_hermes_loading", None)
            if _prev_mod is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = _prev_mod
    mod.__name__ = key
    for obj in list(mod.__dict__.values()):
        if getattr(obj, "__module__", None) == load_key:
            try:
                obj.__module__ = key
            except (AttributeError, TypeError):
                pass
    sys.modules[key] = mod
    return mod


def _core():
    # Only loading/publication is serialized, never status or restart work.
    with _CORE_LOCK:
        # keyed on mtime so edits to core.py apply without a backend restart
        key = f"_core_update_core_{int(_CORE.stat().st_mtime_ns)}"
        mod = sys.modules.get(key)
        if mod is None:
            mod = _load_published(key, _CORE)
        return mod


def _version():
    # Cached by mtime (matching _core) so 2s polls never re-exec version.py.
    with _VERSION_LOCK:
        key = f"_core_update_version_{int(_VERSION.stat().st_mtime_ns)}"
        mod = sys.modules.get(key)
        if mod is None:
            mod = _load_published(key, _VERSION)
        return mod


def _stat_sig(path: Path) -> Tuple[int, int]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _version_cache_key(ver_mod) -> Tuple[Any, ...] | None:
    if not getattr(ver_mod, "__file__", None):
        return None  # test double / SimpleNamespace: never cache
    try:
        core = ver_mod._core()
        home = core.hermes_home()
        inst_root = ver_mod.installation_root(home)
        root = core.running_checkout()
        state_dir = core.state_dir(inst_root)
    except Exception:
        return None
    git_dir = root / ".git"
    stamp = (
        _stat_sig(state_dir / "hub-update.json"),
        _stat_sig(state_dir / "waiter.json"),
        _stat_sig(inst_root / "cache" / "core-update-force.json"),
        _stat_sig(inst_root / "cache" / "core-update-progress.json"),
        _stat_sig(git_dir / "HEAD"),
        _stat_sig(git_dir / "packed-refs"),
        _stat_sig(git_dir / "refs" / "heads" / "main"),
        _stat_sig(git_dir / "refs" / "remotes" / "origin" / "main"),
    )
    return (id(ver_mod), str(inst_root), str(root), stamp)


def _invalidate_version_cache() -> None:
    with _VIEW_LOCK:
        _VIEW_CACHE.clear()


@router.get("/version")
def version() -> Dict[str, Any]:
    ver_mod = _version()
    cache_key = _version_cache_key(ver_mod)
    if cache_key is None or _VIEW_TTL_S <= 0:
        return ver_mod.view()

    now = time.monotonic()
    with _VIEW_LOCK:
        cached = _VIEW_CACHE.get(cache_key)
        if cached is not None and now - cached[0] < _VIEW_TTL_S:
            return copy.deepcopy(cached[1])
        flight = _VIEW_INFLIGHT.get(cache_key)
        leader = flight is None
        if leader:
            flight = (threading.Event(), [])
            _VIEW_INFLIGHT[cache_key] = flight

    if not leader:
        flight[0].wait(timeout=30.0)
        if flight[1]:
            kind, payload = flight[1][0]
            if kind == "err":
                raise payload
            return copy.deepcopy(payload)
        return ver_mod.view()

    try:
        result = ver_mod.view()
    except BaseException as exc:
        flight[1].append(("err", exc))
        with _VIEW_LOCK:
            _VIEW_INFLIGHT.pop(cache_key, None)
        flight[0].set()
        raise

    flight[1].append(("ok", result))
    with _VIEW_LOCK:
        _VIEW_INFLIGHT.pop(cache_key, None)
        # Keep cache bounded to recent entries (profile count is tiny).
        if len(_VIEW_CACHE) >= 32:
            _VIEW_CACHE.clear()
        _VIEW_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(result))
    flight[0].set()
    return result


@router.post("/update")
def update() -> Dict[str, Any]:
    _invalidate_version_cache()
    try:
        return _version().update_now()
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": str(exc)}


@router.post("/blocker")
def blocker(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    _invalidate_version_cache()
    try:
        return _version().resolve_blocker(payload)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": str(exc)}


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 3}


@router.get("/status")
def status() -> Dict[str, Any]:
    try:
        return _core().status()
    except Exception as exc:  # fail open: the chip just hides
        return {"state": "unavailable", "error": str(exc)[:200]}


@router.post("/restart")
def restart() -> Dict[str, Any]:
    _invalidate_version_cache()
    return _core().restart()
