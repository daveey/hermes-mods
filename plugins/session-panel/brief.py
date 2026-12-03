"""Shared deterministic brief parser, with no runtime or plugin-manager dependencies.

The raw sections/options helpers retain ask-gate's acceptance grammar; display
fields do not determine whether an ask passes that gate. No text is executed.
"""
from __future__ import annotations

import re

_NAMES = {"situation": r"situation", "options": r"options?", "recommend": r"recommend(?:ation|ed)?"}
_ANY_NAME = "|".join(f"(?:{v})" for v in _NAMES.values())
_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]*(?:\*\*|__)?(" + _ANY_NAME + r")(?:\*\*|__)?[ \t]*:?(?:\*\*|__)?[ \t]*$", re.I | re.M)
_WORD_LABEL = re.compile(r"(?<![\w])(?:\*\*|__)?(" + _ANY_NAME + r")(?:\*\*|__)?[ \t]*:(?:\*\*|__)?", re.I)
_CONTRACT_LINE = re.compile(r"^[ \t]*(?:DEVICE|HUMAN_STEP|OBSERVATION|EVIDENCE)[ \t]*:", re.M)
_CONTRACT_FIELD_LABEL = re.compile(r"(?:^|(?<=\s))(?:DEVICE|HUMAN_STEP|OBSERVATION|EVIDENCE)[ \t]*:")
_INLINE_TRAILING_SECTION = re.compile(
    r"(?:(?:^|\n)[ \t]*(?:#{1,6}[ \t]*)?|(?<=[.!?;])[ \t]+)(?:\*\*|__)?(?:"
    r"(?:options?|recommend(?:ation|ed)?|tried|why[ \t]+you|if[ \t]+skipped)(?:\*\*|__)?[ \t]*:"
    r"|only[ \t]+you[ \t]+can(?:\*\*|__)?(?:[ \t]*:|\b)"
    r")",
    re.I,
)
_OPTION = re.compile(
    r"(?<!\S)(?:[-*][ \t]+)?(?:\*\*)?(?:[Oo]ption[ \t]+)?\(?"
    r"(?:[A-F](?:\)|\.(?=\s)|:|[ \t]+[-—–](?=\s))|[1-9](?:\)|\.(?=\s)))(?:\*\*)?")
_RECOMMENDED = re.compile(r"\(recommended\)", re.I)
_OWN_LETTER = re.compile(r"^\s*(?:option\s+)?\(?([A-Za-z])(?:\)|:|\.(?=\s)|\s+[-–—](?=\s))\s*", re.I)
_FREE_TEXT_LABEL = re.compile(
    r"^\s*(?:answer\s+in\s+your\s+own\s+words|can'?t\s+do\s+it\s*/\s*reply\s+in\s+your\s+own\s+words|reply\s+in\s+your\s+own\s+words)\s*$",
    re.I,
)
_LIST_QUESTION = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+\?)\s*$")
_TRAILING_SECTION = re.compile(
    r"(?:^|\n)[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?(?:options?|recommend(?:ation|ed)?|tried|why[ \t]+you|only[ \t]+you[ \t]+can|if[ \t]+skipped)(?:\*\*|__)?[ \t]*:.*",
    re.I | re.S,
)


def is_free_text_choice(choice: dict) -> bool:
    """True for synthetic free-text reply choices (`answer-text` or literal own-words labels)."""
    if not isinstance(choice, dict):
        return False
    cid = str(choice.get("id") or "").strip()
    label = str(choice.get("label") or "").strip()
    return cid == "answer-text" or bool(_FREE_TEXT_LABEL.match(label))


def extract_questions(markdown: str) -> list[str]:
    """Deterministically extract numbered/bulleted `?` lines from prose scope markdown."""
    if not isinstance(markdown, str) or not markdown.strip():
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in _clean(markdown).splitlines():
        m = _LIST_QUESTION.match(raw)
        if not m:
            continue
        q = _flat(m.group(1))
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out


