"""session-rotate agent half:
- ``post_api_request``: records exact API prompt token usage + context_length in memory (<0.05 ms, no I/O).
- ``post_llm_call``: when an interactive session reaches >=75% of its compaction threshold, spawns a
  background daemon thread (copying ContextVars) to pre-stage an active continuation handoff brief on disk.
- ``pre_llm_call``: on a rotated child session's first turn, links the parent's open Kanban cards to the
  child chat; on an already-rotated parent's turn, injects a one-time pointer to the continuation session.
"""
from __future__ import annotations

import contextvars
import importlib.util
import logging
import os
import sys
import threading
import types
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

_LIVE_KEY = "_session_rotate_live_state"
_INTERACTIVE_PLATFORMS = frozenset({"desktop", "local", "tui", "cli", "gui", "acp"})
_MAX_TRACKED_SESSIONS = 256


def _core():
    name = "_session_rotate_core"
    path = Path(__file__).resolve().parent / "core.py"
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


def _live_state(home: Optional[Path] = None) -> dict[str, Any]:
    """Process-wide state preserved across plugin hot-reloads, keyed by resolved HERMES_HOME."""
    reg = sys.modules.get(_LIVE_KEY)
    if reg is None or not isinstance(getattr(reg, "homes", None), dict):
        reg = types.ModuleType(_LIVE_KEY)
        reg.__dict__["homes"] = {}
        sys.modules[_LIVE_KEY] = reg
    root = home or _core().hermes_home()
    try:
        key = str(Path(root).resolve())
    except OSError:
        key = str(root)
    bucket = reg.__dict__["homes"].setdefault(key, {})
    bucket.setdefault("lock", threading.Lock())
    bucket.setdefault("usage", {})
    bucket.setdefault("inflight", set())
    return bucket


def get_live_usage(session_id: str, home: Optional[Path] = None) -> Optional[dict[str, Any]]:
    if not session_id:
        return None
    st = _live_state(home)
    with st["lock"]:
        entry = st["usage"].get(session_id)
        return dict(entry) if isinstance(entry, dict) else None


def _bg_thread(fn, *args, **kwargs) -> None:
    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(fn, *args), kwargs=kwargs, daemon=True, name="session-rotate").start()


def _eligible_interactive_session(
    session_id: str,
    platform: str,
    parent_session_id: str,
    core: Any,
) -> bool:
    if not session_id:
        return False
    plat = str(platform or "").strip().lower()
    if plat not in _INTERACTIVE_PLATFORMS:
        return False
    if parent_session_id or os.environ.get("HERMES_KANBAN_TASK"):
        return False
    if core._is_daemon_or_inbox_session(session_id):
        return False
    return True


