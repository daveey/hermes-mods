"""ask-gate: interactive chat ask guard (L1 context, L2 deterministic reply gate, L3 clarify gate, L4 ledger).

Kanban worker block/ask vetting (`kanban_block`, `kanban_ask_human`, `kanban_create`) is now enforced
server-side by Aurora Control Plane and `hermes-vetter.service`.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

try:
    from . import (
        approval_adapter_loading,
        approval_reconciliation,
        chat_delivery,
        core,
        desktop_reopen,
        handoff,
        lifecycle,
        merge_ask,
        replan,
        runtime_contract,
        user_step_lifecycle,
    )
except ImportError:  # pytest/spec loading imports the hyphenated plugin dir without a parent package
    import importlib.util as _ilu
    import sys as _sys

    def _sib(name: str):
        key = "ask_gate_" + name
        if key in _sys.modules:
            return _sys.modules[key]
        spec = _ilu.spec_from_file_location(key, Path(__file__).with_name(name + ".py"))
        mod = _ilu.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return _sys.modules.setdefault(key, mod)

    core = _sib("core")
    handoff = _sib("handoff")
    lifecycle = _sib("lifecycle")
    user_step_lifecycle = _sib("user_step_lifecycle")
    approval_reconciliation = _sib("approval_reconciliation")
    approval_adapter_loading = _sib("approval_adapter_loading")
    runtime_contract = _sib("runtime_contract")
    chat_delivery = _sib("chat_delivery")
    replan = _sib("replan")
    merge_ask = _sib("merge_ask")
    desktop_reopen = _sib("desktop_reopen")

SKIP_PLATFORMS = {"cron", "kanban", "webhook", "subagent"}
# Surfaces where the typed turn is the single local user's own words. Only an answer typed there may be bound to a
# card and read from sibling chats; Slack, IRC, Telegram, API-server and other shared or relayed surfaces keep their
# answers chat-local (lineage only), since another person or a bot may have typed them.
TASK_BINDING_PLATFORMS = frozenset({"", "cli", "tui", "local", "desktop"})
DEFAULT_BOT_PROFILES = ("bb-tuner", "coach")  # cron profiles whose reports go to David and are gated like a chat reply
_SUBAGENTS: set[str] = set()                  # sessions seen with a parent_session_id (delegate_task children)
MAX_NUDGES = 2
LOG = core.TurnLog(core.shared_turn_state(str(core.home())))  # survives a mid-turn plugin reload
_LEDGER: dict[str, Any] = {}
DECISION_PREFIX = "Canonical user decision."
LLM: Any = None  # kept for cross-plugin test compatibility (coach pre_final_gate tests)


def _off() -> bool:
    return bool(os.environ.get("ASK_GATE_OFF"))


def _is_worker() -> bool:
    return bool(os.environ.get("HERMES_KANBAN_TASK"))


def _chat_eligible(session_id: str, platform: str = "") -> bool:
    return bool(session_id) and not _off() and not _is_worker() and (platform or "").lower() not in SKIP_PLATFORMS


def _bot_profiles() -> tuple[str, ...]:
    """Profiles whose cron runs are gated: ASK_GATE_BOT_PROFILES (comma list), else config ``ask_gate.bot_profiles``."""
    env = os.environ.get("ASK_GATE_BOT_PROFILES")
    if env is not None:
        return tuple(x.strip() for x in env.split(",") if x.strip())
    try:
        from hermes_cli.config import load_config_readonly  # type: ignore
        got = (load_config_readonly().get("ask_gate") or {}).get("bot_profiles")
        if isinstance(got, (list, tuple)):
            return tuple(str(x) for x in got)
    except Exception:
        pass
    return DEFAULT_BOT_PROFILES


def _profile() -> str:
    env = os.environ.get("ASK_GATE_PROFILE")
    if env:
        return env
    try:
        from hermes_cli.profiles import current_profile_name  # type: ignore
        return current_profile_name("default") or "default"
    except Exception:
        pass
    for k in ("HERMES_PROFILE_NAME", "HERMES_PROFILE"):
        if os.environ.get(k):
            return os.environ[k]
    parts = core.home().parts
    return parts[parts.index("profiles") + 1] if "profiles" in parts and parts.index("profiles") + 1 < len(parts) else "default"


def _gate_eligible(session_id: str, platform: str = "") -> bool:
    """L2 runs for chats, and for platform-cron runs of a listed bot profile. Kanban workers, subagents and every
    other cron job stay skipped (core also runs this hook for them because it is registered include_background)."""
    if not session_id or _off() or _is_worker() or session_id in _SUBAGENTS:
        return False
    if (platform or "").lower() == "cron":
        return _profile() in _bot_profiles()
    return _chat_eligible(session_id, platform)


def ledger() -> "core.Ledger":
    path = os.environ.get("ASK_GATE_LEDGER") or str(core.home() / "state" / "ask-ledger.sqlite")
    if _LEDGER.get("path") != path:
        _LEDGER.update(path=path, obj=core.Ledger(Path(path)))
    return _LEDGER["obj"]


# ---- verdict cache ------------------------------------------------------------------------------------
def _verdict_path() -> Path:
    return core.home() / "cache" / "ask-gate" / "verdicts.json"


def record_verdict(session_id: str, verdict: str, text: str) -> None:
    p = _verdict_path()
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        d = {}
    d[session_id] = {"t": time.time(), "verdict": verdict, "h": core.text_hash(text)}
    d = {k: v for k, v in d.items() if time.time() - v.get("t", 0) < 86400}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        os.replace(tmp, p)
    except OSError:
        pass


def last_verdict(session_id: str, max_age_s: float = 300) -> str | None:
    try:
        v = json.loads(_verdict_path().read_text()).get(session_id)
    except (OSError, ValueError):
        return None
    return v["verdict"] if v and time.time() - v.get("t", 0) <= max_age_s else None


def _user_msgs(session_id: str) -> list[str]:
    msgs = LOG.users(session_id)
    if msgs:
        return msgs
    try:
        c = core._ro_connect(core.home() / "state.db", timeout=2)
        rows = c.execute("select content from messages where session_id=? and role='user' order by id desc limit 30",
                         (session_id,)).fetchall()
        c.close()
        return [r[0] for r in reversed(rows) if isinstance(r[0], str)]
    except Exception:
        return []


# ---- L1 + L4 ------------------------------------------------------------------------------------------
_WRAP = re.compile(r"\[OUT-OF-BAND USER MESSAGE[^\]]*\]\s*(.*?)\s*\[/OUT-OF-BAND USER MESSAGE\]", re.S)
_RUNTIME_KINDS = frozenset({"kanban_notice", "auto_continue", "internal_notification", "process_complete",
                            "async_delegation_complete", "loop_tick"})


def _runtime_row(kind: Any, content: Any) -> bool:
    if (kind or "") not in _RUNTIME_KINDS:
        return False
    return not (kind == "internal_notification" and isinstance(content, str)
                and content.lstrip().startswith(DECISION_PREFIX))


def _human_text(msg: str) -> str | None:
    """The part of a 'user' message David actually typed (None for runtime notices and agent relays)."""
    m = _WRAP.search(msg or "")
    s = (m.group(1) if m else (msg or "")).strip()
    if not s or core.runtime_notice(s):
        return None
    return s


def _runtime_turn(user_message: str, history: list) -> bool:
    """This turn's message is the newest user row and core stamped it runtime-written (display_kind)."""
    for m in reversed(history if isinstance(history, list) else []):
        if isinstance(m, dict) and m.get("role") == "user":
            content = m.get("content")
            return (_runtime_row(m.get("display_kind"), content) and isinstance(content, str)
                    and content.strip()[:200] == (user_message or "").strip()[:200])
    return False


