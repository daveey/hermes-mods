"""/api/plugins/inbox — REST for the Desktop Unified Attention Inbox (see ../store.py, ../card_types.py).

GET  /ping                      {ok, api}   (api 4 = unified attention inbox: items + asks + social_sessions + riff)
GET  /items                     {items:[...], asks:[...], social_sessions:[...], profile, feed}
POST /items                     {title, body, accept_prompt?, key?, poster?, cwd?, prompt_label?, type?, fields?}
                                 -> {session_id, updated}
GET  /items/{sid}[?profile=p]    item (any state) or 404
POST /items/{sid}/act[?profile=p]      {action, input?} run a card action; prompt actions return {prompt}
POST /items/{sid}/riff[?profile=p]     {input} revise an open card or social session in-place; returns {prompt, keep_in_inbox: true}
POST /items/{sid}/accept[?profile=p]   alias for act(first prompt action); returns {accept_prompt, ...};
                                 409 on a card with resolve actions (an older Desktop's Do it)
POST /items/{sid}/archive[?profile=p]  archive the session (outcome 'archived')
POST /items/{sid}/junk[?profile=p]     archive + mute the poster family + file a five-whys card
POST /decide                     proxy human ask decision to Aurora CP
POST /card-action                proxy human card action (release/retry/archive/undefer) to Aurora CP
GET  /vetting/summary            proxy auto-vetter summary metrics to Aurora CP
GET  /vetting/history            proxy auto-vetter run history to Aurora CP
POST /vetting/{run_id}/feedback  proxy human spot-check feedback to Aurora CP
GET  /peek?session=S[&profile=p] {ok, session_id, messages:[...]} last 8 user/assistant messages
GET  /outcome?key=K[&profile=p]  {found, state, outcome, value, fields, at, session_id, type, task}
GET  /types[?profile=p]          {types:[...]}
GET  /types/{name}[?profile=p]   the resolved type (with source) or 404
PUT  /types/{name}[?profile=p]   {spec} or the spec itself -> define an ad-hoc local type

Push: `plugin.inbox.changed` {feed, seq} on the gateway event stream whenever an inbox sidecar
(`<home>/inbox/inbox.db`, plus every named profile's on the root dashboard) is written: a post, an
update of a keyed card, an act/accept/archive/junk/settle, from ANY process (agent tool, CLI, cron,
this API). A watcher thread compares the sidecar files' stat (db, -wal, -journal) every WATCH_TICK_S
and pushes on the tick after the one that first saw a change (a half-done write is one push; a sidecar
written more often than every tick still pushes every two ticks); a write through this API pushes at once. `feed` (hostname:pid) is also on every GET /items answer, so the Desktop re-reads only the
connection that changed. The watcher starts on the first GET /items, i.e. only in the process that
serves a Desktop, with a separate watcher per resolved profile home. Each keeps its feed's first
request context; a root feed and a named feed never reuse each other's watcher. A session archived or un-hidden through
another door (core's sidebar) touches state.db only: the Desktop's 5-minute safety poll covers that.
"""
from __future__ import annotations

import asyncio
import contextvars
import importlib.util
import logging
import os
import re
import socket
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, HTTPException

router = APIRouter()
_STORE = Path(__file__).resolve().parents[1] / "store.py"
_AURORA_ASKS = Path(__file__).resolve().parents[2] / "session-panel" / "aurora_asks.py"
PLUGIN_ID = "inbox"
FEED_ID = f"{socket.gethostname()}:{os.getpid()}"
WATCH_TICK_S = float(os.environ.get("HERMES_INBOX_WATCH_TICK_S", "2"))
log = logging.getLogger("inbox.push")
_HELPER_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}
_HELPER_LOCK = threading.Lock()


