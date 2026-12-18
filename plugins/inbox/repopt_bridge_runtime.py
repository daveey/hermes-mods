"""Repoptimizer bridge: runtime.

Loaded privately by repopt_bridge to preserve its per-instance namespace.
Cross-component names are resolved in that facade, including monkeypatches.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse

log = logging.getLogger("inbox.repopt_bridge")

_TTL_S = 35.0
_STALE_TTL_S = 600.0
_PORTFOLIO_ENRICH_MAX_WORKERS = 2
_PORTFOLIO_BG_EXPIRED_BUDGET = 1
_CP_VIEW_GET_TIMEOUT_S = 15.0
_AURORA_CP_PATH = Path(__file__).resolve().parents[1] / "aurora_cp.py"

_HELPER_LOCK = threading.Lock()
_HELPER_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}

_REPOPT_LOCK = threading.Lock()
_REPOPT_STAMP: Optional[tuple[str, int]] = None

_CACHE_LOCK = threading.Lock()
_CACHE_GEN = 0
_LIST_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_VIEW_CACHE: dict[tuple[str, str, Optional[str]], tuple[float, dict[str, Any]]] = {}
_VIEW_LAST_ERROR: dict[tuple[str, str, Optional[str]], str] = {}
_BG_VIEW_ATTEMPT_AT: dict[tuple[str, str, Optional[str]], float] = {}
_FORCED_LIST_READS = None
_SHARED_CP_POOL: Optional[ThreadPoolExecutor] = None
_PORTFOLIO_ENRICH_POOL: Optional[ThreadPoolExecutor] = None
_CP_PREFETCH_POOL: Optional[ThreadPoolExecutor] = None


def _bridge_pool(attr: str, max_workers: int, prefix: str) -> ThreadPoolExecutor:
    g = globals()
    pool = g.get(attr)
    if pool is not None:
        return pool
    with _CACHE_LOCK:
        pool = g.get(attr)
        if pool is None:
            pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=prefix)
            g[attr] = pool
        return pool


def _forced_list_reads():
    # Each facade owns its coalescer, just like its caches and per-key locks.
    global _FORCED_LIST_READS
    with _HELPER_LOCK:
        if _FORCED_LIST_READS is None:
            _FORCED_LIST_READS = SimpleNamespace(**_load_helper_vars(
                Path(__file__).with_name("forced_coalesce.py")))
        return _FORCED_LIST_READS


_LIST_REFRESHING: set[str] = set()
_VIEW_REFRESHING: set[tuple[str, str, Optional[str]]] = set()
_ROLE_MIX_STALE_TTL_S = 300.0
_ROLE_MIX_LAST_GOOD: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_INFLIGHT_GUARD = threading.Lock()
_LIST_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}
_VIEW_INFLIGHT_LOCKS: dict[tuple[str, str, Optional[str]], threading.Lock] = {}
_GATEWAY_HEALTH_TTL_S = 30.0
_GATEWAY_HEALTH_CACHE: Optional[tuple[float, Optional[dict[str, Any]]]] = None


def _key_lock(table: dict[Any, threading.Lock], key: Any) -> threading.Lock:
    with _INFLIGHT_GUARD:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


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


def _aurora_cp():
    return _aurora_cp_env_helper()


def _aurora_cp_env_helper():
    """Real ``plugins/aurora_cp.py`` namespace (env resolution); not replaced by CP-client test fakes."""
    key = str(_AURORA_CP_PATH)
    with _HELPER_LOCK:
        st = _AURORA_CP_PATH.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        mod = SimpleNamespace(**_load_helper_vars(_AURORA_CP_PATH))
        _HELPER_CACHE[key] = (stamp, mod)
        return mod


def _has_repopt_submodules(mod: Any) -> bool:
    if mod is None:
        return False
    try:
        lv = getattr(mod, "loop_view", None) or importlib.import_module("repoptimizer.loop_view")
        tl = getattr(mod, "telemetry", None) or importlib.import_module("repoptimizer.telemetry")
        return hasattr(lv, "build_unified_view") and hasattr(tl, "collect_snapshot")
    except Exception:
        return False


def _max_py_mtime_ns(pkg_dir: Path) -> int:
    """Return the newest `st_mtime_ns` across `*.py` files under `pkg_dir` (0 if unreadable)."""
    max_ns = 0
    try:
        for root, dirs, files in os.walk(pkg_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__" and not d.startswith(".")]
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                try:
                    ns = os.stat(os.path.join(root, fname)).st_mtime_ns
                    if ns > max_ns:
                        max_ns = ns
                except OSError:
                    continue
    except OSError:
        pass
    return max_ns


def _load_repoptimizer_from_pkg(pkg_dir: Path, init_py: Path) -> Optional[Any]:
    """Purge `repoptimizer*` from `sys.modules` and load fresh from `pkg_dir`, restoring on failure."""
    spec = importlib.util.spec_from_file_location(
        "repoptimizer",
        str(init_py),
        submodule_search_locations=[str(pkg_dir)],
    )
    if spec is None or spec.loader is None:
        return None
    saved = {
        k: v
        for k, v in list(sys.modules.items())
        if k == "repoptimizer" or k.startswith("repoptimizer.")
    }
    for k in saved:
        sys.modules.pop(k, None)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["repoptimizer"] = mod
    try:
        spec.loader.exec_module(mod)
        if _has_repopt_submodules(mod):
            return mod
    except Exception:
        log.debug("repopt_bridge: failed loading repoptimizer from %s", init_py, exc_info=True)
    for k in [k for k in list(sys.modules) if k == "repoptimizer" or k.startswith("repoptimizer.")]:
        sys.modules.pop(k, None)
    sys.modules.update(saved)
    return None


def _load_repoptimizer():
    """Dynamically load `repoptimizer` from sys.path or local checkouts, hot-reloading on `.py` mtime advance."""
    global _REPOPT_STAMP
    with _REPOPT_LOCK:
        existing = sys.modules.get("repoptimizer")
        if existing is None and "repoptimizer" not in sys.modules:
            try:
                import repoptimizer as imported  # type: ignore[import-not-found]
                existing = imported
            except Exception:
                existing = None

        configured_env_pkg: Optional[Path] = None
        env_override_pkg: Optional[Path] = None
        raw_env_src = os.environ.get("REPOPT_SRC")
        if raw_env_src:
            configured_env_pkg = Path(raw_env_src).expanduser() / "repoptimizer"
            try:
                if (configured_env_pkg / "__init__.py").is_file():
                    env_override_pkg = configured_env_pkg
            except OSError:
                env_override_pkg = None

        if existing is not None:
            existing_file = getattr(existing, "__file__", None)
            if not existing_file:
                if env_override_pkg is None and _has_repopt_submodules(existing):
                    return existing
            else:
                existing_pkg = Path(existing_file).parent
                is_configured_env_pkg = (
                    configured_env_pkg is not None and existing_pkg == configured_env_pkg
                )
                same_as_env = (
                    is_configured_env_pkg
                    or env_override_pkg is None
                    or existing_pkg == env_override_pkg
                )
                if same_as_env:
                    cur_mtime = _max_py_mtime_ns(existing_pkg)
                    if _REPOPT_STAMP is None and _has_repopt_submodules(existing):
                        _REPOPT_STAMP = (str(existing_pkg), cur_mtime)
                        return existing
                    if _REPOPT_STAMP is not None:
                        prev_dir, prev_mtime = _REPOPT_STAMP
                        if (
                            str(existing_pkg) == prev_dir
                            and cur_mtime <= prev_mtime
                            and _has_repopt_submodules(existing)
                        ):
                            return existing
                        init_py = existing_pkg / "__init__.py"
                        can_reload = False
                        try:
                            can_reload = init_py.is_file()
                        except OSError:
                            can_reload = False
                        if can_reload:
                            reloaded = _load_repoptimizer_from_pkg(existing_pkg, init_py)
                            if reloaded is not None:
                                _REPOPT_STAMP = (str(existing_pkg), cur_mtime)
                                invalidate_cache()
                                return reloaded
                            if _has_repopt_submodules(existing):
                                return existing
                            if is_configured_env_pkg:
                                return None
                        elif is_configured_env_pkg:
                            return existing if _has_repopt_submodules(existing) else None

        candidates = [
            raw_env_src,
            str(Path.home() / "code" / "repoptimizer" / "src"),
            "/home/ubuntu/code/repoptimizer/src",
            "/Users/daveey/code/repoptimizer/src",
        ]
        seen: set[str] = set()
        for raw in candidates:
            if not raw:
                continue
            src_str = str(Path(raw).expanduser())
            if src_str in seen:
                continue
            seen.add(src_str)
            pkg_dir = Path(src_str) / "repoptimizer"
            init_py = pkg_dir / "__init__.py"
            try:
                if not init_py.is_file():
                    continue
            except OSError:
                # These are optional discovery candidates, not owned state.
                # Older pathlib versions propagate EACCES instead of False.
                log.debug("repopt_bridge: cannot inspect candidate %s", init_py, exc_info=True)
                continue
            cur_mtime = _max_py_mtime_ns(pkg_dir)
            had_prior = _REPOPT_STAMP is not None or existing is not None
            mod = _load_repoptimizer_from_pkg(pkg_dir, init_py)
            if mod is not None:
                stamp_changed = _REPOPT_STAMP != (str(pkg_dir), cur_mtime)
                _REPOPT_STAMP = (str(pkg_dir), cur_mtime)
                if had_prior and stamp_changed:
                    invalidate_cache()
                return mod
        if existing is not None:
            existing_file = getattr(existing, "__file__", None)
            matches_env = env_override_pkg is None or (
                bool(existing_file) and Path(existing_file).parent == env_override_pkg
            )
            if matches_env and _has_repopt_submodules(existing):
                return existing
        return None


def _code_root() -> Path:
    return Path.home() / "code"


def _cp_config(hermes_home: Path) -> Optional[tuple[str, str]]:
    cp = _aurora_cp()
    home = Path(hermes_home).expanduser()
    cfg = cp.config(home)
    if cfg is not None:
        return cfg
    if home.parent.name == "profiles":
        return cp.config(home.parent.parent)
    return None


def _cp_getter(base_url: str, token: str):
    cp = _aurora_cp()

    def _get(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return cp.get(base_url, token, path, params=params, timeout=_CP_VIEW_GET_TIMEOUT_S)

    return _get


def _cp_request(
    base_url: str,
    token: str,
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    body: Any = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    cp = _aurora_cp()
    return cp.request_json(base_url, token, method, path, params=params, body=body, timeout=timeout)


def _cp_put_or_create_lane(
    base_url: str,
    token: str,
    lane_name: str,
    body: dict[str, Any],
    *,
    method: str = "PUT",
    subpath: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Write `/v1/lanes/{lane_name}{subpath}`, auto-bootstrapping via `POST /v1/lanes` on HTTP 404."""
    target_path = f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}{subpath}"
    try:
        return _cp_request(base_url, token, method, target_path, body=body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        exc.close()
    actor = str(body.get("actor") or "operator:desktop").strip() or "operator:desktop"
    try:
        _cp_request(
            base_url,
            token,
            "POST",
            "/v1/lanes",
            body={"name": lane_name, "actor": actor},
            timeout=timeout,
        )
    except urllib.error.HTTPError as post_exc:
        if post_exc.code != 409:
            raise
        post_exc.close()
    return _cp_request(base_url, token, method, target_path, body=body, timeout=timeout)


def _opt_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(val)
        return iv if iv >= 0 else None
    except (TypeError, ValueError):
        return None


def invalidate_cache(lane: Optional[str] = None) -> None:
    """Clear TTL cache entries (all entries if `lane` is None, else list + matching lane views)."""
    global _GATEWAY_HEALTH_CACHE, _CACHE_GEN
    # Match discovery -> cache lock order; a mutation must invalidate a scan
    # already in progress, not let it repopulate stale configuration afterward.
    with _DISCOVERY_LOCK:
        _DISCOVERY_CACHE.clear()
    with _CACHE_LOCK:
        _CACHE_GEN += 1
        _LIST_CACHE.clear()
        _UNCONF_SCAN_CACHE.clear()
        if lane is None:
            _VIEW_CACHE.clear()
            _VIEW_LAST_ERROR.clear()
            _BG_VIEW_ATTEMPT_AT.clear()
            _ROLE_MIX_LAST_GOOD.clear()
            _GATEWAY_HEALTH_CACHE = None
        else:
            for k in [k for k in _VIEW_CACHE if k[1] == lane]:
                _VIEW_CACHE.pop(k, None)
            for k in [k for k in _VIEW_LAST_ERROR if k[1] == lane]:
                _VIEW_LAST_ERROR.pop(k, None)
            for k in [k for k in _BG_VIEW_ATTEMPT_AT if k[1] == lane]:
                _BG_VIEW_ATTEMPT_AT.pop(k, None)
            for rk in [k for k in _ROLE_MIX_LAST_GOOD if k[2] == lane]:
                _ROLE_MIX_LAST_GOOD.pop(rk, None)