def pre_llm_call(session_id: str = "", user_message: str = "", conversation_history: list | None = None,
                 platform: str = "", parent_session_id: str = "", **_: Any) -> dict | None:
    if parent_session_id and session_id:
        _SUBAGENTS.add(session_id)
    if not _chat_eligible(session_id, platform) or parent_session_id:
        return None
    try:
        LOG.reset(session_id)
        hist = [m.get("content") for m in (conversation_history or []) if isinstance(m, dict) and m.get("role") == "user"
                and isinstance(m.get("content"), str) and not _runtime_row(m.get("display_kind"), m.get("content"))]
        runtime = _runtime_turn(user_message or "", conversation_history or [])
        users = [t for t in (_human_text(h) for h in hist + ([] if runtime else [user_message or ""])) if t]
        LOG.set_users(session_id, users)
        directive = ledger().record_workflow_directive(session_id, user_message or "")
        if not directive and not runtime:
            _record_answers(session_id, _human_text(user_message or ""), conversation_history or [],
                            raw_message=user_message or "", platform=platform)
        block = core.l1_block(session_id, ledger())
        return {"context": block} if block else None
    except Exception as e:  # never break a chat
        core.log_event("l1_error", error=repr(e))
        return None


def _last_assistant_text(history: list) -> str:
    for m in reversed(history):
        if isinstance(m, dict) and m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip():
            return m["content"]
    return ""