def _extract_contract_field(body: str, field: str) -> str:
    """Extract a single contract field (e.g. `HUMAN_STEP` or `OBSERVATION`) up to the next label or section."""
    m = re.search(rf"(?:^|(?<=\s)){field}[ \t]*:", body)
    if not m:
        return ""
    rest = body[m.end():]
    stops = [len(rest)]
    nxt_contract = _CONTRACT_FIELD_LABEL.search(rest)
    if nxt_contract:
        stops.append(nxt_contract.start())
    nxt_trailing = _INLINE_TRAILING_SECTION.search(rest)
    if nxt_trailing:
        stops.append(nxt_trailing.start())
    blank = re.search(r"\n[ \t]*\n", rest)
    if blank:
        stops.append(blank.start())
    return _flat(rest[:min(stops)]).strip()


def _synthesize_contract_situation(body: str, norm_title: str) -> str:
    """Extract readable context from a contract-prefixed scope (`DEVICE:` / `HUMAN_STEP:` / `OBSERVATION:`)."""
    candidates: list[str] = []
    human_step = _extract_contract_field(body, "HUMAN_STEP")
    if human_step and not re.match(r"^done\b", human_step, re.I):
        candidates.append(human_step)
    observation = _extract_contract_field(body, "OBSERVATION")
    if observation:
        candidates.append(observation)
    for cand in candidates:
        if norm_title:
            norm_cand = re.sub(r"[^a-z0-9]+", " ", cand.lower()).strip()
            if norm_cand == norm_title:
                continue
        return cand
    return ""


def synthesize_situation(markdown: str, title: str = "", *, strip_questions: bool = False) -> str:
    """Derive readable inline context from scope markdown when no explicit `Situation:` section exists."""
    if not isinstance(markdown, str) or not markdown.strip():
        return ""
    body = _clean(markdown)
    norm_title = re.sub(r"[^a-z0-9]+", " ", _flat(title or "").lower()).strip()
    # Stop before contract metadata or trailing Options:/Recommend: blocks.
    contract = _CONTRACT_LINE.search(body)
    if contract:
        prefix = body[:contract.start()]
        if not prefix.strip():
            return _synthesize_contract_situation(body, norm_title)
        body = prefix
    body = _TRAILING_SECTION.sub("", body)
    kept: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if strip_questions and _LIST_QUESTION.match(raw):
            continue
        # Strip leading markdown heading markers for comparison & display.
        plain = re.sub(r"^#{1,6}\s+", "", line).strip()
        plain = re.sub(r"^\s*(?:\*\*|__)?situation(?:\*\*|__)?\s*:\s*", "", plain, flags=re.I).strip()
        if not plain:
            continue
        if not kept and norm_title:
            norm_line = re.sub(r"[^a-z0-9]+", " ", _flat(plain).lower()).strip()
            if norm_line == norm_title:
                continue
        kept.append(_flat(plain))
    return " ".join(kept).strip()


_V1_ASK_KINDS = frozenset({
    "decision",
    "approval",
    "physical_step",
    "user_terminal",
    "pr_approval",
    "free_text",
})
_V1_TOP_LEVEL_KEYS = (
    "situation",
    "tried",
    "if_skipped",
    "recommended_choice_id",
    "what_changes",
    "why_extend_over_alternatives",
    "unblock_effect",
    "archive_effect",
)


def _has_v1_structural(request: dict, hr: dict, real_choices: list[dict]) -> bool:
    """Return True when request or hr carries structural-contract-v1 fields (zero regex parsing)."""
    for src in (request, hr):
        if any(isinstance(src.get(k), str) and src.get(k).strip() for k in _V1_TOP_LEVEL_KEYS):
            return True
        if str(src.get("ask_kind") or "").strip().lower() in _V1_ASK_KINDS:
            return True
        if isinstance(src.get("context"), dict) and src.get("context"):
            return True
    for ch in real_choices:
        if any(isinstance(ch.get(k), str) and ch.get(k).strip() for k in ("consequence", "cost_estimate")):
            return True
    return False


def _extract_working_session_info(request: dict, hr: dict) -> dict[str, str]:
    req_ctx = request.get("context") if isinstance(request.get("context"), dict) else {}
    hr_ctx = hr.get("context") if isinstance(hr.get("context"), dict) else {}
    out: dict[str, str] = {}
    for key in ("worker_session_id", "wip_branch", "wip_commit_sha"):
        for cand in (request.get(key), req_ctx.get(key), hr.get(key), hr_ctx.get(key)):
            if isinstance(cand, str) and cand.strip():
                out[key] = cand.strip()
                break
    return out