def build(
    *,
    home: Optional[Path] = None,
    db_path: Optional[Path] = None,
    llm=None,
    sync_stage: bool = False,
):
    """Build hook callbacks (exposed for deterministic unit tests via ``sync_stage=True``)."""

    def post_api_request(
        session_id: str = "",
        platform: str = "",
        parent_session_id: str = "",
        model: str = "",
        provider: str = "",
        usage: Any = None,
        context_length: Optional[int] = None,
        message_count: int = 0,
        **_: Any,
    ) -> None:
        try:
            core = _core()
            if not _eligible_interactive_session(session_id, platform, parent_session_id, core):
                return
            tokens = core.extract_prompt_tokens(usage, None)
            if tokens <= 0:
                return
            st = _live_state(home)
            with st["lock"]:
                usage_map = st["usage"]
                usage_map[session_id] = {
                    "prompt_tokens": tokens,
                    "context_length": int(context_length) if context_length else None,
                    "model": str(model or ""),
                    "provider": str(provider or ""),
                    "message_count": int(message_count or 0),
                }
                if len(usage_map) > _MAX_TRACKED_SESSIONS:
                    oldest_key = next(iter(usage_map))
                    if oldest_key != session_id:
                        usage_map.pop(oldest_key, None)
        except Exception as exc:
            log.debug("session-rotate post_api_request: %s", exc)

    def post_llm_call(
        session_id: str = "",
        platform: str = "",
        parent_session_id: str = "",
        model: str = "",
        conversation_history: Optional[list[dict[str, Any]]] = None,
        **_: Any,
    ) -> None:
        try:
            core = _core()
            if not _eligible_interactive_session(session_id, platform, parent_session_id, core):
                return
            st = _live_state(home)
            with st["lock"]:
                if session_id in st["inflight"]:
                    return
                recorded = dict(st["usage"].get(session_id) or {})

            eff_model = str(model or recorded.get("model") or "")
            eff_provider = str(recorded.get("provider") or "")
            ctx_len = recorded.get("context_length")
            history = list(conversation_history or [])
            prompt_tokens = int(recorded.get("prompt_tokens") or 0)
            if prompt_tokens <= 0 and history:
                prompt_tokens = core.extract_prompt_tokens(None, history)
            thr_tokens, resolved_ctx = core.resolve_threshold_tokens(
                eff_model, eff_provider, context_length=ctx_len, home=home
            )
            visible_count = (
                core.count_visible_messages(history)
                if history
                else int(recorded.get("message_count") or 0)
            )
            if not core.should_prestage(session_id, prompt_tokens, thr_tokens, visible_count, home=home):
                return

            with st["lock"]:
                if session_id in st["inflight"]:
                    return
                st["inflight"].add(session_id)

            def _worker() -> None:
                try:
                    res = core.stage_handoff(
                        session_id,
                        home=home,
                        db_path=db_path,
                        llm=llm,
                        conversation_history=history,
                        model=eff_model,
                        provider=eff_provider,
                        prompt_tokens=prompt_tokens,
                        context_length=resolved_ctx,
                    )
                    if res.get("ok"):
                        log.info(
                            "session-rotate: pre-staged handoff for %s (%s/%s tokens, %.0f%%, source=%s)",
                            session_id,
                            res.get("prompt_tokens"),
                            res.get("threshold_tokens"),
                            float(res.get("ratio") or 0) * 100.0,
                            res.get("source"),
                        )
                except Exception as exc:
                    log.warning("session-rotate pre-stage failed for %s: %s", session_id, exc)
                finally:
                    with st["lock"]:
                        st["inflight"].discard(session_id)

            if sync_stage:
                _worker()
            else:
                _bg_thread(_worker)
        except Exception as exc:
            log.debug("session-rotate post_llm_call: %s", exc)

    def pre_llm_call(
        session_id: str = "",
        user_message: Any = None,
        is_first_turn: bool = False,
        **_: Any,
    ) -> Optional[dict[str, str]]:
        try:
            if not session_id:
                return None
            core = _core()
            notes: list[str] = []
            if is_first_turn and isinstance(user_message, str) and "Rotated from parent session @session:" in user_message:
                try:
                    rows = core.link_rotated_cards(session_id, user_message, home=home)
                    if rows:
                        log.info(
                            "session-rotate: linked %s to continuation %s",
                            [(r["task_id"], r["ok"]) for r in rows],
                            session_id,
                        )
                        notes.append(core.linked_note(rows))
                except Exception as exc:
                    log.warning("session-rotate card link failed for %s: %s", session_id, exc)
            rot = core.take_undelivered_rotated(session_id, home=home)
            if rot:
                notes.append(core.rotated_parent_note(rot))
            return {"context": "\n\n".join(notes)} if notes else None
        except Exception as exc:
            log.debug("session-rotate pre_llm_call: %s", exc)
            return None

    return {
        "post_api_request": post_api_request,
        "post_llm_call": post_llm_call,
        "pre_llm_call": pre_llm_call,
    }


def register(ctx) -> None:
    if getattr(ctx, "_load_abandoned", False):
        return
    hooks = build()
    for name, fn in hooks.items():
        ctx.register_hook(name, fn)