def _record_answers(session_id: str, msg: str | None, history: list,
                    raw_message: str | None = None, *, platform: str) -> None:
    if not msg:
        return
    led = ledger()
    bindable = (platform or "").lower() in TASK_BINDING_PLATFORMS

    def bind(ask: str) -> str:
        return core.bound_card(ask) if bindable else ""

    snapshot = led.pending_snapshot(session_id)
    open_asks = snapshot or []
    strong = core.is_strong_dismissal(msg)
    if snapshot is None:
        open_asks = core.find_asks(_last_assistant_text(history))
    direct_terminal = bool(re.fullmatch(
        r"(?:the|that|this) (?:subscription|account|step|action) "
        r"(?:is|was|has been) (?:cancelled|canceled|revoked|completed|impossible)"
        r"(?: on this platform)?[.!]?", msg.strip(), re.I))
    direct_input = raw_message is None or raw_message.strip() == msg.strip()
    if len(open_asks) == 1 and direct_terminal and direct_input:
        led.add(open_asks[0], msg, session=session_id, card_id=bind(open_asks[0]))
        led.set_open_asks(session_id, [])
        return
    if strong:
        topic = (open_asks[0] if open_asks else _last_assistant_text(history)[:160]) or "asks in general"
        led.add(topic, msg, session=session_id, retire=False, card_id="")
        core.log_event("l4_answered", session=session_id, n=1)


# ---- tool log -----------------------------------------------------------------------------------------
def post_tool_call(tool_name: str = "", args: Any = None, result: Any = None, session_id: str = "", **_: Any) -> None:
    if session_id:
        LOG.add(session_id, tool_name, args, result)
        try:
            rows = _DESKTOP_TOOLS.setdefault(session_id, [])
            now = time.time()
            rows[:] = [r for r in rows if now - r["t"] <= desktop_reopen.MAX_AGE]
            if desktop_reopen._COMMAND.search(str(args)):
                rows.append({"tool": tool_name, "args": str(args), "result": result, "t": now})
                del rows[:-60]
        except Exception as e:
            core.log_event("desktop_reopen_error", session=session_id, error=repr(e)[:300])


# ---- L2 -----------------------------------------------------------------------------------------------
_REFUSED_NOTE = ("(I left a request out of this reply: {why}. This note grants no new permission or "
                 "execution authorization.)")
_BARE_NOTICE = ("I withheld a request after checking authoritative approval or lifecycle state. "
                "No new permission or execution authorization is granted by this notice.")