def render_structured_brief_markdown(
    *,
    situation: str = "",
    tried: str = "",
    why_human: str = "",
    what_changes: str = "",
    why_extend_over_alternatives: str = "",
    if_skipped: str = "",
    worker_session_id: str = "",
    wip_branch: str = "",
    wip_commit_sha: str = "",
    fallback_body: str = "",
) -> str:
    """Format structured ask fields into a scannable markdown brief for Desktop's ask drawer."""
    sections: list[str] = []
    if situation.strip():
        sections.append(f"**Situation**\n{situation.strip()}")
    elif fallback_body.strip():
        sections.append(fallback_body.strip())
    if tried.strip():
        sections.append(f"**What was tried**\n{tried.strip()}")
    if what_changes.strip():
        sections.append(f"**What changes next run**\n{what_changes.strip()}")
    if why_extend_over_alternatives.strip():
        sections.append(f"**Why extend vs alternatives**\n{why_extend_over_alternatives.strip()}")
    if why_human.strip():
        sections.append(f"**Why human decision is needed**\n{why_human.strip()}")
    if if_skipped.strip():
        sections.append(f"**If skipped**\n{if_skipped.strip()}")
    ws_parts: list[str] = []
    if worker_session_id.strip():
        ws_parts.append(f"`{worker_session_id.strip()}`")
    if wip_branch.strip():
        ws_parts.append(f"branch `{wip_branch.strip()}`")
    if wip_commit_sha.strip():
        ws_parts.append(f"commit `{wip_commit_sha.strip()[:12]}`")
    if ws_parts:
        sections.append(f"**Working session**\n{' / '.join(ws_parts)}")
    return "\n\n".join(sections)


