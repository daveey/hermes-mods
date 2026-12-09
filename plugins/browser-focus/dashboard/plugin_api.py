"""GET /api/plugins/browser-focus/status, POST /show, POST /hide, and /live/* CDP streaming endpoints."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Query

router = APIRouter()
_PLUGIN_DIR = Path(__file__).resolve().parents[1]
_CORE = _PLUGIN_DIR / "__init__.py"
_LIVE_CDP = _PLUGIN_DIR / "live_cdp.py"


def _load_mod(path: Path, prefix: str):
    key = f"{prefix}_{int(path.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        import threading as _hermes_threading
        with sys.__dict__.setdefault("_hermes_mods_load_lock", _hermes_threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, path)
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
                    mod.__dict__.pop("_hermes_loading", None)
    return mod


def _core():
    return _load_mod(_CORE, "_browser_focus_core")


def _bridge():
    core = _core()
    live = _load_mod(_LIVE_CDP, "_browser_focus_live_cdp")
    return live.get_bridge(remote_cdp_fn=core.remote_cdp, agent_chromes_fn=core.agent_chromes)


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 2}


@router.get("/status")
async def status() -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(_core().status)
    except Exception as exc:  # fail open: the toggle just hides
        return {"available": False, "live_available": False, "cdp_available": False, "error": str(exc)[:200]}


@router.post("/show")
async def show() -> Dict[str, Any]:
    return await asyncio.to_thread(_core().show)


@router.post("/hide")
async def hide() -> Dict[str, Any]:
    return await asyncio.to_thread(_core().hide)


@router.get("/live/tabs")
async def live_tabs() -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(_bridge().get_tabs)
    except Exception as exc:
        return {"available": False, "tabs": [], "active_tab_id": None, "error": str(exc)[:200]}


@router.get("/live/frame")
async def live_frame(
    since: int = Query(0, ge=0),
    tab_id: Optional[str] = Query(None),
    width: int = Query(1280, ge=320, le=2560),
    height: int = Query(800, ge=240, le=1600),
    timeout: float = Query(1.5, ge=0.0, le=10.0),
) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(
            _bridge().get_frame,
            since=since,
            tab_id=tab_id,
            width=width,
            height=height,
            timeout=timeout,
        )
    except Exception as exc:
        return {
            "available": False,
            "seq": 0,
            "image": None,
            "width": width,
            "height": height,
            "url": "",
            "title": "",
            "tab_id": tab_id,
            "tabs": [],
            "error": str(exc)[:200],
        }


@router.post("/live/input")
async def live_input(payload: Dict[str, Any] = Body(default_factory=dict)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(_bridge().send_input, payload)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


@router.post("/live/stop")
async def live_stop() -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(_bridge().stop)
    except Exception as exc:
        return {"stopped": False, "error": str(exc)[:200]}