def _plain_why(verdict: str, message: str) -> str:
    """One user-facing clause for the final note, from the refusal kind / adapter message."""
    m = (message or "").lower()
    if verdict == "workflow_stopped":
        return "you stopped this workflow"
    if verdict == "unverified":
        return "it did not pass the current-state check, so I am not asking you for it"
    if verdict == "retired" or "is retired" in m:
        return "you already gave a final answer on it"
    if verdict.startswith("user_step"):
        return ("that step is already closed" if "retired" in verdict
                else "its current state could not be checked, so I am not asking you for it")
    if "already approved" in m:
        return "that exact approval scope is already approved, so there is nothing to ask"
    if "is denied" in m:
        return "that exact approval scope was already denied"
    if "approval state could not be reconciled" in m:
        return "its current approval state could not be checked, so I am not asking you for it"
    return "its approval or lifecycle state could not be confirmed, so I am not asking you for it"


def _user_step_directives(text: str) -> list[str]:
    out = [m.group(0) for m in user_step_lifecycle._DIRECTIVE.finditer(text or "")]
    return out or [ln.strip() for ln in (text or "").splitlines() if user_step_lifecycle._MARKER.search(ln)]


_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _has_ask(text: str, howto: bool) -> bool:
    return bool(core.find_asks(text, howto=howto) or handoff.find_handoffs(text))


def _strip_refused(text: str, refused: list[str], howto: bool, directives_only: bool) -> str | None:
    """The draft without the refused ask sentences, or None when they can't be cut out cleanly."""
    out = user_step_lifecycle._DIRECTIVE.sub("", text)
    refused = sorted({a for a in refused if isinstance(a, str) and a.strip()}, key=len, reverse=True)
    source_lines = []
    for line in out.splitlines():
        normalized = core._clean(core._strip_noise(core._strip_quotes(line)))
        if any(ask in normalized for ask in refused):
            continue
        source_lines.append(line)
    out = "\n".join(source_lines)
    for ask in refused:
        out = out.replace(ask, "")
    lines = []
    for line in out.splitlines():
        if user_step_lifecycle._MARKER.search(line):
            continue
        if not directives_only and _has_ask(line, howto):
            kept = [s for s in _SENT_SPLIT.split(line) if not _has_ask(s, howto)]
            line = " ".join(kept)
        if line.strip() and not re.sub(r"[\s\-*•>#.,;:)(\d]+", "", line):
            continue  # only a dangling bullet / number left
        lines.append(line.rstrip())
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if user_step_lifecycle._MARKER.search(result):
        return None
    if not directives_only and _has_ask(result, howto):
        return None
    if any(len(a) > 20 and a in result for a in refused):
        return None
    return result


def _refuse(session_id: str, verdict: str, draft: str, refused: list[str], why: str,
            attempt: int, budget: int, howto: bool = False, directives_only: bool = False) -> dict:
    try:
        ledger().set_open_asks(session_id, [])
    except Exception as e:
        core.log_event("pending_clear_error", session=session_id, error=repr(e))
    reason = re.sub(r"^ask-gate:\s*", "", why or "").strip() or "Its current state could not be confirmed."
    if attempt < budget:
        try:
            record_verdict(session_id, "held", draft)
        except Exception:
            pass
        core.log_event("refused_held", session=session_id, verdict=verdict, attempt=attempt, asks=refused[:3])
        listed = "\n".join(f"- {a.strip()[:300]}" for a in refused[:5]) or "- (the request in your reply)"
        return {"hold": True, "nudge": (
            "ask-gate: your reply was NOT delivered. It asks David to:\n" + listed + "\n"
            f"Refused because: {reason}\n"
            "Resend the reply without that request. Keep your findings and results, and state the real blocker "
            "in plain words (what is stuck, and what you will do about it). Do not re-ask it in other words.")}
    try:
        record_verdict(session_id, verdict, draft)
    except Exception:
        pass
    note = _REFUSED_NOTE.format(why=_plain_why(verdict, why))
    try:
        kept = _strip_refused(draft, refused, howto, directives_only)
    except Exception as e:
        core.log_event("refused_strip_error", session=session_id, error=repr(e))
        kept = None
    core.log_event("refused_replaced", session=session_id, verdict=verdict, kept=bool(kept))
    if kept is None:
        return {"replace": _BARE_NOTICE + " " + note}
    return {"replace": (kept + "\n\n" + note) if kept else note}