def _project_v1_structural(
    request: dict,
    hr: dict,
    *,
    real_choices: list[dict],
    free_text_choice: dict | None,
    allow_free_text: bool,
    free_text_choice_id: str | None,
    free_text_label: str,
) -> dict:
    """Project structural-contract-v1 fields 100% structurally with ZERO regex parsing."""
    def _pick_str(key: str) -> str:
        val = request.get(key) if request.get(key) is not None else hr.get(key)
        return _flat(str(val)) if isinstance(val, str) and val.strip() else ""

    raw_kind = str(request.get("ask_kind") or hr.get("ask_kind") or "").strip().lower()
    if raw_kind == "free_text":
        allow_free_text = True
        free_text_choice_id = free_text_choice_id or "answer-text"
        free_text_label = free_text_label or "Answer in your own words"

    situation = _pick_str("situation")
    tried = _pick_str("tried")
    why_raw = _pick_str("why_human")
    if why_raw:
        if re.match(r"tried\s*:", why_raw, re.I):
            only_you, parsed_tried = _why_parts(why_raw)
            if not tried and parsed_tried:
                tried = parsed_tried
        else:
            low = why_raw.lower()
            if low.startswith(("only you can:", "why you:", "agent tried:")):
                only_you = why_raw
            else:
                only_you = f"Only you can: {why_raw}"
    else:
        only_you = ""

    if_skipped = _pick_str("if_skipped")
    unblock_effect = _pick_str("unblock_effect")
    archive_effect = _pick_str("archive_effect")
    ctx_raw = request.get("context") if isinstance(request.get("context"), dict) else hr.get("context")
    context_obj = dict(ctx_raw) if isinstance(ctx_raw, dict) else {}
    ws_info = _extract_working_session_info(request, hr)
    what_changes = _pick_str("what_changes") or _flat(str(context_obj.get("what_changes") or ""))
    why_extend = (
        _pick_str("why_extend_over_alternatives")
        or _flat(str(context_obj.get("why_extend_over_alternatives") or ""))
    )

    rec_cid = _pick_str("recommended_choice_id") or str(context_obj.get("recommended_choice_id") or "").strip()
    rec_reason = (
        _pick_str("recommendation_reason")
        or _flat(str(context_obj.get("recommendation_reason") or context_obj.get("reason") or ""))
        or why_extend
    )

    projected_options: list[dict] = []
    recommend_letter = ""
    reason = ""
    for idx, ch in enumerate(real_choices):
        cid = str(ch.get("id") or ch.get("value") or f"choice_{idx}").strip()
        letter = chr(65 + idx)
        raw_label = str(ch.get("label") or ch.get("name") or cid).strip()
        if not raw_label:
            continue
        name = raw_label[:1].upper() + raw_label[1:]
        consequence = _flat(str(ch.get("consequence") or ch.get("explain") or ch.get("detail") or ""))
        cost_estimate = _flat(str(ch.get("cost_estimate") or ""))
        if cost_estimate and consequence and cost_estimate not in consequence:
            detail = f"{consequence} ({cost_estimate})"
        else:
            detail = consequence or cost_estimate
        is_rec = bool(ch.get("recommended") is True or (rec_cid and cid == rec_cid))
        opt_reason = (_flat(str(ch.get("reason") or "")) or rec_reason) if is_rec else ""
        if is_rec and not recommend_letter:
            recommend_letter = letter
            reason = opt_reason
        choice_action = str(ch.get("choice_action") or ch.get("action") or "").strip() or None
        opt_entry: dict = {
            "letter": letter,
            "name": name,
            "detail": detail,
            "consequence": consequence or detail,
            "recommended": is_rec,
            "reason": opt_reason,
            "choice_id": cid or None,
        }
        if cost_estimate:
            opt_entry["cost_estimate"] = cost_estimate
        if choice_action:
            opt_entry["choice_action"] = choice_action
        projected_options.append(opt_entry)

    if not reason and rec_reason:
        reason = rec_reason

    legacy_free_text_option = None
    legacy_cid = str((free_text_choice or {}).get("id") or "").strip()
    if legacy_cid:
        taken = {str(o.get("letter") or "").upper() for o in projected_options}
        code = 65 + len(projected_options)
        while chr(code) in taken and code < 90:
            code += 1
        legacy_label = free_text_label or "Answer in your own words"
        legacy_explain = _flat(str((free_text_choice or {}).get("consequence") or (free_text_choice or {}).get("explain") or ""))
        legacy_free_text_option = {
            "letter": chr(code),
            "name": legacy_label[:1].upper() + legacy_label[1:],
            "detail": legacy_explain,
            "consequence": legacy_explain,
            "recommended": False,
            "reason": "",
            "choice_id": legacy_cid,
        }

    ctx_questions = context_obj.get("questions")
    questions = (
        [_flat(q) for q in ctx_questions if isinstance(q, str) and _flat(q)]
        if isinstance(ctx_questions, list)
        else []
    )

    if raw_kind in _V1_ASK_KINDS or raw_kind in ("question", "action"):
        ask_kind = raw_kind
    elif projected_options:
        ask_kind = "decision"
    elif allow_free_text or questions:
        ask_kind = "question"
    else:
        ask_kind = "action"

    return {
        "ask_kind": ask_kind,
        "situation": situation,
        "why_you": only_you,
        "only_you": only_you,
        "tried": tried,
        "what_changes": what_changes,
        "why_extend_over_alternatives": why_extend,
        "if_skipped": if_skipped,
        "unblock_effect": unblock_effect,
        "archive_effect": archive_effect,
        "recommended_choice_id": rec_cid or None,
        "context": context_obj,
        "questions": questions,
        "options": projected_options,
        "recommend_letter": recommend_letter,
        "reason": reason,
        "allow_free_text": allow_free_text,
        "free_text_choice_id": free_text_choice_id,
        "free_text_label": free_text_label,
        "legacy_free_text_option": legacy_free_text_option,
        "details": {},
        "structured": True,
        **ws_info,
    }


