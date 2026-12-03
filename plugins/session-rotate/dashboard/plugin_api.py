"""Mounted at /api/plugins/session-rotate.

GET  /ping -> {ok: true, api: 1}
GET  /v1/status?session_id=...&profile=... -> read-only context ratio + pre-staged handoff readiness (zero LLM calls)
POST /v1/handoff {session_id, profile?, force?} -> returns pre-staged active continuation brief (or synthesizes on demand)
POST /v1/rotated {session_id, child_session_id, profile?, title?} -> records rotation in parent ledger
"""
from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

API_VERSION = 1


def _core():
    name = "_session_rotate_core"
    path = Path(__file__).resolve().parents[1] / "core.py"
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False) or getattr(mod, "__file__", None) != str(path):
        with sys.__dict__.setdefault("_hermes_mods_load_lock", threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False) or getattr(mod, "__file__", None) != str(path):
                spec = importlib.util.spec_from_file_location(name, path)
                assert spec and spec.loader
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True  # type: ignore[attr-defined]
                prev = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = prev
                    raise
                finally:
                    mod.__dict__.pop("_hermes_loading", None)
    return mod


def _live_usage_for(session_id: str, home: Optional[Path] = None) -> Optional[dict[str, Any]]:
    reg = sys.modules.get("_session_rotate_live_state")
    homes = getattr(reg, "homes", None)
    if not isinstance(homes, dict):
        return None
    root = home or _core().hermes_home()
    try:
        key = str(Path(root).resolve())
    except OSError:
        key = str(root)
    bucket = homes.get(key)
    if not isinstance(bucket, dict) or "lock" not in bucket:
        return None
    with bucket["lock"]:
        entry = (bucket.get("usage") or {}).get(session_id)
        return dict(entry) if isinstance(entry, dict) else None


class HandoffBody(BaseModel):
    session_id: str
    profile: str = ""
    force: bool = False


class RotatedBody(BaseModel):
    session_id: str
    child_session_id: str
    profile: str = ""
    title: str = ""


def create_router(llm=None, db_path: Optional[Path] = None, home: Optional[Path] = None) -> APIRouter:
    router = APIRouter()

    @router.get("/ping")
    def ping():
        return {"ok": True, "api": API_VERSION}

    @router.get("/v1/status")
    def get_status(session_id: str = Query(""), profile: str = Query("")):
        core = _core()
        if not session_id:
            return {"ok": False, "api": API_VERSION, "error": "session_id required"}
        live = _live_usage_for(session_id, home=home)
        out = core.session_status(
            session_id,
            profile=profile,
            home=home,
            db_path=db_path,
            live_usage=live,
        )
        out["api"] = API_VERSION
        return out

    @router.post("/v1/handoff")
    def make_handoff(body: HandoffBody):
        core = _core()
        if not body.session_id:
            return {"ok": False, "error": "session_id required"}
        if not body.force:
            staged = core.read_staged_handoff(body.session_id, home=home)
            if staged:
                eff_prof = (body.profile or staged.get("profile") or "default").strip() or "default"
                out = dict(staged, cached=True, profile=eff_prof)
                out["message"] = core.child_message(
                    staged["brief"],
                    body.session_id,
                    eff_prof,
                    staged.get("title") or "",
                    staged.get("open_cards") or [],
                )
                return out
        live = _live_usage_for(body.session_id, home=home) or {}
        out = core.stage_handoff(
            body.session_id,
            home=home,
            db_path=db_path,
            llm=llm,
            model=str(live.get("model") or ""),
            provider=str(live.get("provider") or ""),
            profile=body.profile,
            prompt_tokens=int(live.get("prompt_tokens") or 0),
            context_length=live.get("context_length"),
        )
        if out.get("ok"):
            out["cached"] = False
        return out

    @router.post("/v1/rotated")
    def mark_rotated(body: RotatedBody):
        core = _core()
        if not body.session_id or not body.child_session_id:
            return {"ok": False, "error": "session_id and child_session_id required"}
        ref = core.record_rotated(
            body.session_id,
            body.child_session_id,
            profile=body.profile or "default",
            title=body.title,
            home=home,
        )
        return {"ok": True, "ref": ref}

    return router


router = create_router()