def pre_final_gate(session_id: str = "", platform: str = "", model: str = "", final_response: str = "",
                   turn_messages: list | None = None, attempt: int = 0,
                   hold_budget: int | None = None, **_: Any) -> dict | None:
    if not _gate_eligible(session_id, platform) or not isinstance(final_response, str):
        return None
    budget = MAX_NUDGES if hold_budget is None else min(MAX_NUDGES, max(0, hold_budget))
    reopened = _desktop_reopen_gate(session_id, "pre_final_gate", final_response, turn_messages,
                                    attempt < budget)
    if reopened is not None:
        record_verdict(session_id, "held", final_response)
        return {"hold": True, "nudge": reopened["message"]}
    exact = user_step_lifecycle.preflight({"session_id": session_id, "draft": final_response})
    if exact is not None:
        return _refuse(session_id, exact.get("reason") or "user_step", final_response,
                       _user_step_directives(final_response), exact.get("message", ""),
                       attempt, budget, directives_only=True)
    rejected = False
    denied = _denied_wait_gate(session_id, final_response, attempt, budget)
    if denied is not None:
        return denied
    try:
        users = _user_msgs(session_id)
        howto = bool(users) and core.asked_how_to(users[-1])
        asks = core.find_asks(final_response, howto=howto)
        retirement_candidates = asks + handoff.find_handoffs(final_response)
        if not howto and retirement_candidates and ledger().workflow_stopped(session_id):
            rejected = True
            return _refuse(session_id, "workflow_stopped", final_response, retirement_candidates,
                           "David stopped this workflow, so asking him to act on it is not allowed until he "
                           "resumes it himself.", attempt, budget, howto=howto)
        retired = core.retired_matches(retirement_candidates, ledger().retired_for(
            session_id, retirement_candidates, cards=core.card_ids(" ".join(retirement_candidates))))
        if retired:
            rejected = True
            refused = [retirement_candidates[i] for i in sorted(retired) if i < len(retirement_candidates)]
            return _refuse(session_id, "retired", final_response, refused or retirement_candidates,
                           "David already gave a terminal answer to this ask (revoked, cancelled, completed or "
                           "impossible). Do not ask again; this record does not authorize doing or reopening it.",
                           attempt, budget, howto=howto)
        reconciled = lifecycle.preflight({"session_id": session_id, "tool_name": "pre_final_gate",
                                          "draft": final_response, "howto": howto})
        if reconciled is None:
            reconciled = _reconcile_prose(session_id, "pre_final_gate", asks if howto else retirement_candidates)
        if reconciled is not None:
            rejected = True
            return _refuse(session_id, "approval_reconciled", final_response,
                           asks if howto else retirement_candidates, reconciled.get("message", ""),
                           attempt, budget, howto=howto)
        replanned = None if howto else _replan_reply_hold(session_id, asks, attempt, budget, final_response)
        if replanned is not None:
            record_verdict(session_id, "held", final_response)
            return replanned
        held = None if howto else _handoff_gate(session_id, final_response, turn_messages, attempt)
        if held is not None and attempt < budget:
            return held
        if held is not None:
            rejected = True
            return _refuse(session_id, "unverified", final_response, asks or handoff.find_handoffs(final_response),
                           "Handoff was not opened.", budget, budget, howto=howto)
        if asks:
            repeat = None if howto else _repeat_gate(session_id, asks, attempt, budget, final_response)
            if repeat is not None:
                return repeat
            ledger().set_open_asks(session_id, asks)
            _record_shown(session_id, asks, final_response)
            record_verdict(session_id, "ok", final_response)
        return None
    except Exception as e:
        if rejected:
            return {"replace": "I withheld a request that did not pass the current-state check. "
                    "No action or approval is requested by this notice."}
        core.log_event("gate_error", session=session_id, error=repr(e))
        return None