def project_brief(request: dict | None, hr: dict | None, title: str = "") -> dict:
    """Project a canonical request (preferring structured contract fields or `request.brief`) with legacy `parse_brief` fallback.

    Strips synthetic free-text choices (`answer-text` / "Answer in your own words") out of `options`
    into `allow_free_text` / `free_text_choice_id` / `free_text_label` so input-only asks never
    render fake `[A] Answer in your own words | Choose A` decision rows.
    """
    request = request if isinstance(request, dict) else {}
    hr = hr if isinstance(hr, dict) else {}
    raw_choices = request.get("choices") or hr.get("choices") or []
    all_choices = [c for c in raw_choices if isinstance(c, dict)] if isinstance(raw_choices, list) else []

    free_text_choice = next((c for c in all_choices if is_free_text_choice(c)), None)
    real_choices = [c for c in all_choices if not is_free_text_choice(c)]

    hr_reply_only = not real_choices and str(hr.get("interaction") or "").strip().lower() == "reply"
    allow_free_text = (
        free_text_choice is not None
        or str(request.get("kind") or "") == "input"
        or str(request.get("ask_kind") or hr.get("ask_kind") or "").strip().lower() == "free_text"
        or hr_reply_only
    )
    free_text_choice_id = (
        str(free_text_choice.get("id") or "")
        if free_text_choice is not None
        else ("answer-text" if allow_free_text else None)
    ) or None
    free_text_label = (
        str(free_text_choice.get("label") or "").strip()
        if free_text_choice is not None
        else ("Answer in your own words" if allow_free_text else "")
    )

    if _has_v1_structural(request, hr, real_choices):
        return _project_v1_structural(
            request,
            hr,
            real_choices=real_choices,
            free_text_choice=free_text_choice,
            allow_free_text=allow_free_text,
            free_text_choice_id=free_text_choice_id,
            free_text_label=free_text_label,
        )

    brief_obj = request.get("brief") if isinstance(request.get("brief"), dict) else None
    has_structured = bool(
        brief_obj
        and (
            brief_obj.get("version") == 1
            or any(brief_obj.get(k) for k in ("context", "options", "questions", "ask_kind", "why_you", "tried", "if_skipped"))
        )
    )

    # Parse legacy hr with real (non-free-text) choices so letter badges stay contiguous.
    hr_for_parse = {**hr, "choices": real_choices} if all_choices else hr
    parsed = parse_brief(hr_for_parse)
    scope = request.get("scope")
    scope_markdown = str((scope.get("markdown") if isinstance(scope, dict) else None) or hr.get("scope") or "")

    # Resolve options: structured brief.options first, else legacy parse_brief(hr_for_parse).
    projected_options: list[dict] = []
    recommend_letter = ""
    reason = ""
    if has_structured and isinstance(brief_obj.get("options"), list) and brief_obj["options"]:
        rec_obj = brief_obj.get("recommendation") if isinstance(brief_obj.get("recommendation"), dict) else {}
        rec_cid = str(rec_obj.get("choice_id") or "").strip()
        rec_let = str(rec_obj.get("letter") or "").strip().upper()
        rec_reason = _flat(str(rec_obj.get("reason") or ""))
        choices_by_id = {str(c.get("id") or ""): c for c in real_choices if c.get("id")}
        raw_brief_opts = [o for o in brief_obj["options"] if isinstance(o, dict) and not is_free_text_choice({"id": o.get("choice_id"), "label": o.get("label")})]
        for idx, opt in enumerate(raw_brief_opts):
            cid = str(opt.get("choice_id") or "").strip() or (
                str(real_choices[idx].get("id") or "") if idx < len(real_choices) else ""
            )
            letter = str(opt.get("letter") or "").strip().upper() or chr(65 + idx)
            label = str(opt.get("label") or "").strip() or str(choices_by_id.get(cid, {}).get("label") or "").strip()
            if not label:
                continue
            consequence = _flat(str(opt.get("consequence") or opt.get("detail") or choices_by_id.get(cid, {}).get("explain") or ""))
            is_rec = bool(opt.get("recommended") is True or (rec_cid and cid == rec_cid) or (rec_let and letter == rec_let))
            if is_rec and not recommend_letter:
                recommend_letter = letter
                reason = rec_reason or _flat(str(opt.get("reason") or ""))
            projected_options.append({
                "letter": letter,
                "name": label[:1].upper() + label[1:],
                "detail": consequence,
                "consequence": consequence,
                "recommended": is_rec,
                "reason": (rec_reason or _flat(str(opt.get("reason") or ""))) if is_rec else "",
                "choice_id": cid if request and cid else (cid or None),
            })
        if not reason and rec_reason:
            reason = rec_reason
    else:
        recommend_letter = parsed["recommend_letter"]
        reason = parsed["reason"]
        for i, option in enumerate(parsed["options"]):
            choice = real_choices[i] if i < len(real_choices) else {}
            recommended = option["letter"] == recommend_letter and bool(recommend_letter)
            detail = option.get("detail", "")
            projected_options.append({
                **option,
                "consequence": detail,
                "recommended": recommended,
                "reason": reason if recommended else "",
                "choice_id": choice.get("id") if request else None,
            })

    # Desktop compatibility: the shipped desktop plugin reads only `options` and ignores
    # `allow_free_text`/`free_text_choice_id`, and the pre-cutover projection kept the free-text
    # choice as a trailing option. Expose it separately (not in `options`, so ask_kind and the
    # recommendation stay decision-only) for the model to append until the desktop ships the
    # free-text affordance. A real choice id is required: there is nothing to submit otherwise.
    legacy_free_text_option = None
    legacy_cid = str((free_text_choice or {}).get("id") or "").strip()
    if legacy_cid:
        taken = {str(o.get("letter") or "").upper() for o in projected_options}
        code = 65 + len(projected_options)
        while chr(code) in taken and code < 90:
            code += 1
        legacy_label = free_text_label or "Answer in your own words"
        legacy_free_text_option = {
            "letter": chr(code),
            "name": legacy_label[:1].upper() + legacy_label[1:],
            "detail": _flat(str(free_text_choice.get("explain") or "")),
            "consequence": _flat(str(free_text_choice.get("explain") or "")),
            "recommended": False,
            "reason": "",
            "choice_id": legacy_cid,
        }

    # Questions: explicit brief.questions first, else deterministic extraction from scope markdown.
    brief_questions = (
        [_flat(q) for q in brief_obj.get("questions") or [] if isinstance(q, str) and _flat(q)]
        if has_structured and isinstance(brief_obj.get("questions"), list)
        else []
    )
    extracted_questions = extract_questions(scope_markdown) if not brief_questions else []

    # Determine truthful ask_kind.
    req_kind = str(request.get("kind") or "").strip().lower()
    brief_kind = str(brief_obj.get("ask_kind") or "").strip().lower() if has_structured else ""
    if brief_kind in ("decision", "question", "action"):
        ask_kind = brief_kind
    elif req_kind in ("do", "external_step") or str(hr.get("interaction") or "").strip().lower() == "do":
        ask_kind = "action"
    elif req_kind == "input" or ((brief_questions or extracted_questions) and len(projected_options) < 2):
        ask_kind = "question"
    elif len(projected_options) >= 2 or (req_kind in ("choice", "approval") and len(projected_options) >= 1):
        ask_kind = "decision"
    elif allow_free_text:
        ask_kind = "question"
    else:
        ask_kind = "decision" if projected_options else "action"

    questions = brief_questions if brief_questions else (extracted_questions if ask_kind == "question" else [])

    # Context / Situation: brief.context -> parsed['situation'] -> synthesized inline context from scope.markdown.
    brief_context = _flat(str(brief_obj.get("context") or "")) if has_structured else ""
    situation = brief_context or parsed["situation"]
    if not situation and scope_markdown:
        situation = synthesize_situation(scope_markdown, title=title, strip_questions=bool(questions))
        if not situation and questions:
            # All non-title lines were the questions themselves; keep situation empty rather than duplicating them.
            situation = ""

    brief_why = _flat(str(brief_obj.get("why_you") or "")) if has_structured else ""
    brief_tried = _flat(str(brief_obj.get("tried") or "")) if has_structured else ""
    brief_if_skipped = _flat(str(brief_obj.get("if_skipped") or "")) if has_structured else ""

    only_you = brief_why or parsed["only_you"]
    tried = brief_tried or parsed["tried"]
    ws_info = _extract_working_session_info(request, hr)

    return {
        "ask_kind": ask_kind,
        "situation": situation,
        "why_you": only_you,
        "only_you": only_you,
        "tried": tried,
        "if_skipped": brief_if_skipped,
        "questions": questions,
        "options": projected_options,
        "recommend_letter": recommend_letter,
        "reason": reason,
        "allow_free_text": allow_free_text,
        "free_text_choice_id": free_text_choice_id,
        "free_text_label": free_text_label,
        "legacy_free_text_option": legacy_free_text_option,
        "details": parsed["details"],
        "structured": has_structured,
        **ws_info,
    }


