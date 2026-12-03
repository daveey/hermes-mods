"""REST API for the repo-loop plugin (loaded by the dashboard / Desktop serve process).

GET /v1/loops            registry + per-loop live counts (one /v1/lanes read)
GET /v1/view?lane=<n>    RepoLoopView v1 for one lane (cached 10 s, single-flight)

Read-only. Control-plane access goes through plugins/aurora_cp.py; with no control plane configured both routes
answer 200 with ``available: false`` so the page can show its empty state.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()
PLUGIN_DIR = Path(__file__).resolve().parents[1]
PKG = "repo_loop_plugin"


@lru_cache(maxsize=1)
def pkg():
    """Load the plugin package under a fixed name so its relative imports resolve."""
    with sys.__dict__.setdefault("_hermes_mods_load_lock", threading.RLock()):
        if PKG in sys.modules:
            return sys.modules[PKG]
        spec = importlib.util.spec_from_file_location(PKG, PLUGIN_DIR / "__init__.py",
                                                      submodule_search_locations=[str(PLUGIN_DIR)])
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[PKG] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(PKG, None)
            raise
        return mod


def _sub(name: str):
    import importlib
    return importlib.import_module(f"{pkg().__name__}.{name}")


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


def home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except ImportError:
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")).expanduser()


@lru_cache(maxsize=1)
def _cp():
    return _load_helper_vars(PLUGIN_DIR.parent / "aurora_cp.py")


def getter():
    """Return ``getter(path, params)`` bound to the configured control plane, or None when not configured."""
    cp = _cp()
    cfg = cp["config"](home(), enable_keys=("HERMES_AURORA_PRIMARY", *cp["DEFAULT_ENABLE_KEYS"]))
    if cfg is None:
        return None
    base_url, token = cfg

    def get(path: str, params: Optional[dict] = None) -> dict:
        return cp["get"](base_url, token, path, params, timeout=8.0)

    return get


_cache_lock = threading.Lock()
_cache: dict[str, Any] = {}


def cache():
    with _cache_lock:
        if "view" not in _cache:
            _cache["view"] = _sub("service").ViewCache()
        return _cache["view"]


@router.get("/v1/loops")
def loops() -> dict:
    loops_ = _sub("registry").discover(home())
    get = getter()
    if get is None:
        return {"available": False, "reason": "control plane not configured", "loops": loops_,
                "lanes_without_loop": []}
    lanes = (get("/v1/lanes", None) or {}).get("lanes") or []
    by_name = {x.get("name"): x for x in lanes if isinstance(x, dict)}
    for lp in loops_:
        ln = by_name.get(lp["lane"]) or {}
        lp.update({"running": ln.get("running"), "ready": ln.get("ready"), "blocked": ln.get("blocked"),
                   "max": ln.get("max_concurrent_runs"), "paused": ln.get("paused"),
                   "status": "missing_lane" if not ln else ("paused" if ln.get("paused") else "active")})
    have = {lp["lane"] for lp in loops_}
    return {"available": True, "loops": loops_,
            "lanes_without_loop": sorted(n for n in by_name if n and n not in have)}


@router.get("/v1/view")
def view(lane: str = Query(..., min_length=1, max_length=200)) -> dict:
    get = getter()
    if get is None:
        return {"available": False, "reason": "control plane not configured", "lane": lane}
    service = _sub("service")
    loop = next((x for x in _sub("registry").discover(home()) if x["lane"] == lane), None)
    try:
        return cache().get(lane, lambda: service.build(get, lane, loop=loop, now=time.time()))
    except service.LaneNotFound:
        raise HTTPException(status_code=404, detail=f"unknown lane: {lane}")