def _denied_wait_gate(session_id: str, draft: str, attempt: int, budget: int) -> dict | None:
    try:
        hit = core.denied_wait(draft, core.linked_cards(session_id)) if core.denies_wait(draft) else None
    except Exception as e:
        core.log_event("denied_wait_error", session=session_id, error=repr(e)[:300])
        return None
    if not hit:
        return None
    quote, cards = hit
    core.log_event("denied_wait_held" if attempt < budget else "denied_wait_released", session=session_id,
                   attempt=attempt, quote=quote[:200], cards=[x["id"] for x in cards[:5]])
    if attempt >= budget:
        return None
    record_verdict(session_id, "held", draft)
    named = "; ".join(f"{x['id']} ({core.card_ask(x, 120)})" for x in cards[:3])
    return {"hold": True, "nudge": f"ask-gate: your reply says \"{quote}\", but {named} is blocked waiting on "
            "David's answer right now. kanban_show it, then tell him exactly what it needs from him (or why it "
            "no longer does, and fix the card)."}


def _repeat_gate(session_id: str, asks: list[str], attempt: int, budget: int, draft: str) -> dict | None:
    try:
        reps = core.repeated_asks(core.ask_items(asks), ledger().shown_rows(session_id), _user_msgs(session_id),
                                  reply=draft)
    except Exception as e:
        core.log_event("ask_repeat_error", session=session_id, error=repr(e)[:300])
        return None
    if not reps:
        return None
    core.log_event("ask_repeat_held" if attempt < budget else "ask_repeat_released", session=session_id,
                   attempt=attempt, repeats=[{"item": r["item"][:200], "n": r["n"]} for r in reps[:5]])
    if attempt >= budget:
        return None
    record_verdict(session_id, "held", draft)
    return {"hold": True, "nudge": core.repeat_nudge(reps)}


def _record_shown(session_id: str, asks: list[str], reply: str) -> None:
    try:
        ledger().record_shown(session_id, core.ask_items(asks), core.text_hash(reply), reply=reply)
    except Exception as e:
        core.log_event("ask_shown_error", session=session_id, error=repr(e)[:300])


def _handoff_gate(session_id: str, final_response: str, turn_messages: list | None, attempt: int) -> dict | None:
    hits = handoff.find_handoffs(final_response)
    if not hits:
        return None
    tools = core.merge_tool_logs(core.tools_from_messages(turn_messages or []), LOG.get(session_id))
    if handoff.opened_terminal(tools):
        core.log_event("handoff_ok", session=session_id, hits=hits[:3])
        return None
    core.log_event("handoff_held", session=session_id, attempt=attempt, hits=hits[:3])
    if attempt < MAX_NUDGES:
        record_verdict(session_id, "held", final_response)
        return {"hold": True, "nudge": handoff.gate_nudge(hits)}
    return None


pre_final_gate.needs_buffer = True  # type: ignore[attr-defined]
pre_final_gate.accepts_hold_budget = True  # type: ignore[attr-defined]
pre_final_gate.include_background = True  # type: ignore[attr-defined]


# ---- L3 (interactive clarify & action_request deterministic checks only) ------------------------------
def _tools_now(session_id: str) -> list[dict]:
    return LOG.get(session_id)


_DESKTOP_HELD: dict[str, int] = {}
_DESKTOP_TOOLS: dict[str, list[dict]] = {}