def panel_letters(rows: list[str], extra: int) -> list[str]:
    """Choice-owned badges, then supplemental Skip/Other badges; otherwise positional."""
    choices = rows[:len(rows) - extra]
    own = [(m.group(1).upper() if (m := _OWN_LETTER.match(label)) else '') for label in choices]
    top = max((ord(c) for c in own if c), default=0)
    if not own or not all(own) or len(set(own)) != len(own) or top + extra > 90:
        return [chr(65 + i) for i in range(len(rows))]
    return own + [chr(top + 1 + i) for i in range(extra)]


def _norm(name: str) -> str:
    n = name.lower()
    return "situation" if n.startswith("situation") else "options" if n.startswith("option") else "recommend"


def _at_boundary(text: str, pos: int) -> bool:
    i = pos - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    if i < 0 or text[i] == "\n":
        return True
    if text[i] in "-*>":
        j = i - 1
        while j >= 0 and text[j] in " \t":
            j -= 1
        if j < 0 or text[j] == "\n":
            return True
    return text[i] in ".!?;" and i < pos - 1


def _flat(text: str) -> str:
    return " ".join(text.replace("**", "").replace("__", "").split())


def _clean(scope: str) -> str:
    return scope.replace("\r\n", "\n").replace("\r", "\n")


def _line_start(text: str, pos: int, bullets: bool = False) -> bool:
    i = pos - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    if bullets and i >= 0 and text[i] in "-*>":
        i -= 1
        while i >= 0 and text[i] in " \t":
            i -= 1
    return i < 0 or text[i] == "\n"


