"""Mounted at /api/plugins/topic-shift.

POST /check  {session_id, text}           -> {shift, confidence, label, reason, title} | {shift:false, skipped}
POST /brief  {session_id, text, profile?} -> {brief, title, cwd, profile, seeded}
Read-only on state.db; one auxiliary-model call per request.
"""
import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel


def _core():
    """core.py, reloaded when the file changes (edits apply without a backend restart)."""
    name = "_topic_shift_core"
    path = Path(__file__).resolve().parents[1] / "core.py"
    mtime = path.stat().st_mtime
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False) or getattr(mod, "__file__", None) != str(path) or getattr(mod, "_mtime", None) != mtime:
        import threading as _hermes_threading
        with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False) or getattr(mod, "__file__", None) != str(path) or getattr(mod, "_mtime", None) != mtime:
                spec = importlib.util.spec_from_file_location(name, path)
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
                setattr(mod, "_mtime", mtime)
    return mod


class CheckBody(BaseModel):
    session_id: str
    text: str


class BriefBody(BaseModel):
    session_id: str
    text: str
    profile: str = ""


def create_router(llm=None, db_path=None):
    """Use the auxiliary LLM; no vendor screen runs before it."""
    router = APIRouter()

    def _llm():
        return llm or _core().aux_llm

    @router.get("/ping")
    def ping():
        return {"ok": True}

    @router.post("/check")
    def check(body: CheckBody):  # sync: FastAPI runs it in the threadpool
        return _core().classify(body.session_id, body.text, _llm(), db_path)

    @router.post("/brief")
    def make_brief(body: BriefBody):
        core = _core()
        out = core.brief(body.session_id, body.text, _llm(), db_path)
        profile = body.profile or out.get("profile") or "default"
        out["seeded"] = core.seeded_message(body.session_id, profile, out.get("title", ""), out.get("brief", ""), body.text)
        return out

    return router


router = create_router()