def _desktop_reopen_gate(session_id: str, surface: str, text: str, messages=None,
                         can_hold: bool = True) -> dict | None:
    try:
        if not desktop_reopen.asks(text):
            return None
        tools = list(_DESKTOP_TOOLS.get(session_id, [])) + _tools_now(session_id)
        tools += desktop_reopen.message_tools(messages or [])
        if desktop_reopen.ready(tools):
            return None
        n = _DESKTOP_HELD.get(session_id, 0)
        if n >= desktop_reopen.MAX_HOLDS or not can_hold:
            core.log_event("desktop_reopen_released", session=session_id, tool=surface, holds=n)
            return None
        _DESKTOP_HELD[session_id] = n + 1
        core.log_event("desktop_reopen_hold", session=session_id, tool=surface, attempt=n)
        return {"action": "block", "message": desktop_reopen.HOLD_MESSAGE}
    except Exception as e:
        core.log_event("desktop_reopen_error", session=session_id, tool=surface, error=repr(e)[:300])
        return None


def _desktop_reopen_tool_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    if tool_name == "action_request" and "withdraw" not in args:
        req = args.get("request")
        if not isinstance(req, dict):
            return None
        text = str(req.get("title") or "") + "\n" + json.dumps(req.get("scope") or "", ensure_ascii=False)
        return _desktop_reopen_gate(session_id, tool_name, text)
    return None


def _reconcile_prose(session_id: str, surface: str, asks: list[str]) -> dict | None:
    for ask in asks:
        context = {"session_id": session_id, "tool_name": surface, "human_request": {"action": ask}}
        result = lifecycle.preflight(context) or approval_reconciliation.preflight(context)
        if result is not None:
            return result
    return None


RETIRED_MSG = ("ask-gate: this ask was retired by a recorded terminal user answer (revoked, cancelled, completed "
               "or impossible). Do not ask again; if the user explicitly reopened it, record the reopen first.")
UNKNOWN_RETIREMENT_MSG = ("ask-gate: retirement state is unavailable, so this ask is held. Park the work without "
                          "asking the user and retry once the ledger is readable.")


def _retired_block(session_id: str, asks: list[str], cards: list[str] | None = None) -> dict | None:
    asks = [a for a in asks if isinstance(a, str) and a.strip()]
    if not asks or not session_id:
        return None
    try:
        cards = core.card_ids(" ".join(asks)) if cards is None else cards
        retired = core.retired_matches(asks, ledger().retired_for(session_id, asks, cards=cards))
    except Exception as e:
        core.log_event("retirement_unknown", session=session_id, error=repr(e))
        return {"action": "block", "message": UNKNOWN_RETIREMENT_MSG}
    if retired:
        core.log_event("retired_structured_ask", session=session_id)
        return {"action": "block", "message": RETIRED_MSG}
    return None


_REPLAN_HELD: dict[tuple[str, str, str], int] = {}