def sections(scope: str) -> dict[str, str]:
    """First labelled part, ending at the next label or machine-contract line.

    Prefer real line-start labels to sentence-end mentions of that same label;
    retain sentence labels for inline and mixed layouts.
    """
    scope = _clean(scope)
    marks = [(m.start(), m.end(), _norm(m.group(1))) for m in _HEADING.finditer(scope)]
    taken = [(s, e) for s, e, _ in marks]
    words = [m for m in _WORD_LABEL.finditer(scope)
             if _at_boundary(scope, m.start()) and not any(s <= m.start() < e for s, e in taken)]
    at_line = {name for _, _, name in marks} | {_norm(m.group(1)) for m in words
                                                 if _line_start(scope, m.start(), bullets=True)}
    words = [m for m in words if _line_start(scope, m.start(), bullets=True) or _norm(m.group(1)) not in at_line]
    marks += [(m.start(), m.end(), _norm(m.group(1))) for m in words]
    marks.sort()
    stops = sorted([s for s, _, _ in marks] + [m.start() for m in _CONTRACT_LINE.finditer(scope)])
    out: dict[str, str] = {}
    for start, end, name in marks:
        if name in out:
            continue
        nxt = next((s for s in stops if s >= end), len(scope))
        out[name] = re.sub(r"[\s>*-]+$", "", scope[end:nxt]).strip()
    return out


def options(text: str) -> list[str]:
    """Raw option items, preserving numbered substeps inside lettered options."""
    text = _clean(text)
    cands = [m.start() for m in _OPTION.finditer(text)]
    line = [s for s in cands if _line_start(text, s)]
    lettered = [s for s in line if re.match(r"[-*\s]*(?:\*\*)?(?:[Oo]ption\s+)?\(?[A-F]", text[s:])]
    if len(lettered) >= 2:
        line = lettered
    starts = line if len(line) >= 2 else [s for s in cands if _at_boundary(text, s)]
    items = []
    for i, s in enumerate(starts):
        item = re.sub(r"^[-*]\s*", "", _flat(text[s: starts[i + 1] if i + 1 < len(starts) else len(text)]))
        if item:
            items.append(item)
    return items


def _option_parts(text: str) -> dict[str, str]:
    full = _flat(_RECOMMENDED.sub("", text))
    match = re.match(r"\s*(?:[Oo]ption\s+)?\(?([A-F1-9])(?:\)|\.|:|\s+[-—–])\s*", full)
    letter = match.group(1) if match else ""
    rest = full[match.end():] if match else full
    sep = re.search(r"\s*(?::\s|\s[-—–]\s)", rest)
    if sep and 0 < sep.start() <= 80:
        name, detail = rest[:sep.start()], rest[sep.end():]
    else:
        name = re.split(r"[.;,]\s", rest, maxsplit=1)[0][:80]
        detail = re.sub(r"^[.;,]\s*", "", rest[len(name):])
    def cap(value: str) -> str:
        value = value.strip()
        return value[:1].upper() + value[1:]
    return {"letter": letter, "name": cap(name), "detail": cap(detail)}


