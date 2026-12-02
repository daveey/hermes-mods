"""GET /api/plugins/hub-status/{ping,status,events} (see ../core.py).

Loading this router starts the transition sampler (one per HERMES_HOME across backends, by flock)."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter

router = APIRouter()
_CORE = Path(__file__).resolve().parents[1] / "core.py"
_KEY = "_hub_status_core"


def _core():
    mod = sys.modules.get(_KEY)
    if mod is None or getattr(mod, "_hermes_loading", False):
        import threading as _hermes_threading
        with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            mod = sys.modules.get(_KEY)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(_KEY, _CORE)
                mod = importlib.util.module_from_spec(spec)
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
    return mod


if not os.environ.get("HUB_STATUS_NO_SAMPLER"):  # tests load the router without touching a real home
    try:
        _core()._SAMPLER.ensure()
    except Exception:  # never block the backend from loading
        pass

RANGES = {"10m": 600, "1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 1}


@router.get("/status")
def status() -> Dict[str, Any]:
    core = _core()
    if not os.environ.get("HUB_STATUS_NO_SAMPLER"):
        core._SAMPLER.ensure()
    return core.status()


@router.get("/events")
def events(range: str = "1h") -> Dict[str, Any]:  # noqa: A002 - query name
    return _core().events(RANGES.get(range, RANGES["1h"]))