def _replan_hold(session_id: str, tool_name: str, text: str, chat: bool = False) -> dict | None:
    try:
        if not (text or "").strip():
            return None
        hit = {"shape": "chat", "quote": " ".join(text.split())[:240]} if chat else replan.structured_hit(text)
        if hit is None:
            return None
        key = (session_id, tool_name, core.text_hash(" ".join(text.split())))
        n = _REPLAN_HELD.get(key, 0)
        if n >= replan.MAX_HOLDS:
            core.log_event("replan_released", tool=tool_name, session=session_id, holds=n, quote=hit["quote"])
            return None
        _REPLAN_HELD[key] = n + 1
        core.log_event("replan_hold", tool=tool_name, session=session_id, shape=hit["shape"], attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", quote=hit["quote"])
        return {"action": "block", "message": replan.HOLD_MESSAGE}
    except Exception as e:
        core.log_event("replan_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


def _replan_reply_hold(session_id: str, asks: list[str], attempt: int, budget: int, reply: str = "") -> dict | None:
    try:
        hits = replan.chat_hits(replan.ask_contexts(asks, reply))
    except Exception as e:
        core.log_event("replan_error", tool="reply", session=session_id, error=repr(e)[:300])
        return None
    if not hits:
        return None
    if attempt >= budget:
        core.log_event("replan_released", tool="reply", session=session_id, holds=attempt, quote=hits[0][:240])
        return None
    core.log_event("replan_hold", tool="reply", session=session_id, shape="chat", attempt=attempt,
                   quote=" ".join(hits[0].split())[:240])
    return {"hold": True, "nudge": replan.HOLD_MESSAGE.replace("ask-gate: replan_hold. ", "ask-gate held this reply "
            "(replan_hold). ") + " Do not relay a worker's 'end it or expand scope' question: replan on its card."}


_MERGE_ASK_HELD: dict[tuple[str, str, str], int] = {}


def _merge_ask_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    try:
        if tool_name != "action_request":
            return None
        req = args.get("request")
        if "withdraw" in args or not isinstance(req, dict):
            return None
        found = merge_ask.action_request_hit(req)
        if found is None:
            return None
        ident = " ".join(str(req.get("title") or "").split())
        key = (session_id, tool_name, ident)
        n = _MERGE_ASK_HELD.get(key, 0)
        if n >= merge_ask.MAX_HOLDS:
            core.log_event("merge_ask_released", tool=tool_name, session=session_id, holds=n, quote=found["quote"])
            return None
        _MERGE_ASK_HELD[key] = n + 1
        core.log_event("merge_ask_hold", tool=tool_name, session=session_id, attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", quote=found["quote"])
        return {"action": "block", "message": merge_ask.HOLD_MESSAGE}
    except Exception as e:
        core.log_event("merge_ask_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


def pre_tool_call(tool_name: str = "", args: Any = None, session_id: str = "", **_: Any) -> dict | None:
    if _off() or not isinstance(args, dict):
        return None
    try:
        if tool_name == "clarify" and session_id:
            try:
                stopped = ledger().workflow_stopped(session_id)
            except Exception as e:
                core.log_event("retirement_unknown", session=session_id, error=repr(e))
                return {"action": "block", "message": UNKNOWN_RETIREMENT_MSG}
            if stopped:
                return {"action": "block", "message": "ask-gate: workflow is terminal by explicit user stop. "
                        "Do not request action or execute/reopen it without an explicit workflow resume."}
            questions = args.get("questions", [])
            candidates = [q["question"] for q in questions
                          if isinstance(q, dict) and isinstance(q.get("question"), str)] if isinstance(questions, list) else []
            reconciled = _reconcile_prose(session_id, tool_name, candidates) or _retired_block(session_id, candidates)
            if reconciled is not None:
                return reconciled
            replanned = _replan_hold(session_id, tool_name, "\n".join(replan.chat_hits(candidates)), chat=True)
            if replanned is not None:
                return replanned
        reopened = _desktop_reopen_tool_gate(session_id, tool_name, args)
        if reopened is not None:
            return reopened
        merged = _merge_ask_gate(session_id, tool_name, args)
        if merged is not None:
            return merged
        return None
    except Exception as e:
        core.log_event("l3_error", error=repr(e))
        return None


WARM_JOIN_S = 4.0


def _warm_join_s() -> float:
    raw_port = os.environ.get("HERMES_ALWAYS_ON_BACKEND", "")
    backend = len(raw_port) <= 5 and raw_port.isascii() and raw_port.isdecimal() and 0 < int(raw_port) < 65536
    default = 0.0 if backend else WARM_JOIN_S
    try:
        return max(0.0, float(os.environ.get("ASK_GATE_WARM_JOIN_S", default)))
    except ValueError:
        return default


def _warm_projection(join: float = 0.0) -> None:
    if _off() or _is_worker() or os.environ.get("ASK_GATE_NO_PREWARM"):
        return
    import contextvars
    import threading
    ctx = contextvars.copy_context()
    t = threading.Thread(target=ctx.run, args=(core.warm_projection,), name="ask-gate-projection-warm", daemon=True)
    t.start()
    if join > 0:
        t.join(join)


def register(ctx) -> None:
    runtime_contract.require_runtime_contract()
    approval_adapter_loading.install(ctx, approval_reconciliation)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("pre_final_gate", pre_final_gate)
    _warm_projection(join=_warm_join_s())
