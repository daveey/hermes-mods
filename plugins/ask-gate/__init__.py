"""ask-gate: make it mechanically hard to ask David for something without checking first.

Layers (see README):
  L1 pre_llm_call        fresh block: status of every card linked to this chat + asks David already answered
  L2 pre_final_gate      judge every ask in a final reply BEFORE it is shown; hold + private nudge, or deliver
  L3 pre_tool_call       explicit human_request contract + evidence + judge; legacy human-ask prose needs Checked;
                         workers' kanban_complete / kanban_block handoffs are judged and leftovers become FYI lines
  L4 answered-asks ledger (sqlite, ~/.hermes/state) filled when David's message answers or dismisses an ask
Ordinary chat hooks fail open; explicit structured requests fail closed when validation/judging fails.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

try:
    from . import approval_adapter_loading, approval_reconciliation, lifecycle, user_step_lifecycle, runtime_contract, core, handoff, pr_approval_request, chat_delivery, superseding, superseding_create, physical_asks, replan, agent_condition, owner_recommendation, unblock_card_quality, ask_context, merge_ask, desktop_reopen, access_scope, approval_reuse, judge as judge_mod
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
    core, judge_mod, handoff = _sib("core"), _sib("judge"), _sib("handoff")
    lifecycle = _sib("lifecycle")
    user_step_lifecycle = _sib("user_step_lifecycle")
    approval_reconciliation = _sib("approval_reconciliation")
    approval_adapter_loading = _sib("approval_adapter_loading")
    runtime_contract = _sib("runtime_contract")
    pr_approval_request = _sib("pr_approval_request")
    chat_delivery = _sib("chat_delivery")
    superseding = _sib("superseding")
    superseding_create = _sib("superseding_create")
    physical_asks = _sib("physical_asks")
    replan = _sib("replan")
    agent_condition = _sib("agent_condition")
    owner_recommendation = _sib("owner_recommendation")
    unblock_card_quality = _sib("unblock_card_quality")
    ask_context = _sib("ask_context")
    merge_ask = _sib("merge_ask")
    desktop_reopen = _sib("desktop_reopen")
    access_scope = _sib("access_scope")
    approval_reuse = _sib("approval_reuse")

SKIP_PLATFORMS = {"cron", "kanban", "webhook", "subagent"}
# Surfaces where the typed turn is the single local user's own words. Only an answer typed there may be bound to a
# card and read from sibling chats; Slack, IRC, Telegram, API-server and other shared or relayed surfaces keep their
# answers chat-local (lineage only), since another person or a bot may have typed them.
TASK_BINDING_PLATFORMS = frozenset({"", "cli", "tui", "local", "desktop"})
DEFAULT_BOT_PROFILES = ("bb-tuner", "coach")  # cron profiles whose reports go to David and are judged like a chat reply
_SUBAGENTS: set[str] = set()                  # sessions seen with a parent_session_id (delegate_task children)
MAX_NUDGES = 2
LOG = core.TurnLog(core.shared_turn_state(str(core.home())))  # survives a mid-turn plugin reload
_LEDGER: dict[str, Any] = {}


def _off() -> bool:
    return bool(os.environ.get("ASK_GATE_OFF"))


def _is_worker() -> bool:
    return bool(os.environ.get("HERMES_KANBAN_TASK"))


def _block_card(tool_name: str, args: dict) -> list[str]:
    """The card a kanban_block or kanban_ask_human is about: its ``task_id`` / ``card_id``, or, when omitted,
    the worker's own card (the tool's default). Other tools, and ids that are not whole card ids, name none."""
    if tool_name not in ("kanban_block", "kanban_ask_human"):
        return []
    raw = args.get("task_id") or args.get("card_id")
    tid = str(raw).strip() if raw else str(os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    return [tid] if core.is_card_id(tid) else []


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


# ---- the model call ------------------------------------------------------------------------------------
def _model_cfg() -> tuple[str | None, str | None]:
    prov, model = os.environ.get("ASK_GATE_PROVIDER"), os.environ.get("ASK_GATE_MODEL")
    if prov or model:
        return prov, model
    try:  # an explicit auxiliary.ask_gate block in config.yaml wins; otherwise a cheap Claude model
        from hermes_cli.config import load_config_readonly  # type: ignore
        cfg = (load_config_readonly().get("auxiliary") or {}).get("ask_gate") or {}
        if cfg.get("model") or (cfg.get("provider") and cfg.get("provider") != "auto"):
            return None, None
    except Exception:
        pass
    return "anthropic", "claude-haiku-5-5"


def _is_routing_error(e: BaseException) -> bool:
    return any(c.__name__ == "ModelRoutingError" for c in type(e).__mro__)


def default_llm(system: str, user: str) -> str:
    """The configured judge; when the routing policy has no usable route for its class (every subscription
    account for it exhausted or cooling down, logged as 'No eligible fast routes'), retry on the next
    subscription class so the prewarm, answer-classifier and gate paths do not fail open on a transient outage."""
    prov, model = _model_cfg()
    try:
        return judge_mod.aux_llm(system, user, provider=prov, model=model)
    except Exception as first:
        if not _is_routing_error(first):
            raise
        errors = [("configured", repr(first)[:200])]
        for name, llm in FALLBACKS():
            try:
                out = llm(system, user)
            except Exception as e:
                if not _is_routing_error(e):
                    raise
                errors.append((name, repr(e)[:200]))
                continue
            core.log_event("llm_class_fallback", judge=name, errors=errors)
            return out
        raise


LLM = default_llm  # tests replace this

_FALLBACK_CLASSES = ("fast", "standard", "deep")


def fallback_llms() -> list[tuple[str, Any]]:
    """Judges to retry an explicit ask on when the configured one is unreachable: class fast, then standard,
    then deep, each only when the routing policy has an eligible SUBSCRIPTION route for it (no paid fallback).
    Skips the class the configured judge already uses. Empty when routing is off or unreadable."""
    try:
        from agent.model_routing import eligible_routes  # type: ignore
        from hermes_cli.config import load_config_readonly  # type: ignore
        cfg = load_config_readonly()
        policy = cfg.get("model_routing") or {}
        if not policy.get("enabled"):
            return []
        own = ((cfg.get("auxiliary") or {}).get("ask_gate") or {}).get("model") or ""
    except Exception as e:
        core.log_event("judge_fallback_unknown", error=repr(e))
        return []
    out = []
    for level in _FALLBACK_CLASSES:
        selector = "class:" + level
        if selector == own:
            continue
        try:
            if not any(r.get("billing") == "subscription" for r in eligible_routes(policy, level)):
                continue
        except Exception:
            continue
        out.append((selector, lambda s, u, m=selector: judge_mod.aux_llm(s, u, provider="auto", model=m)))
    return out


FALLBACKS = fallback_llms  # tests replace this


def _llm():
    return LLM


# ---- verdict handoff to open-asks (it must not file a card for an unverified ask) ----------------------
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


# ---- shared: judge a set of ask sentences -------------------------------------------------------------
def _user_msgs(session_id: str) -> list[str]:
    msgs = LOG.users(session_id)
    if msgs:
        return msgs
    try:
        import sqlite3
        c = core._ro_connect(core.home() / 'state.db', timeout=2)
        rows = c.execute("select content from messages where session_id=? and role='user' order by id desc limit 30",
                         (session_id,)).fetchall()
        c.close()
        return [r[0] for r in reversed(rows) if isinstance(r[0], str)]
    except Exception:
        return []


_STOP = frozenset("that this with from have what when will your they them then than there their about would "
                  "should could which only into just also make made like does done want need".split())


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}", (s or "").lower()) if w not in _STOP}


def _session_user_msgs(session_id: str, query: str, keep: int = 30, recent: int = 8) -> list[str]:
    """David's typed messages from the WHOLE session, cut to the judge's window by relevance to ``query``.

    An approval ask often repeats an order given days and hundreds of turns earlier (agent-ebedadaefd: the
    10-25 order sat far outside the last 30 rows). Runtime notices are dropped; the most relevant messages
    plus the newest ``recent`` ones are returned in chronological order. Falls back to ``_user_msgs``."""
    try:
        c = core._ro_connect(core.home() / 'state.db', timeout=2)
        try:
            cols = {r[1] for r in c.execute("pragma table_info(messages)")}
            where = "session_id=? and role='user'"
            if {"active", "compacted"} <= cols:
                where += " and (active=1 or compacted=1)"
            kind = "display_kind" if "display_kind" in cols else "null"
            uid = "message_uid" if "message_uid" in cols else "id"
            rows = c.execute(f"select content, {kind}, {uid} from messages where {where} order by id",
                             (session_id,)).fetchall()
        finally:
            c.close()
    except Exception:
        rows = []
    seen, msgs = set(), []
    for content, kind, mid in rows:
        if not isinstance(content, str) or (kind or "") not in ("", "steer") or mid in seen:
            continue
        seen.add(mid)
        text = _human_text(content)
        if text:
            msgs.append(text)
    for m in LOG.users(session_id):  # this turn's message may not be persisted yet
        if m and m not in msgs:
            msgs.append(m)
    if not msgs:
        return _user_msgs(session_id)
    if len(msgs) <= keep:
        return msgs
    q = _words(query)
    tail = set(range(len(msgs) - recent, len(msgs)))
    scored = sorted(((len(q & _words(m)), i) for i, m in enumerate(msgs) if i not in tail), reverse=True)
    picked = {i for s, i in scored[:keep - recent] if s > 0} | tail
    return [msgs[i] for i in sorted(picked)]


def run_judge(session_id: str, asks: list[str], tools: list[dict], reply: str = "", *, structured: bool = False,
              llm=None, users: list[str] | None = None, whole_request: bool = False,
              label_basis: list[str] | None = None, cards: list[str] | None = None) -> list[dict]:
    """``whole_request``: each ask is a complete structured request (action_request), not an ask sentence, so
    sentence-level screens (soft-instruction routing, "I can't" short-circuit) do not apply to its plan text.
    ``cards``: the ask's explicit task cards (default: ids in the ask text itself, never the surrounding reply);
    answers bound to those cards are read from any chat, so sibling chats asking about one task agree."""
    ids = core.card_ids(" ".join(asks) + " " + reply)
    statuses = core.card_status(ids)
    cards = core.card_ids(" ".join(asks)) if cards is None else cards
    led = ledger().relevant(session_id, limit=20, cards=cards)
    retired = core.retired_matches(asks, ledger().retired_for(session_id, asks, cards=cards))
    remaining = [i for i in range(len(asks)) if i not in retired]
    if not remaining:
        return [retired[i] for i in range(len(asks))]
    ledger_text = "\n".join(f"- {a['topic']} -> {a['answer']} ({core.fmt_ts(a['ts'])})" for a in led)
    pending = [asks[i] for i in remaining]
    base = llm or _llm()
    caps = core.capability_sheet(force=True)
    tools_text = core.render_tools(tools)
    # A route counts as real when the sheet lists it or this turn already used it (a scope in a tool call).
    grounding = caps + "\n" + "\n".join(t["args"] for t in tools)
    if structured:
        # An explicit request is judged on the result its evidence cites, not on the 360-char excerpt of it.
        cited = core.render_evidence(" ".join(pending), tools)
        tools_text += ("\n\n" + cited) if cited else ""
    verdicts = judge_mod.judge(pending, tools_text=tools_text,
                              user_msgs=users if users is not None else _user_msgs(session_id),
                              card_status=statuses, ledger_text=ledger_text, caps=caps,
                              reply=reply, llm=judge_mod.structured_llm(base, grounding) if structured else base,
                              ledger=[a for a in led if not a.get('retired')],
                              soft=[False if whole_request else core.is_soft_ask(a) for a in pending],
                              screen_incapability=not whole_request,
                              label_basis=[label_basis[i] for i in remaining] if label_basis is not None else None)
    for v in verdicts:
        i = remaining[v['i']]
        retired[i] = {**v, 'i': i}
    return [retired[i] for i in range(len(asks))]


# ---- L1 + L4 ------------------------------------------------------------------------------------------
_WRAP = re.compile(r"\[OUT-OF-BAND USER MESSAGE[^\]]*\]\s*(.*?)\s*\[/OUT-OF-BAND USER MESSAGE\]", re.S)
# Runtime-written user rows carry these display_kinds: core's machinery kinds (agent/turn_empty_response.py
# _MACHINERY_DISPLAY_KINDS) plus auto_continue. Listing only kanban_notice/auto_continue let an internal_notification
# row (core's "⏳ ... ready 30 min with no worker" notice) through as David's answer to an open ask.
# internal_notification also relays a canonical user decision (David's own button choice), which stays answer
# evidence; "steer" is David's typed mid-turn message.
_RUNTIME_KINDS = frozenset({"kanban_notice", "auto_continue", "internal_notification", "process_complete",
                            "async_delegation_complete", "loop_tick"})


def _runtime_row(kind: Any, content: Any) -> bool:
    if (kind or "") not in _RUNTIME_KINDS:
        return False
    return not (kind == "internal_notification" and isinstance(content, str)
                and content.lstrip().startswith(approval_reuse.DECISION_PREFIX))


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
    _prewarm()
    _SUPERSEDING_REPLY_HELD.discard(session_id)
    try:
        LOG.reset(session_id)
        hist = [m.get("content") for m in (conversation_history or []) if isinstance(m, dict) and m.get("role") == "user"
                and isinstance(m.get("content"), str) and not _runtime_row(m.get("display_kind"), m.get("content"))]
        runtime = _runtime_turn(user_message or "", conversation_history or [])
        users = [t for t in (_human_text(h) for h in hist + ([] if runtime else [user_message or ""])) if t]
        LOG.set_users(session_id, users)
        # Workflow state accepts the entire direct user message only. The legacy
        # answer extractor unwraps embedded text and is not provenance for a stop
        # or resume. Wrapped steering requires a trusted transport event adapter.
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
    # Task binding only for the local user's own typed turn (TASK_BINDING_PLATFORMS; "" is core's unset platform,
    # i.e. local); elsewhere rows stay unbound. ``platform`` is required so no caller binds by omission.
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
    # Rendered steering wrappers are not a trusted transport provenance signal.
    # Require the complete direct input for durable terminal state; the legacy
    # extractor remains usable only for non-terminal conversational evidence.
    direct_input = raw_message is None or raw_message.strip() == msg.strip()
    if len(open_asks) == 1 and direct_terminal and direct_input:
        # A single pending question has an unambiguous target. Persist the actual
        # user's words, never a classifier-generated terminal assertion.
        led.add(open_asks[0], msg, session=session_id, card_id=bind(open_asks[0]))
        led.set_open_asks(session_id, [])
        return
    if not open_asks and not strong:
        return
    if not (strong or core.looks_like_answer(msg)):
        return
    answered: list[dict] = []
    try:
        answered = judge_mod.classify_answer(msg, open_asks, _llm())
    except Exception as e:
        core.log_event("l4_classify_error", error=repr(e))
    if not answered and strong:  # model down or silent: a strong dismissal is still recorded
        topic = (open_asks[0] if open_asks else _last_assistant_text(history)[:160]) or "asks in general"
        answered = [{"i": -1, "topic": topic, "answer": msg[:160]}]
    for a in answered:
        # Bind to a card only through the shown ask the user answered (never the classifier's topic, never a
        # general dismissal): only then may another chat asking about that same card read this answer.
        i = a.get("i")
        card = bind(open_asks[i]) if type(i) is int and 0 <= i < len(open_asks) else ""
        led.add(a["topic"], msg, session=session_id, retire=False, card_id=card)
    if answered:
        answered_indices = {a.get("i") for a in answered if type(a.get("i")) is int and a["i"] >= 0}
        # A general dismissal (-1) is not proof that every distinct question was
        # answered. Keep unmatched pending items available for a later answer.
        led.set_open_asks(session_id, [ask for i, ask in enumerate(open_asks) if i not in answered_indices])
        core.log_event("l4_answered", session=session_id, n=len(answered))


# ---- tool log -----------------------------------------------------------------------------------------
def post_tool_call(tool_name: str = "", args: Any = None, result: Any = None, session_id: str = "", **_: Any) -> None:
    if tool_name == "kanban_create" and isinstance(args, dict):
        try:
            superseding_create.after_create(core, args, result, session_id)
        except Exception as e:
            core.log_event("superseding_create_cleanup_error", session=session_id, error=repr(e))
    if session_id:
        LOG.add(session_id, tool_name, args, result)
        # Keep ETA evidence for 15 minutes across turn-log resets; same session only.
        try:
            rows = _DESKTOP_TOOLS.setdefault(session_id, [])
            now = time.time()
            rows[:] = [r for r in rows if now - r['t'] <= desktop_reopen.MAX_AGE]
            if desktop_reopen._COMMAND.search(str(args)):
                rows.append({'tool': tool_name, 'args': str(args), 'result': result, 't': now})
                del rows[:-60]
        except Exception as e:
            core.log_event('desktop_reopen_error', session=session_id, error=repr(e)[:300])


# ---- L2 -----------------------------------------------------------------------------------------------
# A refused ask (closed lifecycle, recorded terminal answer, stopped workflow, unreconcilable approval) is first
# HELD with a nudge naming the ask and why, so the agent resends without it. Only once the hold budget is spent
# is the reply replaced, and then by the draft minus the refused ask sentences plus one plain sentence on why.
# A bare "I withheld a request" notice is the last resort when the ask cannot be cut out cleanly.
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
    # Detection returns normalized units, not source spans: bold is removed,
    # inline code/quotes become X, and checklist items inherit their heading.
    # Match those units before literal deletion destroys their source context.
    # Drop a matching source line conservatively rather than guessing offsets
    # through normalization (which could leave part of the instruction behind).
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
    reopened = _desktop_reopen_gate(session_id, 'pre_final_gate', final_response, turn_messages,
                                   attempt < budget)
    if reopened is not None:
        record_verdict(session_id, 'held', final_response)
        return {'hold': True, 'nudge': reopened['message']}
    # Exact source reconciliation must not fail open when unrelated history or
    # audit storage is corrupt. Reporting is best-effort, suppression is not.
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
        denial = None if howto else _superseding_reply_hold(session_id, final_response, attempt, budget)
        if denial is not None:
            record_verdict(session_id, "held", final_response)
            return denial
        replanned = None if howto else _replan_reply_hold(session_id, asks, attempt, budget, final_response)
        if replanned is not None:
            record_verdict(session_id, "held", final_response)
            return replanned
        held = None if howto else _handoff_gate(session_id, final_response, turn_messages, attempt)
        if held is not None and attempt < budget:
            return held
        if held is not None:
            # A hold cannot protect a draft after the core retry budget ends.
            # Continue through the same rejection/ledger-clear path as the judge.
            verdicts = [{"i": 0, "verdict": "unverified", "reason": "Handoff was not opened."}]
        elif asks:
            tools = core.merge_tool_logs(core.tools_from_messages(turn_messages or []), LOG.get(session_id))
            repeat = None if howto else _repeat_gate(session_id, asks, attempt, budget, final_response)
            if repeat is not None:
                return repeat
            # Re-read evidence even when the draft text has not changed.
            verdicts = run_judge(session_id, asks, tools, final_response)
        else:
            return None
        bad = judge_mod.bad(verdicts)
        rejected = bool(bad)
        core.log_event("verdict", session=session_id, attempt=attempt, asks=asks,
                       verdicts=[(v["verdict"], v.get("reason", "")) for v in verdicts])
        if not bad:
            ledger().set_open_asks(session_id, asks)
            _record_shown(session_id, asks, final_response)
            record_verdict(session_id, "ok", final_response)
            return None
        if attempt < budget:
            record_verdict(session_id, "held", final_response)
            return {"hold": True, "nudge": judge_mod.nudge(asks, verdicts)}
        record_verdict(session_id, "unverified", final_response)
        # The judge's held asks still fail after the retry budget: drop them, keep the rest of the reply.
        return _refuse(session_id, "unverified", final_response, asks,
                       "It did not pass the current-state check.", budget, budget, howto=howto)
    except Exception as e:
        # Reporting/pending-ledger failures must not resurrect a rejected draft.
        # Preserve the existing fail-open policy only before a rejection exists.
        if rejected:
            return {"replace": "I withheld a request that did not pass the current-state check. "
                    "No action or approval is requested by this notice."}
        core.log_event("gate_error", session=session_id, error=repr(e))
        return None


def _denied_wait_gate(session_id: str, draft: str, attempt: int, budget: int) -> dict | None:
    """Hold a reply that says nothing waits on David while a card linked to this chat is blocked on him with a
    human_request the reply doesn't name (self-heal agent-d9399023fc). Deterministic; fails open; released past
    the hold budget."""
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
    """Hold a reply that restates an ask this chat already showed REPEAT_MAX_SHOWN times in 48 h with no new fact
    (self-heal agent-31a66d274a). Deterministic, before the judge: the judge passes a true, unanswered ask as ok
    every time, so only a count stops the restatement. Past the hold budget the reply goes on to the judge as
    before. Fails open."""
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
    """A reply that hands a terminal/password step to David (\"run `sudo ...` on the mini\", \"add the key to
    authorized_keys\") is refused unless this turn already opened a terminal for him: the agent must call
    run_in_user_terminal itself. Deterministic (no model call), so it holds even when the judge is down."""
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
    return None  # nudged twice already: deliver (the normal ask judge still runs) rather than loop


# core may buffer streamed final text while this hook is registered, so a held draft never reaches the screen
pre_final_gate.needs_buffer = True  # type: ignore[attr-defined]
pre_final_gate.accepts_hold_budget = True  # type: ignore[attr-defined]
# core skips gate hooks in cron/kanban/subagent runs unless they opt in; _gate_eligible then lets only bot crons through
pre_final_gate.include_background = True  # type: ignore[attr-defined]


# ---- L3 -----------------------------------------------------------------------------------------------
CHECK_MSG = (
    "ask-gate: refused. This {what} says David has to act or decide, but it has no verified `Checked:` line. "
    "Check the premise first with a tool call in THIS turn (kanban_show for a card, the CLI/API that proves the "
    "state, token-broker scopes for a permission), then add a line `Checked: <tool or command you ran> — <one line "
    "of its output>` and retry. If a token-broker minter scope, ssh host or signed-in browser can do it, do it "
    "instead of asking. {extra}")
_WORKER_NO_ASK_KINDS = {"dependency", "time", "transient"}


def _tools_now(session_id: str) -> list[dict]:
    return LOG.get(session_id)


_DESKTOP_HELD: dict[str, int] = {}
_DESKTOP_TOOLS: dict[str, list[dict]] = {}


def _desktop_reopen_gate(session_id: str, surface: str, text: str, messages=None,
                         can_hold: bool = True) -> dict | None:
    """Bounded per-session lint; proof errors fail open without changing other ask gates."""
    try:
        if not desktop_reopen.asks(text):
            return None
        tools = list(_DESKTOP_TOOLS.get(session_id, [])) + _tools_now(session_id)
        tools += desktop_reopen.message_tools(messages or [])
        if desktop_reopen.ready(tools):
            return None
        n = _DESKTOP_HELD.get(session_id, 0)
        if n >= desktop_reopen.MAX_HOLDS or not can_hold:
            core.log_event('desktop_reopen_released', session=session_id, tool=surface, holds=n)
            return None
        _DESKTOP_HELD[session_id] = n + 1
        core.log_event('desktop_reopen_hold', session=session_id, tool=surface, attempt=n)
        return {'action': 'block', 'message': desktop_reopen.HOLD_MESSAGE}
    except Exception as e:
        core.log_event('desktop_reopen_error', session=session_id, tool=surface, error=repr(e)[:300])
        return None


def _desktop_reopen_tool_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    if tool_name == 'action_request' and 'withdraw' not in args:
        req = args.get('request')
        if not isinstance(req, dict):
            return None
        text = str(req.get('title') or '') + '\n' + json.dumps(req.get('scope') or '', ensure_ascii=False)
    elif tool_name in ('kanban_create', 'kanban_block') and isinstance(args.get('human_request'), dict):
        text = str(args['human_request'].get('action') or '')
    else:
        return None
    return _desktop_reopen_gate(session_id, tool_name, text)


def _reconcile_prose(session_id: str, surface: str, asks: list[str]) -> dict | None:
    # This is candidate text, not a validated request or authority. Resolvers
    # classify the action and obtain exact scope/head from their own store.
    for ask in asks:
        context = {"session_id": session_id, "tool_name": surface,
                   "human_request": {"action": ask}}
        result = lifecycle.preflight(context) or approval_reconciliation.preflight(context)
        if result is not None:
            return result
    return None


RETIRED_MSG = ("ask-gate: this ask was retired by a recorded terminal user answer (revoked, cancelled, completed "
               "or impossible). Do not ask again; if the user explicitly reopened it, record the reopen first.")
UNKNOWN_RETIREMENT_MSG = ("ask-gate: retirement state is unavailable, so this ask is held. Park the work without "
                          "asking the user and retry once the ledger is readable.")


def _retired_block(session_id: str, asks: list[str], cards: list[str] | None = None) -> dict | None:
    """Durable terminal answers precede judgment on structured ask surfaces; unknown state fails closed."""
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


# Process-local one-shot lint, not a new authorization or durable refusal policy.
# Do not reset on a turn boundary: an unchanged retry must pass this lint.
_PR_FILING_HELD: set[tuple[str, str, str]] = set()


def _pr_filing_hold(session_id: str, tool_name: str, args: dict, request: dict) -> dict | None:
    row = {"human_request": request, "title": args.get("title"), "body": args.get("body")}
    if not pr_approval_request.looks_like_pr_approval(row) or pr_approval_request.request_target(row) is not None:
        return None
    ask = json.dumps({k: request[k] for k in ("action", "scope")}, sort_keys=True)
    key = (session_id, tool_name, core.text_hash(ask))
    if key in _PR_FILING_HELD:
        return None
    _PR_FILING_HELD.add(key)
    return {"action": "block", "message":
            "ask-gate: PR approval wording held once. " + pr_approval_request.parse_failure_reason(row)
            + " Canonical wording: " + pr_approval_request.canonical_wording(row)
            + " Fill missing placeholders and the actual unblock/archive outcomes; do not broaden authorization. "
              "Retrying this same ask passes this wording check, but all existing checks still apply. "
              "This notice grants no approval and changes no task state."}


# Process-local one-shot holds, like _PR_FILING_HELD: a retry of the same ask (or reply) passes this check.
_SUPERSEDING_HELD: set[tuple[str, str, str]] = set()
# Reply/clarify rewrites share one budget, reset by the next user turn.
_SUPERSEDING_REPLY_HELD: set[str] = set()
# One bounded candidate snapshot per held draft. Reconciliation names that snapshot, not the next page.
_SUPERSEDING_ASK_SNAPSHOTS: dict[tuple[str, str, str], list[set[str]]] = {}


def _superseding_ask_hold(session_id: str, tool_name: str, args: dict, request: dict) -> dict | None:
    """Hold an approval ask once when open/recently-done cards on its subject go unnamed (agent-4ee5f101e2).
    Fails open: a board read error never blocks the ask."""
    if request.get("interaction") != "approval" or superseding.off():
        return None
    try:
        query = "\n".join([str(args.get("title") or ""), request["action"], request["scope"]])
        named = "\n".join([query, str(args.get("body") or ""), str(args.get("reason") or ""),
                           request["evidence"], request["why_human"]])
        own = {str(x) for x in (args.get("task_id"), os.environ.get("HERMES_KANBAN_TASK")) if x}
        # Reconciliation edits action/scope by design. Keep the presented snapshot at the filing
        # identity, but do not exempt every future approval on that card/title.
        filing = (str(args.get("idempotency_key") or args.get("title") or "")
                  if tool_name == "kanban_create" else str(args.get("task_id") or ""))
        filing_key = (session_id, tool_name, core.text_hash(filing or query))
        key = (session_id, tool_name, core.text_hash((filing or "") + "\n" + query))
        named_ids = set(superseding._CARD_ID.findall(named))
        reconciled = any(shown <= named_ids for shown in _SUPERSEDING_ASK_SNAPSHOTS.get(filing_key, []))
        if key in _SUPERSEDING_HELD or reconciled:
            core.log_event("superseding_released", tool=tool_name, session=session_id)
            return None
        hits = superseding.matches(core, query, named, exclude=own,
                                   subject=str(args.get("title") or request["scope"]))
    except Exception as e:
        core.log_event("superseding_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None
    if not hits:
        return None
    _SUPERSEDING_HELD.add(key)
    _SUPERSEDING_ASK_SNAPSHOTS.setdefault(filing_key, []).append({h["id"] for h in hits})
    core.log_event("superseding_held", tool=tool_name, session=session_id,
                   cards=[(h["id"], h["score"]) for h in hits])
    return {"action": "block", "message": superseding.ask_message(core, hits)}


def _superseding_reply_hold(session_id: str, text: str, attempt: int, budget: int,
                            surface: str = "reply") -> dict | None:
    """Reconcile spend/change asks once per user turn, never ordinary decision reports."""
    if attempt >= budget or superseding.off() or session_id in _SUPERSEDING_REPLY_HELD:
        return None
    try:
        if not superseding.decision_ask(core, text):
            return None
        users = _user_msgs(session_id)
        last = users[-1] if users else ""
        hits = superseding.matches(core, last + "\n" + text, text)
    except Exception as e:
        core.log_event("superseding_error", tool=surface, session=session_id, error=repr(e)[:300])
        return None
    if not hits:
        return None
    _SUPERSEDING_REPLY_HELD.add(session_id)
    core.log_event("superseding_held", tool=surface, session=session_id,
                   cards=[(h["id"], h["score"]) for h in hits])
    return {"hold": True, "nudge": superseding.reply_message(core, hits)}


# Process-local hold counts per (session, tool, ask hash): an unchanged ask is held MAX_HOLDS times, then passes.
_REPLAN_HELD: dict[tuple[str, str, str], int] = {}


def _replan_hold(session_id: str, tool_name: str, text: str, chat: bool = False) -> dict | None:
    """Hold an ask that hands David "end the approved goal unmet, or new approach/expand scope" without naming a
    changed limit (self-heal agent-866a12f54f). Deterministic; fails open."""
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


# Process-local hold counts per (session, tool, ask hash), like _REPLAN_HELD.
_AGENT_CONDITION_HELD: dict[tuple[str, str, str], int] = {}


def _agent_condition_hold(session_id: str, tool_name: str, request: dict) -> dict | None:
    """Hold a human_request whose human-only reason is a condition another agent set (operator/orchestrator/creator
    steer, card comment, own rule) and that quotes nothing David said (self-heal agent-ad97832ad7). Deterministic,
    bounded to agent_condition.MAX_HOLDS per unchanged ask; fails open."""
    try:
        hit = agent_condition.hit(request)
        if hit is None:
            return None
        ask = json.dumps({k: request.get(k) for k in ("action", "why_human")}, sort_keys=True)
        key = (session_id, tool_name, core.text_hash(ask))
        n = _AGENT_CONDITION_HELD.get(key, 0)
        if n >= agent_condition.MAX_HOLDS:
            core.log_event("agent_condition_released", tool=tool_name, session=session_id, holds=n, quote=hit["quote"])
            return None
        _AGENT_CONDITION_HELD[key] = n + 1
        core.log_event("agent_condition_hold", tool=tool_name, session=session_id, attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", quote=hit["quote"])
        return {"action": "block", "message": agent_condition.HOLD_MESSAGE}
    except Exception as e:
        core.log_event("agent_condition_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


# Process-local hold counts per (session, tool, card or request title), like _OWNER_RECOMMENDATION_HELD.
_MERGE_ASK_HELD: dict[tuple[str, str, str], int] = {}


def _merge_ask_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    """Hold an ask that hands David the merge of a PR while naming no limit only he can change (self-heal
    agent-b62d798d7d). Covers human_request on kanban_block / kanban_create and action_request approvals/choices.
    Runs before the chat-delivery and judge checks so the refusal names the real fix. Deterministic, bounded to
    merge_ask.MAX_HOLDS per (session, tool, card or title); fails open."""
    try:
        if tool_name == "action_request":
            req = args.get("request")
            if "withdraw" in args or not isinstance(req, dict):
                return None
            found = merge_ask.action_request_hit(req)
            ident = " ".join(str(req.get("title") or "").split())
        elif tool_name in ("kanban_block", "kanban_create") and isinstance(args.get("human_request"), dict):
            found = merge_ask.hit(args["human_request"])
            ident = next(iter(_block_card(tool_name, args)), "") or str(args.get("title") or "")
        else:
            return None
        if found is None:
            return None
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


# Process-local hold counts per (session, tool, blocked card), not per ask text: an agent rewords a held ask, and a
# text key would restart the bound on every rewording, holding a real ask whose limit the regex misses forever.
_OWNER_RECOMMENDATION_HELD: dict[tuple[str, str, str], int] = {}


def _owner_recommendation_hold(session_id: str, tool_name: str, request: dict, card: str = "") -> dict | None:
    """Hold a human_request that asks David to pick between options inside the card's limits, naming no money,
    credential/write permission, other people, safety, threshold, human-only step or David rule (red-sweep slug
    owner-recommendation-not-applied). Deterministic, bounded to owner_recommendation.MAX_HOLDS per (session, tool,
    card) however the ask is reworded (blocked kanban_create: per session and tool); fails open."""
    try:
        hit = owner_recommendation.hit(request)
        if hit is None:
            return None
        key = (session_id, tool_name, card or "")
        n = _OWNER_RECOMMENDATION_HELD.get(key, 0)
        if n >= owner_recommendation.MAX_HOLDS:
            core.log_event("owner_recommendation_released", tool=tool_name, session=session_id, holds=n,
                           quote=hit["quote"])
            return None
        _OWNER_RECOMMENDATION_HELD[key] = n + 1
        core.log_event("owner_recommendation_hold", tool=tool_name, session=session_id, attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", quote=hit["quote"])
        return {"action": "block", "message": owner_recommendation.HOLD_MESSAGE}
    except Exception as e:
        core.log_event("owner_recommendation_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


_UNBLOCK_CARD_HELD: dict[tuple[str, str, str], int] = {}


def _brief_card(tool_name: str, args: dict) -> str:
    """Bound key for unblock_card_hold: the blocked card, or for a blocked create its idempotency key / title, so
    one session's briefless creates don't share a single budget (a retitle is capped by MAX_CREATE_HOLDS)."""
    card = next(iter(_block_card(tool_name, args)), "")
    if card or tool_name != "kanban_create":
        return card
    return "create:" + str(args.get("idempotency_key") or args.get("title") or "").strip()[:200]


def _unblock_card_hold(session_id: str, tool_name: str, request: dict, card: str = "") -> dict | None:
    """Hold a blocked card whose human_request lacks the decision brief (Tried / Situation / Options / Recommend,
    one '(recommended)' choice) that try-to-unblock + generate-unblock-card produce. Deterministic, bounded to
    unblock_card_quality.MAX_HOLDS per (session, tool, card); fails open."""
    try:
        hit = unblock_card_quality.hit(request)
        if hit is None:
            return None
        key = (session_id, tool_name, card or "")
        n = _UNBLOCK_CARD_HELD.get(key, 0)
        total_key = (session_id, tool_name, "<creates>")
        creates = _UNBLOCK_CARD_HELD.get(total_key, 0) if tool_name == "kanban_create" else 0
        if n >= unblock_card_quality.MAX_HOLDS or creates >= unblock_card_quality.MAX_CREATE_HOLDS:
            core.log_event("unblock_card_released", tool=tool_name, session=session_id, holds=n,
                           missing=hit["missing"])
            return None
        _UNBLOCK_CARD_HELD[key] = n + 1
        if tool_name == "kanban_create":
            _UNBLOCK_CARD_HELD[total_key] = creates + 1
        core.log_event("unblock_card_hold", tool=tool_name, session=session_id, attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", missing=hit["missing"])
        return {"action": "block", "message": hit["message"]}
    except Exception as e:
        core.log_event("unblock_card_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


def _card_body(tool_name: str, args: dict) -> str:
    """The acceptance text the ask is checked against: a blocked create's body, else the blocked card's body."""
    if tool_name == "kanban_create":
        return str(args.get("body") or "")
    card = next(iter(_block_card(tool_name, args)), "")
    if not card:
        return ""
    for path in core.boards():
        try:
            c = core._ro_connect(path, timeout=2)
            try:
                row = c.execute("select body from tasks where id=?", (card,)).fetchone()
            finally:
                c.close()
        except Exception:
            continue
        if row is not None:
            return str(row[0] or "")
    return ""


_ASK_CONTEXT_HELD: dict[tuple[str, str, str], int] = {}


def _ask_context_hold(session_id: str, tool_name: str, args: dict, request: dict, card: str = "") -> dict | None:
    """Hold an ask David cannot resolve from its panel alone (ask_context.missing), or one the card's own
    acceptance does not need (ask_context.acceptance_met). Bounded to ask_context.MAX_HOLDS per (session, tool,
    card) so a misread never strands a real ask; fails open."""
    try:
        hit = ask_context.hit(request, _card_body(tool_name, args))
        if hit is None:
            return None
        key = (session_id, tool_name, card or "")
        n = _ASK_CONTEXT_HELD.get(key, 0)
        if n >= ask_context.MAX_HOLDS:
            core.log_event("ask_context_released", tool=tool_name, session=session_id, holds=n, rule=hit["rule"],
                           missing=hit["missing"])
            return None
        _ASK_CONTEXT_HELD[key] = n + 1
        core.log_event(hit["rule"], tool=tool_name, session=session_id, attempt=n,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", missing=hit["missing"])
        return {"action": "block", "message": hit["message"]}
    except Exception as e:
        core.log_event("ask_context_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


def _replan_reply_hold(session_id: str, asks: list[str], attempt: int, budget: int, reply: str = "") -> dict | None:
    """Chat-reply side of _replan_hold: bounded by the reply hold budget. An ask is read with its paragraph, since
    "Your call: which way?" carries the choice in the sentence before it."""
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


def _explicit_cards(tool_name: str, args: dict, request: dict) -> list[str]:
    """The task(s) a human_request is about: the card being blocked, plus cards its action or scope names.
    Evidence and why_human cite other cards as context (often to say they do NOT cover this), so not the task."""
    ids = set(core.card_ids(str(request.get("action") or "") + " " + str(request.get("scope") or "")))
    ids.update(_block_card(tool_name, args))
    return sorted(ids)


def _structural_ask_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    """Validate kanban_ask_human and structured human_request payloads structurally (zero prose-policing regexes)."""
    payload = args if tool_name == "kanban_ask_human" else args.get("human_request")
    if not isinstance(payload, dict):
        return {"action": "block", "message": "ask-gate: structural ask refused: ask payload must be an object."}
    if tool_name == "kanban_block" and str(args.get("kind") or "") in _WORKER_NO_ASK_KINDS:
        return {"action": "block", "message": "ask-gate: human_request cannot accompany dependency/time/transient blocks."}
    if tool_name == "kanban_create" and args.get("initial_status") != "blocked":
        return {"action": "block", "message": "ask-gate: human_request requires initial_status=blocked on creation."}
    gaps = core.structural_ask_gaps(payload, tool_name=tool_name)
    if gaps:
        core.log_event("l3_structural_ask_held", tool=tool_name, session=session_id, missing=gaps)
        return {"action": "block", "message": "ask-gate: structural ask refused: " + "; ".join(gaps)}
    cards = sorted(set(core.card_ids(str(payload.get("title") or "") + " " + str(payload.get("situation") or ""))) | set(_block_card(tool_name, args)))
    ask_label = str(payload.get("title") or args.get("title") or payload.get("situation") or "").strip()
    retired = _retired_block(session_id, [ask_label] if ask_label else [], cards)
    if retired is not None:
        return retired
    quote = ask_context.acceptance_met(payload, _card_body(tool_name, args))
    if quote is not None:
        core.log_event("acceptance_met", tool=tool_name, session=session_id, attempt=0,
                       task=os.environ.get("HERMES_KANBAN_TASK") or "", missing=[])
        return {"action": "block", "message": ask_context.ACCEPTANCE_MESSAGE.format(quote=quote)}
    core.log_event("l3_structural_ask", tool=tool_name, session=session_id, verdict="ok")
    return None


def _human_request_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    """Explicit asks fail closed without changing the ordinary chat/legacy prose gates."""
    if core.is_structural_ask(args.get("human_request"), tool_name=tool_name):
        return _structural_ask_gate(session_id, tool_name, args)
    try:
        request = core.validate_human_request(args["human_request"])
        kind = args.get("kind") if tool_name == "kanban_block" else args.get("block_kind")
        if kind in _WORKER_NO_ASK_KINDS:
            raise ValueError("human_request cannot accompany dependency/time/transient blocks")
        if tool_name == "kanban_create" and args.get("initial_status") != "blocked":
            raise ValueError("human_request requires initial_status=blocked on creation")
        physical = physical_asks.preflight(core, args, _block_card(tool_name, args))
        if physical is not None:
            return physical
        replanned = _replan_hold(session_id, tool_name, request["action"] + "\n" + request["why_human"])
        if replanned is not None:
            return replanned
        conditioned = _agent_condition_hold(session_id, tool_name, request)
        if conditioned is not None:
            return conditioned
        raw = args["human_request"]
        recommended = _owner_recommendation_hold(session_id, tool_name, dict(
            request, choices=raw.get("choices") if isinstance(raw, dict) else None),
            card=next(iter(_block_card(tool_name, args)), ""))
        if recommended is not None:
            return recommended
        filing = _pr_filing_hold(session_id, tool_name, args, request)
        if filing is not None:
            return filing
        held = _superseding_ask_hold(session_id, tool_name, args, request)
        if held is not None:
            return held
        context = {"session_id": session_id, "tool_name": tool_name,
                   "human_request": request, "args": args}
        reconciled = lifecycle.preflight(context) or approval_reconciliation.preflight(context)
        if reconciled is not None:
            return reconciled
        cards = _explicit_cards(tool_name, args, request)
        retired = _retired_block(session_id, [request["action"]], cards)
        if retired is not None:
            return retired
        # After reconciliation/retirement (an approved or retired ask gets that answer, not "rewrite the brief"),
        # before the evidence check and judge.
        briefless = _unblock_card_hold(session_id, tool_name, dict(
            request, choices=raw.get("choices") if isinstance(raw, dict) else None), card=_brief_card(tool_name, args))
        if briefless is not None:
            return briefless
        thin = _ask_context_hold(session_id, tool_name, args, dict(
            request, choices=raw.get("choices") if isinstance(raw, dict) else None), card=_brief_card(tool_name, args))
        if thin is not None:
            return thin
        tools = _tools_now(session_id)
        evidence = request["evidence"]
        claim = core.checked_line(evidence) or evidence
        if not core.checked_matches(claim, tools):
            raise ValueError("human_request.evidence matches no tool call made this turn; verify the actual action and scope")
        # Keep the complete contract in the ask itself: prose detectors and their sentence/length
        # caps must not select an unrelated sentence or drop a late field from this explicit ask.
        text = json.dumps(request, ensure_ascii=False)
        verdicts = _judge_explicit(session_id, tool_name, text, tools, cards)
        if verdicts is None:
            # Every reachable judge failed: no verdict exists. The deterministic checks above (schema,
            # evidence matching a tool call this turn, reconciliation, retirement) passed, so the ask goes
            # through visibly rather than turning into a hidden wait.
            core.log_event("l3_human_request", tool=tool_name, session=session_id, verdict="judge_unavailable")
            return None
        if not verdicts or judge_mod.bad(verdicts):
            raise ValueError("human_request was not verified: " + judge_mod.nudge([text], verdicts))
        core.log_event("l3_human_request", tool=tool_name, session=session_id, verdict="ok")
        return None
    except ValueError as e:  # a validation failure or a real verdict: the ask itself was refused
        core.log_event("l3_human_request_held", tool=tool_name, session=session_id, error=repr(e))
        return {"action": "block", "message": "ask-gate: human_request refused. " + str(e)
                + " Keep operational failures parked without a human_request; supply the actual action, why_human, "
                  "scope, evidence and interaction only when a human step is verified. Metadata is not authorization. "
                  "OS authentication is distinct from approval; use the supported user-terminal flow, never passwords in chat."}
    except Exception as e:  # the gate itself broke: say so, and never advise dropping the ask
        core.log_event("l3_human_request_gate_error", tool=tool_name, session=session_id, error=repr(e))
        return {"action": "block", "message": "ask-gate: could not check this human_request because the gate hit an "
                f"internal error ({type(e).__name__}). This is not a verdict on the ask: keep it, and retry the "
                "same call once. Do not park the card without it."}


def _judge_explicit(session_id: str, tool_name: str, text: str, tools: list[dict],
                    cards: list[str] | None = None) -> list[dict] | None:
    """Verdicts from the configured judge, else from the class fallbacks (fast, standard, deep; subscription
    only). None when no judge was reachable. A verdict, good or bad, is final: it never falls back."""
    errors = []
    try:
        return run_judge(session_id, [text], tools, text, structured=True, cards=cards)
    except judge_mod.JudgeUnavailable as e:
        errors.append(("configured", str(e)))
    for name, llm in FALLBACKS():
        try:
            verdicts = run_judge(session_id, [text], tools, text, structured=True, llm=llm, cards=cards)
        except judge_mod.JudgeUnavailable as e:
            errors.append((name, str(e)))
            continue
        core.log_event("judge_fallback", tool=tool_name, session=session_id, judge=name, errors=errors)
        return verdicts
    core.log_event("judge_unavailable", tool=tool_name, session=session_id, errors=errors)
    return None


_ACCESS_SCOPE_HELD: dict[tuple[str, str, str], int] = {}


def _access_scope_hold(session_id: str, tool_name: str, args: dict) -> dict | None:
    text = '\n'.join(str(args.get(k) or '') for k in ('title', 'body', 'reason', 'human_request'))
    request = args.get('human_request')
    policy = access_scope.tool_policy_request(request) if isinstance(request, dict) else None
    hit = policy or access_scope.regional_claim(text, _tools_now(session_id))
    if hit is None:
        return None
    key = (session_id, tool_name, core.text_hash(text))
    n = _ACCESS_SCOPE_HELD.get(key, 0)
    if n >= access_scope.MAX_HOLDS:
        return None  # existing ask/authorization gates still run
    _ACCESS_SCOPE_HELD[key] = n + 1
    rule = 'tool_policy_escalation' if policy else 'regional_access_scope'
    core.log_event(rule, session=session_id, tool=tool_name, attempt=n, **hit)
    message = access_scope.POLICY_MESSAGE if policy else access_scope.regional_message(hit)
    return {'action': 'block', 'message': message}


def pre_tool_call(tool_name: str = "", args: Any = None, session_id: str = "", **_: Any) -> dict | None:
    if _off() or not isinstance(args, dict):
        return None
    try:
        if tool_name == "kanban_create":
            try:
                reconciled_create = superseding_create.preflight(core, superseding, args, LOG.get(session_id), session_id)
            except Exception as e:
                core.log_event("superseding_create_error", session=session_id, error=repr(e))
                return {"action": "block", "message": "ask-gate: superseding_create inventory/disposition could not be verified: " + str(e)}
            if reconciled_create is not None:
                return reconciled_create
        if tool_name in {"clarify", "kanban_create", "kanban_block", "kanban_ask_human"} and session_id:
            is_ask = (tool_name in {"clarify", "kanban_ask_human"} or args.get("human_request") is not None
                      or core.needs_checked(tool_name, args, _is_worker())[0])
            if is_ask:
                try:
                    stopped = ledger().workflow_stopped(session_id)
                except Exception as e:
                    core.log_event("retirement_unknown", session=session_id, error=repr(e))
                    return {"action": "block", "message": UNKNOWN_RETIREMENT_MSG}
            else:
                stopped = False
            if stopped:
                return {"action": "block", "message": "ask-gate: workflow is terminal by explicit user stop. "
                        "Do not request action or execute/reopen it without an explicit workflow resume."}
        if tool_name == "kanban_ask_human":
            return _structural_ask_gate(session_id, tool_name, args)
        if tool_name in ("kanban_create", "kanban_block") and core.is_structural_ask(args.get("human_request")):
            return _structural_ask_gate(session_id, tool_name, args)
        if tool_name == "clarify":
            questions = args.get("questions", [])
            candidates = [q["question"] for q in questions
                          if isinstance(q, dict) and isinstance(q.get("question"), str)] if isinstance(questions, list) else []
            reconciled = _reconcile_prose(session_id, tool_name, candidates) or _retired_block(session_id, candidates)
            if reconciled is not None:
                return reconciled
            denial = _superseding_reply_hold(session_id, "\n".join(candidates), 0, 1, surface="clarify")
            if denial is not None:
                return {"action": "block", "message": denial["nudge"]}
            replanned = _replan_hold(session_id, tool_name, "\n".join(replan.chat_hits(candidates)), chat=True)
            if replanned is not None:
                return replanned
        reopened = _desktop_reopen_tool_gate(session_id, tool_name, args)
        if reopened is not None:
            return reopened
        merged = _merge_ask_gate(session_id, tool_name, args)
        if merged is not None:
            return merged
        delivery = _chat_delivery_gate(session_id, tool_name, args)
        if delivery is not None:
            return delivery
        if tool_name == "kanban_complete" and _is_worker():
            return _worker_complete(session_id, args)
        if tool_name == "action_request":
            return _action_request_gate(session_id, args)
        if tool_name not in ("kanban_create", "kanban_block"):
            return None
        scoped = _access_scope_hold(session_id, tool_name, args)
        if scoped is not None:
            return scoped
        if args.get("human_request") is not None:
            return _human_request_gate(session_id, tool_name, args)
        candidate = str(args.get("reason") or "") if tool_name == "kanban_block" else (
            str(args.get("title") or "") + "\n" + str(args.get("body") or ""))
        found = core.find_asks(candidate)
        reconciled = _reconcile_prose(session_id, tool_name, found)
        if reconciled is not None:
            return reconciled
        if tool_name == "kanban_block" and str(args.get("kind") or "") in _WORKER_NO_ASK_KINDS:
            return None
        if tool_name == "kanban_block" or args.get("initial_status") == "blocked":
            replanned = _replan_hold(session_id, tool_name, candidate)
            if replanned is not None:
                return replanned
        # The card being blocked is the ask's task even when the prose reason does not repeat its id.
        own = _block_card(tool_name, args)
        reconciled = _retired_block(session_id, found, sorted(set(core.card_ids(" ".join(found)) + own)))
        if reconciled is not None:
            return reconciled
        gated, text = core.needs_checked(tool_name, args, _is_worker())
        if not gated or "Filed automatically by the `open-asks` plugin" in text:
            return None
        what = ("blocked card" if args.get("initial_status") == "blocked" else "card") if tool_name == "kanban_create" else "block"
        tools = _tools_now(session_id)
        claim = core.checked_line(text)
        if not claim:
            return {"action": "block", "message": CHECK_MSG.format(what=what, extra="(No `Checked:` line found.)")}
        if not core.checked_matches(claim, tools):
            return {"action": "block", "message": CHECK_MSG.format(
                what=what, extra=f"(Your Checked line \"{claim[:100]}\" matches no tool call made this turn.)")}
        sents = core.find_leftovers(text) + [a for a in core.find_asks(text) if a not in core.find_leftovers(text)]
        sents = sents or [str(args.get("title") or text)[:200]]
        verdicts = run_judge(session_id, sents[:6], tools, text,
                             cards=sorted(set(core.card_ids(" ".join(sents[:6])) + own)))
        core.log_event("l3_verdict", tool=tool_name, session=session_id,
                       verdicts=[(v["verdict"], v.get("reason", "")) for v in verdicts])
        if judge_mod.bad(verdicts):
            return {"action": "block", "message": "ask-gate: refused after the judge read the card. "
                    + judge_mod.nudge(sents, verdicts).split("\n", 1)[1]}
        return None
    except Exception as e:
        core.log_event("l3_error", error=repr(e))
        return None


# action_request (user-steps) publishes an approval/choice card directly, so it is an explicit ask like a blocked
# card. Held at most twice per (session, title): the third identical publish passes, so a wrong verdict on a real
# new decision costs two nudges, never a silent wait.
_AR_HELD: dict[tuple[str, str], int] = {}
_AR_MAX_HOLDS = 2
_AR_BLOCKING = ("already_answered", "agent_can_do")
# Large-input policy for the rendered ActionRequest identity the judge reads (~6k tokens, sent at most twice
# within the hook's budget). Structured fields (ids, limits, exclusions, outcomes, choices, source refs) come
# first, each item clipped at _AR_ITEM_CAP and all of them together at half the cap; the plan markdown fills the
# rest, head and tail kept around an explicit marker when it overflows. ANY clip or cut makes the identity
# incomplete, and an incomplete identity cannot ground "David already approved exactly this": a repeat verdict on
# it never holds (agent_can_do still does).
AR_IDENTITY_CAP = 24000
_AR_ITEM_CAP = 1500


def _clip(value: Any, cap: int = _AR_ITEM_CAP) -> tuple[str, bool]:
    s = " ".join(str(value if value is not None else "").split())
    return (s, False) if len(s) <= cap else (s[:cap] + " [...]", True)


def _typed(d: dict, key: str, typ: type) -> Any:
    value = d.get(key)
    return value if isinstance(value, typ) else typ()


def _action_identity(args: dict, req: dict) -> tuple[str, bool]:
    """The complete action identity of an ActionRequest publish, as judge input: (text, truncated).

    Correctness cannot depend on where in the plan the distinguishing object, limits or provenance sit, so the
    whole request is rendered (t_01a1a58fa1eb1ff5: a 600-char cut dropped a new study's object and budget, and a
    reused "Stage B" label matched another study's approval)."""
    cut = False
    title, c = _clip(req.get("title"))
    cut |= c
    scope = _typed(req, "scope", dict)
    lines = [title]
    rid = args.get("requestId")
    rid_s, c = _clip(rid, 80) if rid else ("(new)", False)
    cut |= c
    rev_s, c = _clip(args.get("expectedRevision"), 20)
    cut |= c if "expectedRevision" in args else False
    lines.append(f"ActionRequest kind {_clip(req.get('kind'), 20)[0]}; requestId {rid_s}"
                 + (f"; expectedRevision {rev_s}" if "expectedRevision" in args else ""))

    def section(name: str, items: list[str]) -> None:
        nonlocal cut
        if items:
            lines.append(name + ":")
            for it in items:
                s, c = _clip(it)
                cut |= c
                lines.append("- " + s)

    section("LIMITS", [f"{x.get('key')}: {x.get('value')}" + (" (permission required)" if x.get("permissionRequired")
                                                              else "") if isinstance(x, dict) else str(x)
                       for x in _typed(req, "limits", list)])
    section("EXCLUSIONS", [str(x) for x in _typed(req, "exclusions", list)])
    section("OUTCOMES", [f"{k}: {v}" for k, v in _typed(req, "outcomes", dict).items()])
    section("CHOICES", [f"{x.get('label')} [{x.get('effect')}]" + (f": {x['explain']}" if x.get("explain") else "")
                        if isinstance(x, dict) else str(x) for x in _typed(req, "choices", list)])
    section("SOURCE REFS", [" ".join(f"{k}={x[k]}" for k in ("type", "id", "board", "profile", "gatewayId") if x.get(k))
                            if isinstance(x, dict) else str(x) for x in _typed(scope, "sourceRefs", list)])
    head = "\n".join(lines)
    if len(head) > AR_IDENTITY_CAP // 2:
        head = head[:AR_IDENTITY_CAP // 2] + "\n[... structured fields cut by ask-gate's size cap ...]"
        cut = True
    plan = str(scope.get("markdown") or "").strip()
    if plan:
        room = max(AR_IDENTITY_CAP - len(head) - 120, 2000)
        if len(plan) > room:
            keep_head, keep_tail = room * 2 // 3, room // 3
            plan = (plan[:keep_head] + f"\n[... {len(plan) - keep_head - keep_tail} chars of scope omitted by "
                    "ask-gate's size cap ...]\n" + plan[-keep_tail:])
            cut = True
        head += f"\nSCOPE (complete={bool(scope.get('complete'))}):\n" + plan
    return head, cut


def _source_ref_cards(req: dict) -> list[str]:
    """An ActionRequest's explicit tasks: card ids in its scope.sourceRefs only. Plan markdown, limits and choices
    cite cards as context, which must not import answers bound to those cards from other chats."""
    refs = _typed(_typed(req, "scope", dict), "sourceRefs", list)
    return sorted({str(x.get("id")) for x in refs if isinstance(x, dict) and core.is_card_id(str(x.get("id") or ""))})


def _session_rows(session_id: str) -> list[tuple[str, str, Any]]:
    """This chat's user and tool rows (role, content, timestamp), oldest first, for approval_reuse."""
    c = core._ro_connect(core.home() / 'state.db', timeout=2)
    try:
        cols = {r[1] for r in c.execute("pragma table_info(messages)")}
        ts = "timestamp" if "timestamp" in cols else "null"
        return c.execute(f"select role, content, {ts} from messages where session_id=? and role in ('user','tool') "
                         "and (content like 'Canonical user decision.%' or content like '%\"receipt\"%') order by id",
                         (session_id,)).fetchall()
    finally:
        c.close()


def _action_request_gate(session_id: str, args: dict) -> dict | None:
    """Judge an action_request approval/choice against David's words from the whole chat (agent-ebedadaefd).
    Withdrawals, other kinds and an unreachable judge pass; only already_answered/agent_can_do block."""
    req = args.get("request")
    if not session_id or not isinstance(req, dict) or "withdraw" in args:
        return None
    if str(req.get("kind") or "") not in ("approval", "choice"):
        return None
    title = str(req.get("title") or "").strip()
    scope = req.get("scope")
    scope = scope if isinstance(scope, dict) else {}
    plan = str(scope.get("markdown") or "").strip()
    if not title and not plan:
        return None
    ask, truncated = _action_identity(args, req)
    key = (session_id, core.text_hash(title or plan))
    if _AR_HELD.get(key, 0) >= _AR_MAX_HOLDS:
        core.log_event("action_request_released", session=session_id, title=title[:160], holds=_AR_HELD[key])
        return None
    try:
        reuse = approval_reuse.check(req, lambda: _session_rows(session_id))
    except Exception as e:  # a detector error never blocks the publish
        core.log_event("approval_reuse_error", session=session_id, error=repr(e))
        reuse = None
    if reuse is not None:
        _AR_HELD[key] = _AR_HELD.get(key, 0) + 1
        core.log_event("action_request_held", session=session_id, title=title[:160], hold=_AR_HELD[key],
                       rule=reuse[0])
        return {"action": "block", "message": reuse[1]}
    users = _session_user_msgs(session_id, ask)
    tools = _tools_now(session_id)
    verdicts, errors = None, []
    for name, llm in [("configured", None)] + list(FALLBACKS()):
        try:
            verdicts = run_judge(session_id, [ask], tools, "(the ask above is the complete ActionRequest)",
                                 llm=llm, users=users, whole_request=True,
                                 label_basis=[title + "\n" + plan], cards=_source_ref_cards(req))
            break
        except judge_mod.JudgeUnavailable as e:
            errors.append((name, str(e)))
    if verdicts is None:
        core.log_event("action_request_judge_unavailable", session=session_id, title=title[:160], errors=errors)
        return None
    hits = [v for v in verdicts if v.get("verdict") in _AR_BLOCKING]
    if truncated and any(v.get("verdict") == "already_answered" for v in hits):
        core.log_event("action_request_repeat_unproven", session=session_id, title=title[:160], chars=len(plan),
                       reasons=[v.get("reason", "") for v in hits if v.get("verdict") == "already_answered"])
        hits = [v for v in hits if v.get("verdict") != "already_answered"]
    if not hits:
        core.log_event("action_request_judged", session=session_id, title=title[:160], truncated=truncated,
                       verdicts=[(v["verdict"], v.get("reason", "")) for v in verdicts])
        return None
    _AR_HELD[key] = _AR_HELD.get(key, 0) + 1
    core.log_event("action_request_held", session=session_id, title=title[:160], hold=_AR_HELD[key],
                   verdicts=[(v["verdict"], v.get("reason", ""), v.get("equivalence")) for v in hits])
    lines = [f"ask-gate: action_request \"{title[:160]}\" not published (David has NOT seen it)."]
    for v in hits:
        lines.append(f"- {v['verdict']}: {judge_mod._ADVICE.get(v['verdict'], '')}. {v.get('reason', '')}"
                     + (f" Do this: {v['how']}." if v.get("how") else ""))
        eq: dict = _typed(v, "equivalence", dict)
        src, req_q = str(eq.get("source_quote") or ""), str(eq.get("request_quote") or "")
        if src:
            # The verdict's own validated evidence, never a message picked by word overlap.
            lines.append(f"  Source evidence ({eq.get('source') or 'unknown'}): \"{src[:300]}\""
                         + (f", matched to this request's \"{req_q[:200]}\"" if req_q else ""))
        else:
            lines.append("  Source evidence: unavailable (the judge cited no verbatim source for this verdict).")
    lines.append("If David already asked for this change in this chat, or you can do it yourself, do the work now "
                 "within the limits he set; do not publish an approval for it. Publish again only if the request is "
                 "a genuinely new decision (new spend, scope or risk he has not covered), and say in the scope what "
                 "is new.")
    return {"action": "block", "message": "\n".join(lines)}


def _chat_delivery_gate(session_id: str, tool_name: str, args: dict) -> dict | None:
    """Refuse a human ask to deliver text into a Hermes chat: FINAL SEND / cross_session does that (agent-c25865e208).
    Deterministic, before any judge; fails open (a detector error never blocks the call)."""
    try:
        refused = chat_delivery.refused_targets(_tools_now(session_id)) if session_id else []
        ref = None
        request = args.get("human_request")
        if tool_name == "kanban_block" and str(args.get("kind") or "") not in _WORKER_NO_ASK_KINDS:
            ref = (chat_delivery.check_request(request, refused, str(args.get("reason") or "")) if request is not None
                   else chat_delivery.find_delivery(str(args.get("reason") or ""), refused=refused))
        elif tool_name == "kanban_create" and (args.get("initial_status") == "blocked" or request is not None):
            ref = (chat_delivery.check_request(request, refused, str(args.get("body") or "")) if request is not None
                   else chat_delivery.find_delivery(str(args.get("title") or "") + "\n" + str(args.get("body") or ""),
                                                    refused=refused))
        elif tool_name == "kanban_complete" and _is_worker():
            summary = str(args.get("summary") or args.get("result") or "")
            for s in core.find_leftovers(summary):
                if "FINAL SEND" in s.upper():
                    continue
                ref = chat_delivery.find_delivery(s, structured=True, refused=refused)
                if ref:
                    break
        if not ref and tool_name in ("kanban_block", "kanban_create") and (
                named := chat_delivery.named_chat_in_terminal_action(request)):
            # kanban-53e6157b2f: a user_terminal action that names its sole executor chat (delivery asks above
            # keep their FINAL SEND refusal).
            core.log_event("terminal_action_names_chat", tool=tool_name, session=session_id, named=named)
            return {"action": "block", "message": chat_delivery.terminal_chat_refusal(
                named, task_id=os.environ.get("HERMES_KANBAN_TASK", ""))}
        if not ref:
            return None
        core.log_event("chat_delivery_ask_refused", tool=tool_name, session=session_id, ref=ref)
        return {"action": "block", "message": chat_delivery.refusal(ref, worker=_is_worker(),
                                                                  task_id=os.environ.get("HERMES_KANBAN_TASK", ""))}
    except Exception as e:
        core.log_event("chat_delivery_error", tool=tool_name, session=session_id, error=repr(e)[:300])
        return None


FYI_PREFIX = "FYI (unverified, not an ask for David): "
# Core relays a FINAL SEND line only while the line starts with it (hermes_cli/kanban_final_send._HEAD): an FYI mark
# on such a leftover goes after the header, or the chat never receives the line.
_FINAL_SEND_HEAD = re.compile(r"^([\s>*`_-]*FINAL[ _]SEND\s+for\s+`?@session:[^\s:`]+`?:\s*)", re.I)


def _fyi(s: str) -> str:
    m = _FINAL_SEND_HEAD.match(s)
    return m.group(1) + FYI_PREFIX + s[m.end():] if m else FYI_PREFIX + s


def _worker_complete(session_id: str, args: dict) -> dict | None:
    summary = str(args.get("summary") or args.get("result") or "")
    left = core.find_leftovers(summary)
    if not left:
        return None
    tools = _tools_now(session_id)
    verdicts = run_judge(session_id, left[:8], tools, summary)
    keep_ok = {left[v["i"]] for v in verdicts if v["verdict"] == "ok"}
    # an ask is only left standing if the judge approved it AND the handoff carries a matching Checked line
    claim = core.checked_line(summary)
    if claim and core.checked_matches(claim, tools):
        pass
    else:
        keep_ok = set()
    out = summary
    changed = False
    for s in left:
        if s in keep_ok or FYI_PREFIX in s:
            continue
        out = out.replace(s, _fyi(s), 1)
        changed = True
    core.log_event("worker_handoff", session=session_id, leftovers=left, rewritten=changed)
    if not changed:
        return None
    key = "summary" if args.get("summary") else "result"
    return {"action": "modify", "args": {key: out}}


_PREWARMED = {"done": False}


def _prewarm() -> None:
    """The first aux call of a process can take 20+ s (client + credential-pool setup); core gives a gate hook 30 s.
    Pay that cost once, in the background, from the first chat turn: it must run inside the agent's context
    (profile-scoped secrets are context-bound), so the thread runs a copy of the caller's contextvars."""
    if _PREWARMED["done"] or _off() or _is_worker() or os.environ.get("ASK_GATE_NO_PREWARM"):
        return
    _PREWARMED["done"] = True
    import contextvars
    import threading

    def go():
        try:
            prov, model = _model_cfg()
            judge_mod.aux_llm("Reply with the single word ok.", "ok", timeout=40.0, max_tokens=5, provider=prov, model=model)
        except Exception as e:
            core.log_event("prewarm_error", error=repr(e)[:300])
    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(go,), name="ask-gate-prewarm", daemon=True).start()


WARM_JOIN_S = 4.0  # ordinary-process default; always-on backend defaults to zero, explicit env overrides either


def _warm_join_s() -> float:
    # The always-on backend must hand off app/auth startup without waiting for
    # unrelated card projection warming. cmd_backend supplies its TCP port,
    # not a boolean; this marker is removed later by the post-bind watchdog.
    # Keep ordinary first-turn behavior and bound parsing of invalid values.
    raw_port = os.environ.get("HERMES_ALWAYS_ON_BACKEND", "")
    backend = len(raw_port) <= 5 and raw_port.isascii() and raw_port.isdecimal() and 0 < int(raw_port) < 65536
    default = 0.0 if backend else WARM_JOIN_S
    try:
        return max(0.0, float(os.environ.get("ASK_GATE_WARM_JOIN_S", default)))
    except ValueError:
        return default


def _warm_projection(join: float = 0.0) -> None:
    """Run core's chat-projection warm-up (core.warm_projection) on a daemon thread and wait up to ``join`` seconds
    for it. A fresh process's first read takes 2.4-2.6 s live on the MacBook, over the turn's 2 s bound: a turn
    arriving right after a bare background start still timed out (complete=False), so register pays the cold read
    at load, bounded so a hung read never stalls startup (the daemon thread keeps the single-flight lock)."""
    if _off() or _is_worker() or os.environ.get("ASK_GATE_NO_PREWARM"):
        return
    import contextvars
    import threading
    ctx = contextvars.copy_context()  # profile-scoped home resolution is context-bound, as in _prewarm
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