def _recommend_parts(text: str) -> tuple[str, str]:
    text = re.sub(r"^\s*recommend(?:ation|ed)?\s*:\s*", "", text, flags=re.I).strip()
    match = re.match(r"(?:[Oo]ption\s+)?\(?([A-F1-9])\)?(?=[\s:.—–-]|$)", text)
    if not match or re.match(r"\s*(?:,|and\b|or\b|/)\s*", text[match.end():], re.I):
        return "", text
    reason = re.sub(r"^[\s.:,—–-]+", "", text[match.end():])
    return match.group(1), re.sub(r"^because\s+", "", reason, flags=re.I).strip()


def _why_parts(text: str) -> tuple[str, str]:
    text = " ".join(text.split())
    tried = bool(re.match(r"tried\s*:", text, re.I))
    only = re.search(r"\bonly you can\b", text, re.I) if tried else re.match(r"only you can\b", text, re.I)
    if only:
        part = re.sub(r"^only you can\s*:?\s*", "", text[only.start():], flags=re.I).strip()
        trail = re.sub(r"^tried\s*:\s*", "", text[:only.start()], flags=re.I).strip()
        return "Only you can: " + part, trail
    if tried:
        return "Agent tried: " + re.sub(r"^tried\s*:\s*", "", text, flags=re.I), ""
    return ("Why you: " + text if text else ""), ""


def parse_brief(request: dict) -> dict:
    """Parse a human_request without inventing letters or changing its scope.

    Choice labels control display order; scope detail is joined by own letter.
    Explicit scope recommendations win over a unique recommended choice. Choice
    labels own their letters (never their list positions or opaque values).
    ``only_you`` is the display-ready reason line; ``tried`` is its details trail.
    Raw parts remain available in ``details`` for validation and diagnostics.
    """
    request = request if isinstance(request, dict) else {}
    parts = sections(str(request.get("scope") or ""))
    raw_options = options(parts.get("options", ""))
    choices = request.get("choices")
    choices = [c for c in choices if isinstance(c, dict)] if isinstance(choices, list) else []
    parsed_options = [_option_parts(item) for item in raw_options]
    if choices:
        # Badges and answer IDs follow choice order, not scope order.
        labels = [str(c.get('label') or '') for c in choices]
        own = [_OWN_LETTER.match(label) for label in labels]
        letters = panel_letters(labels + ['Skip', 'Other'], 2)[:len(choices)]
        use_own = all(own) and letters == [m[1].upper() for m in own if m]
        by_letter = {o['letter']: o for o in parsed_options}
        projected = []
        for i, c in enumerate(choices):
            label = re.sub(r'\s*\(recommended\)\s*$', '', str(c.get('label') or ''), flags=re.I)
            if use_own:
                label = label[own[i].end():]
            letter = letters[i] if use_own else chr(65 + i)
            projected.append({'letter': letter, 'name': label[:1].upper() + label[1:],
                              'detail': by_letter.get(letter, {}).get('detail', '') or str(c.get('explain') or '')})
        parsed_options = projected
    letter, reason = _recommend_parts(_flat(re.split(r'\n[ \t]*\n', parts.get("recommend", ""), maxsplit=1)[0]))
    if not parts.get("recommend"):
        marked = [i for i, c in enumerate(choices) if c.get('recommended') is True or _RECOMMENDED.search(str(c.get("label") or ""))]
        if len(marked) == 1 and marked[0] < len(parsed_options):
            letter = parsed_options[marked[0]]["letter"]
    only_you, tried = _why_parts(str(request.get("why_human") or ""))
    return {"situation": _flat(parts.get("situation", "")),
            "options": [item for item in parsed_options if item["name"]],
            "recommend_letter": letter, "reason": reason,
            "only_you": only_you, "tried": tried, "details": parts}