def _load_helper(path: Path):
    """Load a sibling helper module by file path without touching ``sys.argv``."""
    p = Path(path)
    key = str(p)
    with _HELPER_LOCK:
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        mod_name = f"_hermes_inbox_helper_{p.stem}_{st.st_mtime_ns}"
        spec = importlib.util.spec_from_file_location(mod_name, p)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load helper {p}")
        mod = importlib.util.module_from_spec(spec)
        prev = sys.modules.get(mod_name)
        sys.modules[mod_name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            if prev is None:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = prev
            raise
        _HELPER_CACHE[key] = (stamp, mod)
        return mod


def _aurora_asks():
    return _load_helper(_AURORA_ASKS)


def _store():
    key = f"_hermes_inbox_store_{int(_STORE.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, _STORE)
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


def _profile() -> str:
    try:
        from hermes_cli.profiles import current_profile_name
        return current_profile_name("default") or "default"
    except Exception:
        return "default"


_KEEP = ("session_id", "key", "title", "body", "poster", "accept_prompt", "created_at", "updated_at", "state", "unread",
         "type", "type_label", "fields", "field_specs", "actions", "outcome", "outcome_value", "resolved_at",
         "prompt", "action", "kind", "outcome_task", "keep_in_inbox",
         "riff_count", "last_riff_prompt", "last_riff_at",
         "drafting", "peek_messages", "latest_assistant_text", "recommended")


def _public(item: Dict[str, Any]) -> Dict[str, Any]:
    full = _store().public_item(item)
    return {k: full.get(k) for k in _KEEP if k in full}


def _inbox(profile: Optional[str] = None):
    st = _store()
    if not profile:
        return st.Inbox()
    home = st._home()
    # A request may already be scoped to <root>/profiles/<name>. Explicit
    # identities are relative to the root, never to that request's named home.
    root = home.parent.parent if home.parent.name == "profiles" else home
    try:
        return st.Inbox.for_home(st.profile_home(root, profile))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _aurora_allowed_in_items() -> bool:
    if os.environ.get("HERMES_INBOX_ENABLE_AURORA_IN_TESTS") == "1":
        return True
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("HERMES_INBOX_TEST"):
        return False
    return True


def _all_items() -> list:
    st = _store()
    own = _profile()
    out = [dict(_public(r), profile=own) for r in st.Inbox().list()]
    if own == "default":  # the root dashboard also lists what its named profiles posted
        for name, home in st.profile_homes(st._home())[1:]:
            try:
                out += [dict(_public(r), profile=name) for r in st.Inbox.for_home(home).list()]
            except Exception:
                continue
    return out


_WORKING_SESSION_FOOTER_RE = re.compile(r"\n{1,3}\*\*Working session\*\*\s*\n\s*`?[a-zA-Z0-9_:-]+`?\s*$", re.I)
_BOILERPLATE_ASK_RE = re.compile(
    r"^(?:hold \([^)]+\) requires human action|required human step to unblock waiting work|"
    r"recommended (?:default )?(?:option|action) to unblock waiting work|"
    r"recommended action proposed by hermes|worker validated preconditions before escalating to you|"
    r"circuit\s+breaker\s+tripped\b[\s\S]*?(?:only\s+you\s+can|review\s+(?:prior\s+runs|thread|card\s+state)|approve\s+a\s+(?:budget|token))\b[\s\S]*|"
    r"only\s+(?:you|a\s+human(?:\s+actor)?|david|the\s+owner)\s+can\s+(?:(?:extend|raise|bump)\s+(?:caps|max_runs|max_comments|budget|tokens)|clear\s+(?:a\s+)?[^\n]*?(?:circuit[- ]breaker|hold)|override\s+caps)[^\n]*|"
    r"card\s+(?:exhausted\s+automatic\s+retries|reached\s+max\s+(?:runs|comments|budget|tokens))[^\n]*|"
    r"deadline\s+elapsed\s+\d+/\d+\s+consecutive\s+times[^\n]*)\.?$",
    re.I,
)
_STANDALONE_MIXED_SHA_RE = re.compile(
    r"(?<![0-9A-Za-z_-])(?=[0-9a-fA-F]{16,40}(?![0-9A-Za-z_-]))(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])([0-9a-fA-F]{16,40})(?![0-9A-Za-z_-])"
)
_NOISY_RUN_PREFIX_RE = re.compile(r"(?:^|(?<=:\s))NOT\s+COMPLETE;\s*NO\s+HOST\s+RECOVERY\s+EXECUTED\.?\s*", re.I)
_GENERIC_CB_PROMPT_RE = re.compile(r"^circuit\s+breaker\s+tripped:\s*card\s+reached\s+max\b[^\n]*\boverride\b[^\n]*$", re.I)
_RUNS_LINE_RE = re.compile(r"^(?:[-*•]\s*)?Runs\s+\d+/\d+\b", re.I)
_EXTEND_LABEL_RE = re.compile(r"\b(?:extend\s+caps|raise\s+(?:caps|max_runs|max_comments|budget))\b", re.I)
_TRIED_PREFIX_RE = re.compile(r"^(?:What\s+Hermes\s+(?:already\s+)?tried|Tried):\s*([^\n]+)(?:\n+([\s\S]*))?$", re.I)
_STEP_BULLET_RE = re.compile(r"^\s*(?:\d+[.)]\s+|[-*•]\s+)")
_HANDSON_ASK_KINDS = frozenset({"physical_step", "user_terminal"})
_HANDSON_HOLD_KINDS = frozenset({"human_physical_step", "capability_tcc", "auth_revoked"})


def _str(val: Any) -> str:
    return val if isinstance(val, str) else ("" if val is None else str(val))


def _first_line(val: Any) -> str:
    for line in _str(val).splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def _shorten_mixed_hex_shas(val: Any) -> str:
    s = _str(val)
    if not s:
        return ""
    parts = re.split(r"(https?://\S+)", s, flags=re.I)
    return "".join(
        p if idx % 2 == 1 else _STANDALONE_MIXED_SHA_RE.sub(lambda m: m.group(1)[:8], p)
        for idx, p in enumerate(parts)
    )


def _clean_ask_text(val: Any) -> str:
    s = _str(val).replace("\r\n", "\n")
    s = _WORKING_SESSION_FOOTER_RE.sub("", s)
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", s)
    s = re.sub(r"^\s*Situation:\s*", "", s, flags=re.I)
    s = _NOISY_RUN_PREFIX_RE.sub("", s)
    return _shorten_mixed_hex_shas(s).strip()


def _is_extension_choice_item(c: Any) -> bool:
    if not isinstance(c, dict):
        return False
    act = _str(c.get("action") or c.get("choice_action")).strip().lower()
    if act in ("retry", "raise_caps"):
        return True
    cid = _str(c.get("id") or c.get("choice_id")).strip().lower()
    if cid in ("retry", "extend", "extend_caps", "raise_caps", "bump_caps"):
        return True
    return bool(_EXTEND_LABEL_RE.search(_str(c.get("label"))))


def _default_choice_consequence(cid: str, label: str, action: str) -> str:
    act = action.strip().lower()
    cid_l = cid.strip().lower()
    lbl_l = label.strip().lower()
    if act == "raise_caps" or (act == "retry" and "extend caps" in lbl_l) or cid_l in ("extend", "extend_caps"):
        return "Raises card caps and immediately queues a new worker run."
    if act == "retry" or cid_l == "retry":
        return (
            "Raises card caps and immediately queues a new worker run."
            if "extend caps" in lbl_l
            else "Clears the hold and immediately queues a fresh retry run."
        )
    if act == "release" or cid_l in ("release", "release_guidance"):
        return "Unblocks the card so you can steer scope or add guidance first."
    if act == "archive" or cid_l == "archive":
        return "Stops work and archives this card without running again."
    return ""


def _normalize_compare_line(line: Any) -> str:
    s = _clean_ask_text(line)
    s = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _is_boilerplate_ask_text(val: Any, title: str = "") -> bool:
    s = _clean_ask_text(val)
    if not s or _BOILERPLATE_ASK_RE.match(s):
        return True
    t = _clean_ask_text(title)
    return bool(t and s.lower() == t.lower())


def _split_tried(text: Any) -> tuple[str, str]:
    raw = _clean_ask_text(text)
    if not raw:
        return "", ""
    m = _TRIED_PREFIX_RE.match(raw)
    if not m:
        return "", raw
    return _str(m.group(1)).strip(), _str(m.group(2) or "").strip()


def _summarize_peek_assistant(peek_messages: Any) -> str:
    if not isinstance(peek_messages, list):
        return ""
    for m in reversed(peek_messages):
        if not isinstance(m, dict) or _str(m.get("role")).lower() != "assistant":
            continue
        content = _clean_ask_text(m.get("content") if m.get("content") is not None else m.get("text"))
        if not content or content.startswith("[tool_calls]"):
            continue
        paras = [p.strip() for p in re.split(r"\n{2,}", content) if p.strip()]
        first_para = paras[0] if paras else content
        return f"{first_para[:257].rstrip()}…" if len(first_para) > 260 else first_para
    return ""


def normalize_attention_ask(ask: Dict[str, Any]) -> Dict[str, Any]:
    """Canonicalize an Aurora human ask / card hold for the Unified Attention Inbox."""
    raw_ask_id = _str(ask.get("ask_id")).strip()
    card_id = _str(ask.get("card_id") or (raw_ask_id[5:] if raw_ask_id.startswith("card:") else "")).strip() or None
    ask_id = raw_ask_id if raw_ask_id and not raw_ask_id.startswith("card:") else None
    owner = ask.get("owner") if isinstance(ask.get("owner"), dict) else {}
    session_id = _str(ask.get("session_id") or owner.get("storedSessionId") or "").strip()

    hold_obj = ask.get("hold") if isinstance(ask.get("hold"), dict) else {}
    ctx_obj = ask.get("context") if isinstance(ask.get("context"), dict) else {}
    ask_kind = _str(ask.get("ask_kind") or ask.get("kind") or "").strip().lower()
    hold_kind = _str(ask.get("hold_kind") or hold_obj.get("kind") or ask.get("reason_kind") or "").strip().lower()
    interaction = _str(ask.get("interaction") or "").strip().lower()
    is_handson = (
        ask_kind in _HANDSON_ASK_KINDS
        or hold_kind in _HANDSON_HOLD_KINDS
        or ask_kind in _HANDSON_HOLD_KINDS
        or interaction in ("physical", "credential")
    )
    category = "handson" if is_handson else "decisions"

    if is_handson:
        if "auth_revoked" in (hold_kind, ask_kind):
            archetype_label = "Auth / Credential"
        elif "capability_tcc" in (hold_kind, ask_kind):
            archetype_label = "System Permission"
        else:
            archetype_label = "Hands-On Step"
    elif ask_kind == "pr_approval":
        archetype_label = "PR Approval"
    elif card_id and not ask_id:
        archetype_label = "Card Hold"
    else:
        archetype_label = _str(ask.get("type_label")).strip() or "Decision"

    aliases = ask.get("aliases") if isinstance(ask.get("aliases"), list) else []
    alias_board = aliases[0].get("board") if aliases and isinstance(aliases[0], dict) else ""
    lane = _str(ask.get("lane") or ask.get("repo") or ask.get("board") or alias_board or "default").strip() or "default"
    origin = f"{lane} · {card_id}" if card_id else (_str(ask.get("session_title")).strip() or session_id or lane)

    try:
        unblocks_count = int(ask.get("unblocks_count") if ask.get("unblocks_count") is not None else (ask.get("unblocksCount") or 0))
    except (TypeError, ValueError):
        unblocks_count = 0
    if unblocks_count > 0:
        impact = f"Unblocks {unblocks_count} card{'' if unblocks_count == 1 else 's'}"
    elif ask_kind == "pr_approval":
        impact = "Ready to merge"
    else:
        impact = "Waiting on you"

    title = _clean_ask_text(
        ask.get("title") or _first_line(ask.get("question")) or (f"Card {card_id}" if card_id else "Needs your decision")
    )
    question = _clean_ask_text(ask.get("question") or "")
    up_rec = ask.get("recommendation") if isinstance(ask.get("recommendation"), dict) else {}
    raw_choices = ask.get("choices") if isinstance(ask.get("choices"), list) else []
    explicit_rec_cid = _str(ask.get("recommended_choice_id") or "").strip()
    up_rec_cid = _str(up_rec.get("choice_id") or up_rec.get("id") or "").strip()
    has_explicit_choice_flag = any(isinstance(c, dict) and c.get("recommended") is True for c in raw_choices)

    raw_what_changes = _clean_ask_text(ask.get("what_changes") or ctx_obj.get("what_changes") or up_rec.get("what_changes") or "")
    what_changes = raw_what_changes if not _is_boilerplate_ask_text(raw_what_changes, title) else ""
    raw_why_extend = _clean_ask_text(
        ask.get("why_extend_over_alternatives")
        or ctx_obj.get("why_extend_over_alternatives")
        or up_rec.get("why_extend_over_alternatives")
        or ""
    )
    why_extend = raw_why_extend if not _is_boilerplate_ask_text(raw_why_extend, title) else ""

    why_tried, why_rest = _split_tried(ask.get("why_human") or "")
    rec_tried, rec_rest = _split_tried(
        ask.get("recommendation_why") or ask.get("recommendation_reason") or up_rec.get("why") or up_rec.get("reason") or ""
    )
    rec_only_reason = rec_rest if not _is_boilerplate_ask_text(rec_rest, title) else ""
    has_justification_for_extend = bool(
        what_changes or why_extend or rec_only_reason or explicit_rec_cid or has_explicit_choice_flag
    )

    if explicit_rec_cid:
        effective_rec_cid = explicit_rec_cid
    elif has_explicit_choice_flag or not up_rec_cid:
        effective_rec_cid = ""
    else:
        up_match = next(
            (c for c in raw_choices if isinstance(c, dict) and _str(c.get("id") or c.get("choice_id")).strip() == up_rec_cid),
            None,
        )
        if up_match and _is_extension_choice_item(up_match) and not has_justification_for_extend:
            rel = next(
                (
                    c
                    for c in raw_choices
                    if isinstance(c, dict)
                    and (
                        _str(c.get("id") or c.get("choice_id")).strip().lower() in ("release", "release_guidance")
                        or _str(c.get("action") or c.get("choice_action")).strip().lower() == "release"
                    )
                ),
                None,
            )
            effective_rec_cid = _str(rel.get("id") or rel.get("choice_id")).strip() if rel else up_rec_cid
        else:
            effective_rec_cid = up_rec_cid

    choices = []
    for c in raw_choices:
        if not isinstance(c, dict):
            continue
        cid = _str(c.get("id") or c.get("choice_id")).strip()
        if not cid:
            continue
        label = _str(c.get("label") or c.get("name") or c.get("title") or cid).strip() or cid
        action = _str(c.get("action") or c.get("choice_action") or "").strip()
        exp_cons = _clean_ask_text(c.get("consequence") or c.get("description") or c.get("explain") or c.get("detail") or "")
        consequence = exp_cons or _default_choice_consequence(cid, label, action)
        raw_reason = _clean_ask_text(c.get("reason") or "")
        choices.append({
            "id": cid,
            "choice_id": cid,
            "label": label,
            "consequence": consequence,
            "hasExplicitConsequence": bool(exp_cons),
            "cost_estimate": _str(c.get("cost_estimate") or "").strip(),
            "reason": raw_reason if raw_reason and raw_reason.lower() != consequence.lower() else "",
            "action": action,
            "effect": _str(c.get("effect") or "").strip(),
            "recommended": bool(c.get("recommended") or (effective_rec_cid and cid == effective_rec_cid)),
        })

    scope = ask.get("scope") if isinstance(ask.get("scope"), dict) else {}
    sit_raw = _clean_ask_text(
        ask.get("situation") or scope.get("markdown") or question or title or "Worker needs your input to continue."
    )
    sit_tried, sit_rest = _split_tried(sit_raw)
    situation = sit_rest or sit_raw
    extracted_runs_tried = ""
    exp_tried = _clean_ask_text(ask.get("tried") or "")
    if not exp_tried and "\n" in situation:
        sit_lines = [ln.strip() for ln in situation.splitlines() if ln.strip()]
        run_lines = [ln for ln in sit_lines if _RUNS_LINE_RE.match(ln)]
        other_lines = [ln for ln in sit_lines if not _RUNS_LINE_RE.match(ln)]
        if run_lines and other_lines:
            extracted_runs_tried = "\n".join(re.sub(r"^(?:[-*•]\s*)", "", ln) for ln in run_lines)
            situation = "\n".join(re.sub(r"^(?:[-*•]\s*)", "", ln) for ln in other_lines)

    tried_cand = (
        (exp_tried if not _is_boilerplate_ask_text(exp_tried, title) else "")
        or extracted_runs_tried
        or rec_tried
        or why_tried
        or sit_tried
        or _summarize_peek_assistant(ask.get("peek_messages"))
    )
    tried = tried_cand if not _is_boilerplate_ask_text(tried_cand, title) else ""

    known_brief_lines = {
        norm
        for ln in (*situation.splitlines(), *tried.splitlines())
        for norm in [_normalize_compare_line(ln)]
        if norm
    }
    deduped_q_lines = []
    for ln in question.splitlines():
        s = ln.strip()
        if not s:
            continue
        norm = _normalize_compare_line(s)
        if not norm or norm in known_brief_lines:
            continue
        if any(len(k) >= 24 and (k in norm or norm in k) for k in known_brief_lines):
            continue
        deduped_q_lines.append(s)
    deduped_question = "\n".join(deduped_q_lines).strip()

    unblock_eff = _clean_ask_text(ask.get("unblock_effect") or "")
    why_cand = (
        why_extend
        or rec_only_reason
        or (unblock_eff if not _is_boilerplate_ask_text(unblock_eff, title) else "")
        or (why_rest if not _is_boilerplate_ask_text(why_rest, title) else "")
        or (
            _first_line(deduped_question)
            if not _is_boilerplate_ask_text(deduped_question, title) and not _GENERIC_CB_PROMPT_RE.match(deduped_question)
            else ""
        )
        or (_first_line(situation) if not _is_boilerplate_ask_text(situation, title) else "")
        or (_first_line(tried) if tried else "")
    )

    picked = next((c for c in choices if c["recommended"]), None)
    if picked is None and choices:
        if _is_extension_choice_item(choices[0]) and not has_justification_for_extend:
            picked = next(
                (
                    c
                    for c in choices
                    if c["id"].lower() in ("release", "release_guidance") or c["action"].lower() == "release"
                ),
                choices[0],
            )
        else:
            picked = choices[0]

    if picked is not None:
        picked_is_ext = _is_extension_choice_item(picked)
        if picked_is_ext:
            fb_why = (
                why_extend
                or rec_only_reason
                or (
                    "No explanation was provided for why extending beats releasing with guidance or archiving — check What Hermes Already Tried before restarting."
                    if not has_justification_for_extend
                    else picked["consequence"] or why_cand
                )
            )
        elif not has_justification_for_extend and any(_is_extension_choice_item(c) for c in choices) and not rec_only_reason:
            fb_why = "No change since the last run was recorded — steer with guidance rather than restarting against the same state."
        else:
            fb_why = rec_only_reason or picked["consequence"] or why_cand or "Recommended option to unblock waiting work."
        use_up = bool(
            up_rec
            and (not effective_rec_cid or _str(up_rec.get("choice_id") or up_rec.get("id") or "").strip() == picked["id"])
        )
        src_rec = up_rec if use_up else {}
        r_id = _str(src_rec.get("id") or src_rec.get("choice_id") or picked["id"]).strip() or picked["id"]
        r_cid = _str(src_rec.get("choice_id") or src_rec.get("id") or picked["id"]).strip() or r_id
        r_lbl = _str(src_rec.get("label") or picked["label"]).strip() or picked["label"]
        r_why_raw = _str(src_rec.get("why") or src_rec.get("reason") or fb_why).strip() or fb_why
        r_why = fb_why if _is_boilerplate_ask_text(r_why_raw, title) else r_why_raw
        if picked_is_ext and why_extend:
            r_why = why_extend
        r_act = _str(src_rec.get("action") or picked["action"]).strip()
        recommendation: Dict[str, Any] = {
            "id": r_id,
            "choice_id": r_cid,
            "action": r_act,
            "label": r_lbl,
            "why": r_why,
        }
    elif is_handson:
        raw_lbl = _clean_ask_text(up_rec.get("label") or ask.get("unblock_effect") or ask.get("action_label") or "")
        concise_lbl = raw_lbl if raw_lbl and raw_lbl.lower() != title.lower() and len(raw_lbl) <= 64 else "Mark step done & unblock"
        recommendation = {
            "id": _str(up_rec.get("choice_id") or up_rec.get("id") or "release").strip() or "release",
            "choice_id": _str(up_rec.get("choice_id") or "").strip() or None,
            "action": "release",
            "label": concise_lbl,
            "why": why_cand or "Complete this hands-on step so the worker can resume.",
        }
    else:
        up_cid = _str(up_rec.get("choice_id") or "").strip() or None
        up_lbl = _clean_ask_text(up_rec.get("label") or "")
        if up_cid or (up_lbl and up_lbl.lower() != title.lower() and len(up_lbl) <= 64):
            recommendation = {
                "id": _str(up_cid or up_rec.get("id") or "approve").strip() or "approve",
                "choice_id": up_cid,
                "action": _str(up_rec.get("action") or "answer").strip() or "answer",
                "label": up_lbl or "Approve & unblock",
                "why": why_cand or "Unblocks the waiting worker so execution can resume.",
            }
        else:
            recommendation = {
                "id": "open_nuance",
                "choice_id": None,
                "action": "open_nuance",
                "label": "Reply with guidance",
                "why": why_cand or "Needs your short direction or override to unblock waiting work.",
            }

    command = _str(ask.get("command") or ask.get("step_command") or ctx_obj.get("command") or "").strip()
    raw_steps_arr: list[Any] = []
    for cand in (ask.get("steps"), ctx_obj.get("steps"), ask.get("user_steps"), ctx_obj.get("user_steps")):
        if isinstance(cand, list) and cand:
            raw_steps_arr = cand
            break
    explicit_steps = [
        cleaned
        for s in raw_steps_arr
        for cleaned in [
            _STEP_BULLET_RE.sub(
                "",
                _clean_ask_text(s if isinstance(s, str) else (s.get("text") or s.get("step") or s.get("label") or "" if isinstance(s, dict) else "")),
            ).strip()
        ]
        if cleaned
    ]
    explicit_instr = _clean_ask_text(ask.get("instructions") or ctx_obj.get("instructions") or ask.get("action") or "")
    is_generic_cb_prompt = len(choices) >= 2 and bool(_GENERIC_CB_PROMPT_RE.match(deduped_question))
    q_distinct = bool(
        deduped_question
        and not is_generic_cb_prompt
        and not _is_boilerplate_ask_text(deduped_question, title)
        and deduped_question.lower() != title.lower()
        and deduped_question.lower() != situation.lower()
        and deduped_question.lower() not in situation.lower()
    )
    step_instructions = (
        explicit_instr
        or ("\n".join(f"{i + 1}. {s}" for i, s in enumerate(explicit_steps)) if explicit_steps else "")
        or (deduped_question if is_handson and deduped_question else "")
    )
    action_question = deduped_question if (not step_instructions and q_distinct) else ""
    is_extension_recommended = bool(
        picked is not None
        and _is_extension_choice_item(picked)
        and _str(recommendation.get("choice_id") or recommendation.get("id") or "").strip() == picked["id"]
    )
    numbered_src = step_instructions or action_question
    parsed_steps: list[str] = []
    if not explicit_steps and numbered_src:
        lines = [ln.strip() for ln in numbered_src.splitlines() if ln.strip()]
        if len(lines) >= 2 and all(_STEP_BULLET_RE.match(ln) for ln in lines):
            parsed_steps = [s for ln in lines for s in [_STEP_BULLET_RE.sub("", ln).strip()] if s]
    step_list = explicit_steps if explicit_steps else parsed_steps
    if_skipped = _clean_ask_text(ask.get("if_skipped") or ask.get("archive_effect") or "Card remains parked waiting on your input.")

    out = dict(ask)
    out.update({
        "attention_normalized": True,
        "category": category,
        "archetype_label": archetype_label,
        "origin": origin,
        "impact": impact,
        "unblocks_count": unblocks_count,
        "title": title,
        "question": question,
        "choices": choices,
        "recommendation": recommendation,
        "is_extension_recommended": is_extension_recommended,
        "what_changes": what_changes,
        "why_extend_over_alternatives": why_extend,
        "command": command,
        "step_instructions": step_instructions,
        "step_list": step_list,
        "action_question": action_question,
        "situation": situation,
        "tried": tried,
        "if_skipped": if_skipped,
    })
    return out


def _all_asks(prof: str) -> tuple[list, bool]:
    if not _aurora_allowed_in_items():
        return [], True
    try:
        aa = _aurora_asks()
        home = _store()._home()
        if not aa.is_configured(home=home):
            return [], True
        raw_asks = aa.list_open_asks(profile=prof, home=home)
        return [normalize_attention_ask(a) for a in raw_asks if isinstance(a, dict)], True
    except Exception:
        log.debug("inbox: list_open_asks failed", exc_info=True)
        return [], False


def _all_social_sessions(prof: str) -> list:
    st = _store()
    out = []
    try:
        out += [dict(r, profile=prof) for r in st.Inbox().social_sessions()]
    except Exception:
        log.debug("inbox: social_sessions failed", exc_info=True)
    if prof == "default":
        for name, home in st.profile_homes(st._home())[1:]:
            try:
                out += [dict(r, profile=name) for r in st.Inbox.for_home(home).social_sessions()]
            except Exception:
                continue
    return out


def _all_discussions(prof: str) -> dict[str, str]:
    st = _store()
    out: dict[str, str] = {}
    if prof == "default":
        for _, home in st.profile_homes(st._home())[1:]:
            try:
                out.update(st.Inbox.for_home(home).list_discussions())
            except Exception:
                continue
    try:
        out.update(st.Inbox().list_discussions())
    except Exception:
        log.debug("inbox: list_discussions failed", exc_info=True)
    return out


# ── change push ──────────────────────────────────────────────────────────────

def _sidecar_paths() -> list:
    """The sidecars GET /items reads: this profile's, plus every named profile's on the root dashboard."""
    st = _store()
    paths = [st.Inbox().path]
    if _profile() == "default":
        paths += [home / "inbox" / "inbox.db" for _, home in st.profile_homes(st._home())[1:]]
    return paths


def _signature(paths) -> tuple:
    """(path, mtime_ns, size) of each sidecar and its -wal / -journal; None for a missing file."""
    out = []
    for path in paths:
        for f in (Path(path), Path(f"{path}-wal"), Path(f"{path}-journal")):
            try:
                st = f.stat()
                out.append((str(f), st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((str(f), None))
    return tuple(out)


def _emit(payload: Dict[str, Any]) -> None:
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, "changed", payload)


class _Watch:
    """Push `plugin.inbox.changed` when the sidecar signature moves. `check()` is also called right after a
    write through this API, so the Desktop does not wait for the next tick.

    The sidecar paths depend on the active profile (HERMES_HOME), a context variable of the request. `start()`
    captures the first /items request's context and every check (the thread's ticks and later requests, whatever
    profile they are scoped to) resolves the paths in a copy of it, so they always watch the same files: a tick
    never sees "different files" as a change."""

    def __init__(self, paths=_sidecar_paths, emit=None):
        self._paths, self._emit = paths, emit
        self.seq = 0
        self.sig = None
        self.lock = threading.Lock()
        self.thread = None
        self.ctx = None
        self.settling = None  # a tick's new signature, pushed on the next tick (sooner if that tick agrees)
        self.stop = threading.Event()

    def _resolve(self):
        # A copy each time: one Context object cannot be entered by two threads at once.
        return self.ctx.copy().run(self._paths) if self.ctx is not None else self._paths()

    def check(self, settle: bool = False) -> bool:
        """Push if the sidecars changed. ``settle`` (the thread's ticks): a write seen from outside may be half
        done (one post commits the sidecar more than once), so the first tick that sees a change holds it and the
        next tick pushes, whether or not the files moved again in between: a sidecar written more often than
        every tick still pushes every two ticks (the Desktop coalesces bursts). A write through this API has
        finished when it calls check(), so it pushes at once."""
        try:
            sig = _signature(self._resolve())
        except Exception:
            log.debug("inbox watch: signature failed", exc_info=True)
            return False
        with self.lock:
            if self.sig is None or sig == self.sig:
                self.sig = sig  # the first read is the baseline: nothing changed yet
                self.settling = None
                return False
            if settle and self.settling is None:
                self.settling = sig  # held for one tick
                return False
            self.settling = None
            self.sig = sig
            self.seq += 1
            payload = {"feed": FEED_ID, "seq": self.seq}
        try:
            (self._emit or _emit)(payload)
        except Exception:
            log.debug("inbox watch: push failed", exc_info=True)
        return True

    def start(self) -> None:
        """Start watching from the caller's context (call it from the request, or a to_thread of it)."""
        with self.lock:
            if self.thread is not None:
                return
            self.ctx = contextvars.copy_context()
            self.thread = threading.Thread(target=self._run, name="inbox-watch", daemon=True)
        self.check()  # baseline before the first tick
        self.thread.start()

    def _run(self) -> None:
        while not self.stop.wait(WATCH_TICK_S):
            self.check(settle=True)


WATCH = _Watch()  # first feed; retained for embedders that inspect the default watcher
WATCHES: dict[Path, _Watch] = {}
_WATCHES_LOCK = threading.Lock()


def _watch() -> _Watch:
    """One captured request context per resolved profile home, not per module."""
    home = _store()._home().resolve()
    with _WATCHES_LOCK:
        if home not in WATCHES:
            WATCHES[home] = WATCH if not WATCHES else _Watch()
        return WATCHES[home]


async def _changed() -> None:
    """A write may target an explicit profile, also present in the root aggregate.
    Check all started feeds, each in its own captured context, off the event loop."""
    with _WATCHES_LOCK:
        watchers = tuple(WATCHES.values())
    for watcher in watchers:
        if watcher.thread is not None:
            await asyncio.to_thread(watcher.check)


async def _run(fn):
    try:
        return await asyncio.to_thread(fn)
    except ValueError as exc:  # bad type / field / input
        detail = ({"reason": exc.reason, "task": exc.task, "error": str(exc)}
                  if hasattr(exc, "reason") else str(exc))
        raise HTTPException(status_code=400, detail=detail)
    except Exception as exc:
        # A task action could not queue its Kanban card (the card stays open). Matched by name: a
        # store.py reload (mtime change) between building the Inbox and here changes the class.
        if type(exc).__name__ == "TaskError":
            raise HTTPException(status_code=500, detail=str(exc))
        raise


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 4}


@router.get("/items")
async def items() -> Dict[str, Any]:
    def _gather():
        prof = _profile()
        rows = _all_items()
        asks_rows, asks_ok = _all_asks(prof)
        social_rows = _all_social_sessions(prof)
        discussions = _all_discussions(prof)
        return rows, asks_rows, asks_ok, social_rows, discussions, prof

    rows, asks_rows, asks_ok, social_rows, discussions, prof = await asyncio.to_thread(_gather)
    watcher = _watch()
    if watcher.thread is None:
        await asyncio.to_thread(watcher.start)
    return {
        "items": rows,
        "asks": asks_rows,
        "asks_ok": asks_ok,
        "social_sessions": social_rows,
        "discussions": discussions,
        "profile": prof,
        "feed": FEED_ID,
    }


@router.post("/items")
async def post(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await _run(lambda: _store().Inbox().post(
            payload.get("title", ""), payload.get("body", ""), payload.get("accept_prompt", ""),
            key=payload.get("key"), poster=payload.get("poster"), cwd=payload.get("cwd"),
            prompt_label=payload.get("prompt_label"), type=payload.get("type"), fields=payload.get("fields"), ask=payload.get("ask")))
    finally:
        await _changed()


@router.get("/items/{session_id}")
async def get(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    item: Optional[Dict[str, Any]] = await asyncio.to_thread(lambda: inbox.get(session_id))
    if not item:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return _public(item)


@router.post("/items/{session_id}/act")
async def act(session_id: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    action = payload.get("action")
    if not isinstance(action, str) or not action:
        raise HTTPException(status_code=400, detail="action is required")
    value = payload.get("input")
    if value is not None and not isinstance(value, str):
        raise HTTPException(status_code=400, detail="input must be a string")
    try:
        item = await _run(lambda: inbox.act(session_id, action, value))
    finally:
        await _changed()
    if not item:
        _not_open(inbox, session_id)
    return _public(item)


def _not_open(inbox, session_id: str):
    """404 for an unknown id, 409 for a card that is no longer open (acted on / archived)."""
    if inbox.get(session_id):
        raise HTTPException(status_code=409, detail="inbox message is no longer open")
    raise HTTPException(status_code=404, detail="not an open inbox message")


@router.post("/items/{session_id}/accept")
async def accept(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    st = _store()

    def run():
        cur = inbox.get(session_id)
        # An older Desktop shows Do it on every card: never let it run a decision card's prompt action.
        if cur and any(a["kind"] in ("resolve", "task") for a in st.item_type(cur)["actions"]):
            raise _Conflict("this card has its own actions; update Hermes Desktop to use them")
        return inbox.act(session_id, None)
    try:
        item = await _run(run)
    except _Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    finally:
        await _changed()
    if not item:
        _not_open(inbox, session_id)
    return _public(item)


class _Conflict(Exception):
    pass


@router.post("/items/{session_id}/archive")
async def archive(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    ok = await asyncio.to_thread(lambda: inbox.archive(session_id))
    await _changed()
    if not ok:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return {"ok": True}


@router.post("/items/{session_id}/junk")
async def junk(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    """Owner marks a card as junk: archive, mute the poster family, file a five-whys Kanban card."""
    inbox = _inbox(profile)
    result = await asyncio.to_thread(lambda: inbox.junk(session_id))
    await _changed()
    if not result:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return result


@router.post("/items/{session_id}/riff")
async def riff(session_id: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Revise an open Inbox card or active social session in-place without closing or un-hiding it."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    raw_input = payload.get("input")
    if not isinstance(raw_input, str) or not raw_input.strip():
        raise HTTPException(status_code=400, detail="input must be a non-empty string")
    clean = raw_input.strip()
    st = _store()
    if len(clean) > st.MAX_PROMPT:
        raise HTTPException(status_code=400, detail=f"input is {len(clean)} chars, over the max of {st.MAX_PROMPT}")
    inbox = _inbox(profile)

    def _do_riff():
        cur = inbox.get(session_id)
        if cur is not None:
            if cur.get("state") != "open":
                raise _Conflict("inbox message is no longer open")
            res = inbox.riff(session_id, clean)
            if res is None:
                raise _Conflict("inbox message is no longer open")
            return res, True
        can_open_local = (
            inbox._read_factory is not None
            or inbox._db_factory is not None
            or os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")
            or (inbox.home / "state.db").is_file()
        )
        if not can_open_local:
            return None, False
        db = inbox._reader()
        try:
            sess = db.get_session(session_id)
        finally:
            inbox._close(db)
        if not sess or sess.get("archived"):
            return None, False
        return {
            "session_id": session_id,
            "state": "open",
            "kind": "riff",
            "keep_in_inbox": True,
            "prompt": clean,
        }, False

    try:
        res, wrote_sidecar = await _run(_do_riff)
    except _Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if wrote_sidecar:
        await _changed()
    if res is None:
        raise HTTPException(status_code=404, detail="not an open inbox message or active session")
    return res


@router.post("/decide")
async def decide(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy a human ask decision directly to Aurora Control Plane."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    aa = _aurora_asks()
    inbox = _inbox(profile)
    session = str(payload.get("session") or payload.get("session_id") or "").strip()
    ask_id = payload.get("askId") or payload.get("ask_id")
    card_id = payload.get("cardId") or payload.get("card_id")
    choice_id = payload.get("choiceId") or payload.get("choice_id")
    choice_action = payload.get("choiceAction") or payload.get("choice_action")
    answer_text = (
        payload.get("answerText")
        if payload.get("answerText") is not None
        else payload.get("answer_text")
    )
    idempotency_key = payload.get("idempotencyKey") or payload.get("idempotency_key")
    if not ask_id and not card_id:
        raise HTTPException(status_code=400, detail="decide requires askId or cardId")

    def _submit():
        home = inbox.home
        try:
            res = aa.decide(
                session_id=session,
                ask_id=ask_id,
                card_id=card_id,
                choice_id=choice_id,
                choice_action=choice_action,
                answer_text=answer_text,
                idempotency_key=idempotency_key,
                actor="human:desktop",
                home=home,
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        norm_ask_id, norm_card_id = aa.normalize_decide_ids(ask_id, card_id)
        return {
            "ok": True,
            "state": "delivered",
            "ask_id": norm_ask_id,
            "card_id": norm_card_id,
            "session": session,
            "idempotency_key": idempotency_key,
            "result": res,
        }

    try:
        return await asyncio.to_thread(_submit)
    finally:
        await _changed()


@router.post("/card-action")
async def card_action(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy a direct human card action (release/retry/archive/undefer) to Aurora Control Plane."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    aa = _aurora_asks()
    inbox = _inbox(profile)
    card_id = str(payload.get("cardId") or payload.get("card_id") or "").strip()
    act = str(payload.get("action") or "").strip().lower()
    session = str(payload.get("session") or payload.get("session_id") or "").strip() or None
    note = payload.get("note")
    if not card_id:
        raise HTTPException(status_code=400, detail="card-action requires cardId")
    if act not in ("release", "retry", "archive", "undefer"):
        raise HTTPException(status_code=400, detail=f"Unsupported card action: {payload.get('action')}")

    def _submit():
        home = inbox.home
        try:
            res = aa.card_action(
                card_id=card_id,
                action=act,
                session_id=session,
                note=note,
                actor="human:desktop",
                home=home,
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        return {
            "ok": True,
            "action": act,
            "card_id": card_id,
            "session": session,
            "result": res,
        }

    try:
        return await asyncio.to_thread(_submit)
    finally:
        await _changed()


def _aurora_vetting_client(home: Path):
    aa = _aurora_asks()
    if not aa.is_configured(home=home):
        raise HTTPException(status_code=503, detail="Aurora Control Plane is not configured")
    return aa, aa.default_client(home=home)


@router.get("/vetting/summary")
async def vetting_summary(range: str = "6h", profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy GET /v1/vetting/summary to Aurora Control Plane."""
    inbox = _inbox(profile)
    rng = str(range or "6h").strip() or "6h"

    def _fetch():
        aa, client = _aurora_vetting_client(inbox.home)
        try:
            res = client._request("GET", "/v1/vetting/summary", query={"range": rng})
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        if not isinstance(res, dict):
            raise HTTPException(status_code=502, detail="Unexpected vetting summary response from Aurora CP")
        return res

    return await asyncio.to_thread(_fetch)


@router.get("/vetting/history")
async def vetting_history(
    filter: Optional[str] = None,
    card_id: Optional[str] = None,
    range: Optional[str] = None,
    limit: int = 50,
    offset: Optional[int] = None,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Proxy GET /v1/vetting/history to Aurora Control Plane."""
    inbox = _inbox(profile)
    query: Dict[str, Any] = {"limit": max(1, min(int(limit or 50), 200))}
    if filter and str(filter).strip() and str(filter).strip().lower() != "all":
        query["filter"] = str(filter).strip()
    if card_id and str(card_id).strip():
        query["card_id"] = str(card_id).strip()
    if range and str(range).strip():
        query["range"] = str(range).strip()
    if offset is not None and int(offset) >= 0:
        query["offset"] = int(offset)

    def _fetch():
        aa, client = _aurora_vetting_client(inbox.home)
        try:
            res = client._request("GET", "/v1/vetting/history", query=query)
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        if isinstance(res, list):
            return {"runs": res, "items": res}
        if not isinstance(res, dict):
            raise HTTPException(status_code=502, detail="Unexpected vetting history response from Aurora CP")
        return res

    return await asyncio.to_thread(_fetch)


@router.post("/vetting/{run_id}/feedback")
async def vetting_feedback(
    run_id: str,
    payload: Dict[str, Any] = Body(...),
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Proxy POST /v1/vetting/{run_id}/feedback to Aurora Control Plane."""
    rid = str(run_id or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="run_id is required")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict not in ("agree", "disagree"):
        raise HTTPException(status_code=400, detail=f"Unsupported feedback verdict: {payload.get('verdict')}")
    body: Dict[str, Any] = {"verdict": verdict, "actor": "human:desktop"}
    if payload.get("note") is not None:
        note = str(payload.get("note")).strip()
        if note:
            body["note"] = note
    recall = bool(payload.get("recall_to_inbox"))
    if recall or "recall_to_inbox" in payload:
        body["recall_to_inbox"] = recall
    inbox = _inbox(profile)

    def _submit():
        aa, client = _aurora_vetting_client(inbox.home)
        path = f"/v1/vetting/{urllib.parse.quote(rid, safe='')}/feedback"
        try:
            res = client._request("POST", path, body=body)
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        if not isinstance(res, dict):
            raise HTTPException(status_code=502, detail="Unexpected Aurora CP vetting feedback payload")
        return res

    try:
        return await asyncio.to_thread(_submit)
    finally:
        if recall:
            await _changed()


@router.get("/peek")
async def peek(session: str, profile: Optional[str] = None) -> Dict[str, Any]:
    """Return the last 8 active user/assistant messages for a session (local SessionDB or Aurora CP)."""
    sid = str(session or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session is required")
    inbox = _inbox(profile)
    st = _store()

    def _read_peek():
        found_local = False
        messages: list[Dict[str, Any]] = []
        can_open_local = (
            inbox._read_factory is not None
            or inbox._db_factory is not None
            or os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")
            or (inbox.home / "state.db").is_file()
        )
        if can_open_local:
            try:
                db = inbox._reader()
                try:
                    sess = db.get_session(sid)
                    if sess is not None:
                        found_local = True
                        raw_msgs = db.get_messages(sid) or []
                        active = [
                            m for m in raw_msgs
                            if isinstance(m, dict)
                            and m.get("active", 1) not in (0, False)
                            and m.get("role") in ("user", "assistant")
                        ]
                        messages = [
                            {
                                "role": str(m["role"]),
                                "content": st.plain_message_text(m.get("content") or "")[:8000],
                                "created_at": (
                                    m.get("created_at")
                                    if m.get("created_at") is not None
                                    else m.get("timestamp")
                                ),
                            }
                            for m in active[-8:]
                        ]
                finally:
                    inbox._close(db)
            except Exception:
                log.debug("inbox: local peek failed for %s", sid, exc_info=True)

        if not found_local and _aurora_allowed_in_items():
            try:
                aa = _aurora_asks()
                if aa.is_configured(home=inbox.home):
                    client = aa.default_client(home=inbox.home)
                    state = client.get_session_state(sid, include_lineage=False)
                    raw_remote = None
                    if isinstance(state, dict):
                        for k in ("messages", "recent_messages", "peek_messages"):
                            if isinstance(state.get(k), list):
                                raw_remote = state[k]
                                break
                    if raw_remote is None:
                        import urllib.parse
                        try:
                            mresp = client._request(
                                "GET",
                                f"/v1/sessions/{urllib.parse.quote(sid, safe='')}/messages",
                                query={"limit": 16},
                            )
                            if isinstance(mresp, dict) and isinstance(mresp.get("messages"), list):
                                raw_remote = mresp["messages"]
                            elif isinstance(mresp, list):
                                raw_remote = mresp
                        except Exception:
                            raw_remote = []
                    if isinstance(raw_remote, list):
                        ua = [
                            m for m in raw_remote
                            if isinstance(m, dict)
                            and m.get("active", 1) not in (0, False)
                            and m.get("role") in ("user", "assistant")
                        ]
                        messages = [
                            {
                                "role": str(m["role"]),
                                "content": st.plain_message_text(m.get("content") or "")[:8000],
                                "created_at": (
                                    m.get("created_at")
                                    if m.get("created_at") is not None
                                    else m.get("timestamp")
                                ),
                            }
                            for m in ua[-8:]
                        ]
            except Exception:
                log.debug("inbox: aurora peek failed for %s", sid, exc_info=True)

        return {"ok": True, "session_id": sid, "messages": messages}

    return await asyncio.to_thread(_read_peek)


def _aurora_remote_session_reader(home: Path, sid: str, *, limit: int = 40) -> Optional[Dict[str, Any]]:
    """Read session metadata + recent messages from Aurora CP when not found in local state.db."""
    if not _aurora_allowed_in_items():
        return None
    aa = _aurora_asks()
    if not aa.is_configured(home=home):
        return None
    client = aa.default_client(home=home)
    state = client.get_session_state(sid, include_lineage=False)
    if state is None:
        return {"exists": False}
    raw_remote = None
    sess_meta = state.get("session") if isinstance(state, dict) and isinstance(state.get("session"), dict) else (state if isinstance(state, dict) else {})
    if isinstance(state, dict):
        for k in ("messages", "recent_messages", "peek_messages"):
            if isinstance(state.get(k), list):
                raw_remote = state[k]
                break
    if raw_remote is None:
        try:
            mresp = client._request(
                "GET",
                f"/v1/sessions/{urllib.parse.quote(sid, safe='')}/messages",
                query={"limit": max(8, min(int(limit or 40), 100))},
            )
            if isinstance(mresp, dict) and isinstance(mresp.get("messages"), list):
                raw_remote = mresp["messages"]
            elif isinstance(mresp, list):
                raw_remote = mresp
        except Exception:
            raw_remote = []
    turn_state = str(sess_meta.get("active_turn_state") or "idle").strip().lower()
    return {
        "exists": True,
        "archived": bool(sess_meta.get("archived")),
        "running": turn_state not in ("", "idle") or bool(sess_meta.get("is_active_turn")),
        "cwd": str(sess_meta.get("cwd") or "").strip(),
        "messages": raw_remote if isinstance(raw_remote, list) else [],
    }


@router.get("/discuss")
async def get_discuss(target_key: str, limit: int = 40, profile: Optional[str] = None) -> Dict[str, Any]:
    """Read-only lookup of an existing per-card inline discussion session and its non-seed messages."""
    key = str(target_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="target_key is required")
    inbox = _inbox(profile)
    lim = max(1, min(int(limit or 40), 100))

    def _read():
        res = inbox.get_discussion(
            key,
            limit=lim,
            fallback_reader=lambda sid: _aurora_remote_session_reader(inbox.home, sid, limit=lim),
        )
        if not res:
            return {"ok": True, "found": False, "target_key": key, "session_id": None, "running": False, "messages": []}
        return {"ok": True, "found": True, **res}

    return await asyncio.to_thread(_read)


@router.post("/discuss")
async def ensure_discuss(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Lazily create (or resume) a hidden per-card discussion session pre-seeded with the card's context."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    key = str(payload.get("target_key") or payload.get("targetKey") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="target_key is required")
    title = str(payload.get("title") or "").strip()
    cwd = payload.get("cwd")
    model = payload.get("model")
    context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
    inbox = _inbox(profile)
    st = _store()

    def _ensure():
        extra_peek: list[Dict[str, Any]] = []
        if not context.get("peek_messages") and _aurora_allowed_in_items():
            for ref_key in ("peek_session_id", "worker_session_id", "session_id"):
                ref_sid = str(context.get(ref_key) or "").strip()
                if not ref_sid:
                    continue
                try:
                    remote = _aurora_remote_session_reader(inbox.home, ref_sid, limit=8)
                    if remote and remote.get("messages"):
                        extra_peek = inbox._format_discussion_messages(remote["messages"], limit=6)
                        break
                except Exception:
                    continue

        def _remote_cwd(ref_sid: str) -> Optional[str]:
            remote = _aurora_remote_session_reader(inbox.home, ref_sid, limit=1)
            return str(remote.get("cwd") or "").strip() if isinstance(remote, dict) else None

        return inbox.ensure_discussion(
            key,
            title=title,
            cwd=str(cwd).strip() if isinstance(cwd, str) and cwd.strip() else None,
            model=str(model).strip() if isinstance(model, str) and model.strip() else None,
            context=context,
            extra_peek_messages=extra_peek,
            fallback_cwd_fn=_remote_cwd,
        )

    res = await _run(_ensure)
    if res.get("created"):
        await _changed()
    return res


@router.post("/discuss/ack-action")
async def ack_discuss_action(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Acknowledge and clear a Desktop-dispatched pending_action on a discussion row."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    key = str(payload.get("target_key") or payload.get("targetKey") or "").strip()
    nonce = str(payload.get("nonce") or "").strip()
    if not key or not nonce:
        raise HTTPException(status_code=400, detail="target_key and nonce are required")
    inbox = _inbox(profile)
    cleared = await asyncio.to_thread(lambda: inbox.ack_discussion_action(key, nonce))
    return {"ok": True, "cleared": cleared}


@router.get("/outcome")
async def outcome(key: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    out = await asyncio.to_thread(lambda: inbox.outcome(key))
    return dict(out, found=True) if out else {"found": False, "key": key}


@router.get("/types")
async def types(profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    return {"types": await asyncio.to_thread(lambda: inbox.types.list())}


@router.get("/types/{name}")
async def get_type(name: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    unknown = _store().types_module().UnknownType
    try:
        return await asyncio.to_thread(lambda: inbox.types.get(name))
    except unknown as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/types/{name}")
async def put_type(name: str, payload: Any = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    spec = payload.get("spec", payload) if isinstance(payload, dict) and "spec" in payload else payload
    return await _run(lambda: inbox.types.define(name, spec))
