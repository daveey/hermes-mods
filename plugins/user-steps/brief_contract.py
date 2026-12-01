"""Shared structured brief contract and deterministic brief synthesis for user-steps.

Every canonical ActionRequest v2 carries an optional additive ``brief`` object:
{
  "version": 1,
  "ask_kind": "decision" | "question" | "action",
  "context": "Plain-English context: what happened, what's blocked, what's at stake",
  "tried": "What the agent already checked/tried (optional)",
  "why_you": "Why only David can decide/answer (optional)",
  "questions": ["Exact literal question 1", ...],
  "options": [
    {
      "choice_id": "answer-0",
      "letter": "A",
      "label": "Option label",
      "consequence": "What happens if chosen (cost, time, reversible?)",
      "recommended": true
    }
  ],
  "recommendation": {
    "choice_id": "answer-0",
    "letter": "A",
    "reason": "1-line reason why recommended"
  },
  "if_skipped": "What happens if skipped or marked Not needed (optional)"
}

Zero external dependencies so both core.py, kanban_mirror.py, and chat.py can load
this module directly (including via importlib.util.spec_from_file_location).
"""
from __future__ import annotations

import re
from typing import Any

BRIEF_VERSION = 1
ASK_KINDS = ("decision", "question", "action")

_BRIEF_REQUIRED = ("version", "ask_kind", "context", "questions", "options")
_BRIEF_OPTIONAL = ("tried", "why_you", "recommendation", "if_skipped")
_OPTION_KEYS = ("choice_id", "letter", "label", "consequence", "recommended")
_RECOMMENDATION_KEYS = ("choice_id", "letter", "reason")

_CODE_FENCE = re.compile(r"```.*?```", re.S)
_MD_EMPH = re.compile(r"\*\*|__|~~|`")
_RECOMMENDED_TAG = re.compile(r"\s*\(recommended\)\s*", re.I)
_OWN_LETTER = re.compile(
    r"^\s*(?:[-*\u2022]\s+)?(?:\*\*|__)?(?:[Oo]ption\s+)?\(?([A-Za-z])(?:\*\*|__)?(?:\)|:|\.(?=\s)|\s+[-–—](?=\s))(?:\*\*|__)?\s*",
)
_BARE_CODE = re.compile(r"^\s*(?:option\s+)?\(?([A-Za-z]|\d{1,2})\)?[.:]?\s*$", re.I)

# Section labels (aligned with session-panel/brief.py plus chat prose variants).
_SECTION_MAP = {
    "situation": "situation",
    "context": "situation",
    "background": "situation",
    "tried": "tried",
    "agent tried": "tried",
    "already tried": "tried",
    "only you can": "why_you",
    "why you": "why_you",
    "options": "options",
    "option": "options",
    "choices": "options",
    "recommend": "recommend",
    "recommendation": "recommend",
    "recommended": "recommend",
    "if skipped": "if_skipped",
    "if you skip": "if_skipped",
    "if not needed": "if_skipped",
    "if left unanswered": "if_skipped",
}
_SECTION_NAMES = "|".join(re.escape(k) for k in sorted(_SECTION_MAP, key=len, reverse=True))
_SECTION_HEADING = re.compile(
    rf"^[ \t]*#{{1,6}}[ \t]*(?:\*\*|__)?({_SECTION_NAMES})(?:\*\*|__)?[ \t]*:?(?:\*\*|__)?[ \t]*$",
    re.I | re.M,
)
_SECTION_LABEL = re.compile(
    rf"(?<![\w])(?:\*\*|__)?({_SECTION_NAMES})(?:\*\*|__)?[ \t]*:(?:\*\*|__)?",
    re.I,
)
_CONTRACT_LINE = re.compile(r"^[ \t]*(?:DEVICE|HUMAN_STEP|OBSERVATION|EVIDENCE)[ \t]*:", re.M)

_OPTION_LINE = re.compile(
    r"^[ \t]*(?:[-*\u2022][ \t]+)?(?:\*\*|__)?(?:[Oo]ption[ \t]+)?\(?([A-F1-9])(?:\*\*|__)?"
    r"(?:\)|:(?=\s)|\.(?=\s)|[ \t]+[-—–](?=\s))(?:\*\*|__)?[ \t]*(.+?)[ \t]*$",
    re.M,
)
_BULLET_OPTION_LINE = re.compile(
    r"^[ \t]*(?:[-*\u2022]|\d+[.)])[ \t]+(?:\*\*|__)?([^:\n—–]{2,80}?)(?:\*\*|__)?[ \t]*(?::[ \t]+|[ \t]+[-—–][ \t]+)(.+?)[ \t]*$",
    re.M,
)
_QUESTION_INTRO = re.compile(
    r"\b(?:questions?|please\s+(?:answer|confirm|tell\s+me)|need\s+(?:from\s+you|your\s+answers?)|"
    r"two\s+things|three\s+things|clarify)\b[^.\n]{0,60}:\s*$",
    re.I,
)
_LIST_ITEM = re.compile(r"^[ \t]*(?:[-*\u2022]|(?:Q?\d+|q\d+)[.):]?)[ \t]+(.+?)[ \t]*$")

# Hollow meta-reference patterns: mentions questions/answers/steps without stating them.
_META_REF_ASK = re.compile(
    r"\b(?:answer|reply\s+to|respond\s+to|needs?\s+your|waiting\s+(?:on|for)\s+your|"
    r"give\s+(?:me\s+)?your|send\s+(?:me\s+)?your|provide\s+your|still\s+needs?\s+your)\s+"
    r"(?:the\s+|those\s+|these\s+|my\s+|your\s+)?"
    r"(?:(?:\d+|one|two|three|four|five|six|both|all|several|few|remaining|open|outstanding|"
    r"above|earlier|previous|prior|last|follow[- ]?up)\s+)?"
    r"(?:questions?|answers?|steps?|items?|asks?|clarifications?|responses?)\b",
    re.I,
)
_META_REF_POINTER = re.compile(
    r"\b(?:see\s+above|listed\s+above|mentioned\s+above|from\s+earlier|"
    r"in\s+the\s+(?:last|previous|prior|earlier)\s+(?:step\s+cards?|messages?|repl(?:y|ies)|turns?|cards?)|"
    r"in\s+your\s+(?:for\s+you|action)\s+(?:queue|list|strip)|"
    r"above\s+questions?|those\s+questions?|the\s+two\s+questions?|the\s+\d+\s+questions?|"
    r"read\s+the\s+(?:situation|options?|details?|brief)(?:\s+and\s+\w+)?\s+on\s+this\s+card|"
    r"(?:situation|options?)\s+on\s+this\s+card|"
    r"(?:see|read|check|in|or)\s+comments?\s+#?\d+)\b",
    re.I,
)
_LETTERED_PICK_PROMPT = re.compile(
    r"\b(?:reply|respond|pick|choose|select|answer)\s+(?:option\s+)?[A-F](?:\s*,\s*[A-F])*\s*(?:,?\s*or\s+[A-F])\b",
    re.I,
)
_FALLBACK_UNBLOCK_LABELS = frozenset({"unblock", "archive", "release", "keep parked"})
_GENERIC_EMPTY_INPUT = re.compile(
    r"^(?:answer\s+in\s+your\s+own\s+words|reply\s+in\s+your\s+own\s+words|"
    r"please\s+respond|let\s+me\s+know|your\s+call|your\s+input(?:\s+needed)?|"
    r"waiting\s+on\s+you|needs?\s+your\s+input|reply\s+here|respond\s+here)[.!]?$",
    re.I,
)
_CONCRETE_INPUT_PROMPT = re.compile(
    r"\b(?:paste|enter|type|provide|send|share|give|specify|tell\s+me|supply|write|pick|choose|name|confirm|verify|"
    r"set|select|approve|upload|attach|link|copy)\b.{3,}",
    re.I,
)
_BOILERPLATE_SENTENCE = re.compile(
    r"^(?:Selecting an option records its value on this card and resumes it\.?|"
    r"Your choice acts on this card on its home board:.*|"
    r"Archive abandons the card\.?|"
    r"No commands run from this panel\.?|"
    r"Unblock resumes without a terminal result;.*|"
    r"Send this answer to the agent\..*|"
    r"This does not grant execution permission\.?)$",
    re.I,
)
_SKIP_SENTENCE = re.compile(
    r"\b(?:if\s+(?:you\s+)?skip(?:ped)?|if\s+not\s+needed|if\s+left\s+unanswered|"
    r"if\s+you\s+(?:leave|keep)\s+it|stays?\s+(?:blocked|parked|paused|unchanged)|"
    r"hides?\s+this\s+red|nothing\s+more\s+runs|no\s+more\s+runs)\b",
    re.I,
)
_TICKET_ID = re.compile(r"\b(?:[A-Z]{2,8}-\d{2,6}|t_[a-zA-Z0-9]{8,})\b")
_TIME_TOKEN = re.compile(r"\b\d{1,2}:\d{2}(?:\s*[ap]m)?\b", re.I)
_TOPIC_STOP = frozenset({
    "about", "above", "after", "again", "already", "also", "answer", "answers", "ask", "asks",
    "been", "before", "being", "below", "between", "both", "card", "cards", "clarification",
    "clarifications", "could", "does", "done", "earlier", "from", "give", "have", "here",
    "into", "item", "items", "just", "know", "last", "like", "list", "listed", "make", "more",
    "need", "needs", "next", "only", "open", "other", "outstanding", "please", "previous",
    "prior", "provide", "question", "questions", "queue", "remaining", "reply", "respond",
    "response", "responses", "same", "send", "several", "should", "some", "step", "steps",
    "still", "strip", "that", "their", "them", "then", "there", "these", "they", "this",
    "those", "three", "turn", "turns", "wait", "waiting", "want", "what", "when", "where",
    "which", "while", "will", "with", "words", "would", "your",
})


def _clean(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def _flat(text: Any) -> str:
    return " ".join(_MD_EMPH.sub("", _clean(text)).split()).strip()


def _strip_code(text: str) -> str:
    return _CODE_FENCE.sub("", _clean(text))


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


def _line_start(text: str, pos: int, bullets: bool = False) -> bool:
    i = pos - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    if bullets and i >= 0 and text[i] in "-*>":
        i -= 1
        while i >= 0 and text[i] in " \t":
            i -= 1
    return i < 0 or text[i] == "\n"


def _norm_section(name: str) -> str:
    return _SECTION_MAP.get(" ".join(name.lower().split()), "situation")


def extract_sections(text: str) -> dict[str, str]:
    """Extract labelled brief sections (Situation/Tried/Only you can/Options/Recommend/If skipped)."""
    raw = _clean(text)
    if not raw.strip():
        return {}
    marks = [(m.start(), m.end(), _norm_section(m.group(1))) for m in _SECTION_HEADING.finditer(raw)]
    taken = [(s, e) for s, e, _ in marks]
    words = [
        m for m in _SECTION_LABEL.finditer(raw)
        if _at_boundary(raw, m.start()) and not any(s <= m.start() < e for s, e in taken)
    ]
    at_line = {name for _, _, name in marks} | {
        _norm_section(m.group(1)) for m in words if _line_start(raw, m.start(), bullets=True)
    }
    words = [m for m in words if _line_start(raw, m.start(), bullets=True) or _norm_section(m.group(1)) not in at_line]
    marks += [(m.start(), m.end(), _norm_section(m.group(1))) for m in words]
    marks.sort()
    stops = sorted([s for s, _, _ in marks] + [m.start() for m in _CONTRACT_LINE.finditer(raw)])
    out: dict[str, str] = {}
    for start, end, name in marks:
        if name in out:
            continue
        nxt = next((s for s in stops if s >= end), len(raw))
        val = re.sub(r"[\s>*-]+$", "", raw[end:nxt]).strip()
        if val:
            out[name] = val
    return out


def _split_why_human(text: str) -> tuple[str, str]:
    """Return (tried, why_you) parsed from a why_human or prose block."""
    raw = _flat(text)
    if not raw:
        return "", ""
    tried_m = re.match(r"^(?:agent\s+)?tried\s*:\s*", raw, re.I)
    only_m = re.search(r"\bonly\s+you\s+can\s*:?\s*", raw, re.I) if tried_m else re.match(r"^(?:only\s+you\s+can|why\s+you)\s*:?\s*", raw, re.I)
    if tried_m and only_m:
        tried = raw[tried_m.end():only_m.start()].strip(" .;:")
        why_you = raw[only_m.end():].strip()
        return tried, why_you
    if tried_m:
        return raw[tried_m.end():].strip(), ""
    if only_m:
        return "", raw[only_m.end():].strip()
    return "", raw


def extract_questions(text: str, *, span: str = "") -> list[str]:
    """Extract exact literal questions from markdown/prose (preserving order, deduplicated)."""
    sources = [_strip_code(text)]
    if span and _flat(span) and _flat(span).casefold() not in _flat(text).casefold():
        sources.append(_strip_code(span))

    found: list[str] = []
    seen: set[str] = set()

    def add(q: str) -> None:
        cleaned = " ".join(_MD_EMPH.sub("", q).split()).strip()
        cleaned = re.sub(r"^(?:[-*\u2022]\s+|(?:Q?\d+)[.):]\s*)", "", cleaned).strip()
        if len(cleaned) < 4:
            return
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            found.append(cleaned)

    for src in sources:
        lines = src.split("\n")
        in_question_list = False
        for ln in lines:
            stripped = ln.strip()
            if not stripped:
                in_question_list = False
                continue
            item_m = _LIST_ITEM.match(stripped)
            if item_m:
                item_text = item_m.group(1).strip()
                if "?" in item_text:
                    for q in re.findall(r"[^.!?\n]*\?", item_text):
                        add(q)
                    continue
                if in_question_list and len(_flat(item_text)) >= 6:
                    add(item_text)
                    continue
            else:
                in_question_list = bool(_QUESTION_INTRO.search(_flat(stripped)))
            # Inline sentences ending with '?'
            for q in re.findall(r"[^.!?\n]*\?", stripped):
                # Strip leading framing labels like "Question:" or "Ask:"
                q_clean = re.sub(r"^\s*(?:[-*\u2022]\s+)?(?:\*\*|__)?(?:Q\d+|Question\s*\d*|Ask)(?:\*\*|__)?\s*:\s*", "", q, flags=re.I)
                add(q_clean)
    return found


def _parse_option_line_parts(rest: str) -> tuple[str, str, bool]:
    """Split an option line body into (label, consequence, recommended)."""
    recommended = bool(_RECOMMENDED_TAG.search(rest))
    clean = _flat(_RECOMMENDED_TAG.sub(" ", rest))
    sep = re.search(r"\s*(?::\s+|\s+[-—–]\s+)", clean)
    if sep and 0 < sep.start() <= 90:
        label = clean[:sep.start()].strip(" .:")
        consequence = clean[sep.end():].strip()
    else:
        parts = re.split(r"[.;]\s+", clean, maxsplit=1)
        label = parts[0].strip(" .:")
        consequence = parts[1].strip() if len(parts) > 1 else ""
    return label, consequence, recommended


def parse_option_definitions(text: str) -> list[dict[str, Any]]:
    """Parse lettered/numbered/bulleted option definitions from prose or Options: sections."""
    cleaned = _strip_code(text)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in _OPTION_LINE.finditer(cleaned):
        code = m.group(1).upper()
        body = m.group(2).strip()
        if not body:
            continue
        label, consequence, recommended = _parse_option_line_parts(body)
        if not label:
            continue
        key = f"{code}:{label.casefold()}"
        if key not in seen:
            seen.add(key)
            out.append({
                "letter": code if code.isalpha() else "",
                "code": code,
                "label": label,
                "consequence": consequence,
                "recommended": recommended,
            })
    if not out:
        for m in _BULLET_OPTION_LINE.finditer(cleaned):
            raw_label, raw_detail = m.group(1).strip(), m.group(2).strip()
            if _norm_section(raw_label) in ("situation", "tried", "why_you", "options", "recommend", "if_skipped") and raw_label.lower() in _SECTION_MAP:
                continue
            recommended = bool(_RECOMMENDED_TAG.search(raw_label) or _RECOMMENDED_TAG.search(raw_detail))
            label = _flat(_RECOMMENDED_TAG.sub(" ", raw_label)).strip(" .:")
            consequence = _flat(_RECOMMENDED_TAG.sub(" ", raw_detail)).strip()
            if not label:
                continue
            key = label.casefold()
            if key not in seen:
                seen.add(key)
                out.append({
                    "letter": "",
                    "code": "",
                    "label": label,
                    "consequence": consequence,
                    "recommended": recommended,
                })
    return out


def _clean_choice_label(label: str) -> tuple[str, str, bool]:
    """Return (own_letter, clean_label, has_recommended_tag) for a choice label."""
    raw = str(label or "").strip()
    recommended = bool(_RECOMMENDED_TAG.search(raw))
    no_rec = _flat(_RECOMMENDED_TAG.sub(" ", raw))
    m = _OWN_LETTER.match(no_rec)
    own_letter = m.group(1).upper() if m else ""
    stripped = no_rec[m.end():].strip() if m else no_rec
    # Also handle "A — meaning" from explained_choices
    if not own_letter:
        em = re.match(r"^([A-Za-z])\s+[—–-]\s+(.+)$", no_rec)
        if em:
            own_letter = em.group(1).upper()
            stripped = em.group(2).strip()
    return own_letter, (stripped or no_rec), recommended


def _match_option_def(
    letter: str,
    label: str,
    defs: list[dict[str, Any]],
    extracted_details: dict[str, dict[str, Any]],
    *,
    claimed: set[int] | None = None,
) -> dict[str, Any]:
    """Find best matching consequence/recommended metadata for one choice, merging
    extracted details with markdown-parsed option definitions.

    ``letter`` is the choice's own source identity (an explicit "A —" prefix or a bare-letter label), never a
    display letter invented from the choice order. ``claimed`` collects the indexes of ``defs`` already bound
    to a choice. The result carries ``source_letter``/``def_index`` of the matched definition, if any."""
    low = label.casefold().strip()
    ext_hit: dict[str, Any] = {}
    if low in extracted_details:
        ext_hit = extracted_details[low]
    else:
        for k, v in extracted_details.items():
            if k and (k in low or low in k):
                ext_hit = v
                break

    def_hit: dict[str, Any] = {}
    def_index = -1
    if letter:
        for i, d in enumerate(defs):
            if d.get("letter") == letter or d.get("code") == letter:
                def_hit, def_index = d, i
                break
    if not def_hit and not _is_bare_code_label(label):
        # Exact label identity beats containment, so "Keep" cannot claim "Keep backups and logs".
        for exact in (True, False):
            for i, d in enumerate(defs):
                if claimed is not None and i in claimed:
                    continue
                dl = str(d.get("label") or "").casefold().strip()
                if dl and (dl == low if exact else (dl in low or low in dl)):
                    def_hit, def_index = d, i
                    break
            if def_hit:
                break

    if not ext_hit and not def_hit:
        return {}
    return {
        "label": ext_hit.get("label") or def_hit.get("label") or label,
        "consequence": ext_hit.get("consequence") or def_hit.get("consequence") or "",
        "recommended": bool(ext_hit.get("recommended") is True or def_hit.get("recommended") is True),
        "source_letter": str(def_hit.get("letter") or "") if def_hit else "",
        "def_index": def_index,
    }


def _option_for_letter(
    options: list[dict[str, Any]],
    letter: str,
    source_letters: dict[str, str] | None,
) -> dict[str, Any] | None:
    """The option a source letter ("Recommend: A") names. With parsed source definitions (``source_letters`` is a
    dict, possibly empty) only an option bound to that source option qualifies; a display letter is layout and
    never stands in. Without source definitions (None) the display letter is all there is."""
    if source_letters is None:
        return next((o for o in options if o["letter"] == letter), None)
    return next((o for o in options if source_letters.get(o["choice_id"]) == letter), None)


def extract_recommendation(
    text: str,
    options: list[dict[str, Any]],
    *,
    explicit_reason: str = "",
    sections: dict[str, str] | None = None,
    source_letters: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Resolve recommendation {choice_id, letter, reason} and mark options[].recommended consistently.

    ``source_letters`` maps choice_id to the letter of the source option definition that choice matched, so a
    source "Recommend: A" follows that option through any reordering/relettering of the displayed choices."""
    secs = sections if sections is not None else extract_sections(text)
    rec_text = _flat(re.split(r"\n[ \t]*\n", secs.get("recommend", ""), maxsplit=1)[0]) if secs.get("recommend") else ""
    reason = _flat(explicit_reason)
    rec_letter = ""
    rec_opt: dict[str, Any] | None = None

    if rec_text:
        m = re.match(r"^(?:[Oo]ption\s+)?\(?([A-F1-9])\)?(?=[\s:.—–-]|$)", rec_text)
        if m and not re.match(r"\s*(?:,|and\b|or\b|/)\s*", rec_text[m.end():], re.I):
            rec_letter = m.group(1).upper()
            parsed_reason = re.sub(r"^[\s.:,—–-]+", "", rec_text[m.end():]).strip()
            parsed_reason = re.sub(r"^because\s+", "", parsed_reason, flags=re.I).strip()
            if not reason:
                reason = parsed_reason
        elif not reason:
            reason = rec_text

    if not rec_text and text:
        m = re.search(
            r"\b(?:i\s+)?recommend(?:ed)?\s+(?:option\s+)?\(?([A-F])\)?(?:\s*[-—–:]\s*|\s+because\s+|\s*\(([^)]{4,140})\))?([^\n.]{0,180})",
            _flat(text),
            re.I,
        )
        if m:
            cand_letter = m.group(1).upper()
            if _option_for_letter(options, cand_letter, source_letters) is not None:
                rec_letter = cand_letter
                if not reason:
                    reason = _flat(m.group(2) or m.group(3) or "").strip(" .:-—–")

    if rec_letter:
        rec_opt = _option_for_letter(options, rec_letter, source_letters)

    if rec_opt is None:
        marked = [o for o in options if o.get("recommended") is True]
        if len(marked) == 1:
            rec_opt = marked[0]

    if rec_opt is None and rec_text:
        low_rec = rec_text.casefold()
        hits = [o for o in options if o["label"] and o["label"].casefold() in low_rec]
        if len(hits) == 1:
            rec_opt = hits[0]

    if rec_opt is None:
        return None

    for o in options:
        o["recommended"] = o["choice_id"] == rec_opt["choice_id"]

    return {
        "choice_id": rec_opt["choice_id"],
        "letter": rec_opt["letter"],
        "reason": reason,
    }


def extract_if_skipped(text: str, *, explicit: str = "", sections: dict[str, str] | None = None, overdue: bool = False) -> str:
    if explicit and _flat(explicit):
        return _flat(explicit)
    secs = sections if sections is not None else extract_sections(text)
    if secs.get("if_skipped"):
        return _flat(secs["if_skipped"])
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", _strip_code(text)):
        s = _flat(sentence)
        if s and _SKIP_SENTENCE.search(s) and not _BOILERPLATE_SENTENCE.match(s):
            return s
    if overdue:
        return "Card stays parked in triage; nothing runs until you decide."
    return ""


def _strip_boilerplate_and_lists(text: str, questions: list[str], options: list[dict[str, Any]]) -> str:
    """Keep plain-English context sentences, stripping option menus, boilerplate, and pure question lines."""
    q_low = {q.casefold() for q in questions}
    opt_low = {o["label"].casefold() for o in options if o.get("label")}
    kept: list[str] = []
    for raw_line in _strip_code(text).split("\n"):
        line = _flat(raw_line)
        if not line:
            continue
        if _BOILERPLATE_SENTENCE.match(line):
            continue
        if _OPTION_LINE.match(raw_line) or _BULLET_OPTION_LINE.match(raw_line):
            continue
        if _SECTION_HEADING.match(raw_line):
            continue
        if re.match(r"^(?:tried|agent\s+tried|only\s+you\s+can|why\s+you|options?|recommend(?:ation|ed)?|if\s+skipped)\s*:", line, re.I):
            continue
        if line.casefold() in q_low or line.casefold() in opt_low:
            continue
        # Remove inline exact questions from a mixed line, keeping any context prefix.
        stripped = line
        for q in questions:
            if q and q.casefold() in stripped.casefold():
                idx = stripped.casefold().index(q.casefold())
                stripped = (stripped[:idx] + " " + stripped[idx + len(q):]).strip()
        stripped = " ".join(stripped.split()).strip(" :-—–")
        if stripped and len(stripped) >= 8 and not _BOILERPLATE_SENTENCE.match(stripped):
            # Drop bare "A or B" / "Choose between A and B" shells that add no real context.
            if _is_bare_choice_shell(stripped, options):
                continue
            kept.append(stripped)
    return " ".join(kept).strip()


def _is_bare_choice_shell(text: str, options: list[dict[str, Any]]) -> bool:
    low = _flat(text).casefold().rstrip(".?:!")
    if not low:
        return True
    if re.fullmatch(r"(?:pick|choose|select|reply)(?:\s+(?:one|an\s+option|between|a|b|c|d))?", low):
        return True
    if options:
        rem = low
        for o in options:
            lbl = (o.get("label") or "").casefold()
            if lbl:
                rem = rem.replace(lbl, "")
        rem = re.sub(r"\b(?:pick|choose|select|reply|option|options|between|or|and|one|a|b|c|d|the)\b", "", rem)
        rem = re.sub(r"[^a-z0-9]+", "", rem)
        if len(rem) < 4:
            return True
    return False


def _is_bare_code_label(label: str) -> bool:
    return bool(_BARE_CODE.match(_flat(label)))


def is_hollow_meta_reference(text: str, span: str = "", paragraph: str = "", questions: list[str] | None = None) -> bool:
    """True when the ask only mentions questions/steps/card comments without actually stating them inline."""
    qs = list(questions) if questions is not None else extract_questions(paragraph or text, span=span)
    if qs:
        return False
    combined = "\n".join(x for x in (text, span, paragraph) if x)
    flat = _flat(combined)
    if not flat:
        return False
    if not (_META_REF_ASK.search(flat) or _META_REF_POINTER.search(flat)):
        return False
    # If the body actually carries inline Situation/Options sections (e.g. a complete brief whose
    # action line happens to mention "Read the Situation and Options on this card"), it is NOT hollow.
    secs = extract_sections(combined)
    if len(_flat(secs.get("situation", ""))) >= 20 and len(parse_option_definitions(secs.get("options", ""))) >= 2:
        return False
    return True


def _has_concrete_input_prompt(text: str, span: str, scope_markdown: str) -> bool:
    """True when an input ask without '?' still names a concrete value/item for the user to provide."""
    combined = _flat("\n".join(x for x in (text, span, scope_markdown) if x))
    if not combined or _GENERIC_EMPTY_INPUT.match(combined):
        return False
    if is_hollow_meta_reference(text, span, scope_markdown, []):
        return False
    return bool(_CONCRETE_INPUT_PROMPT.search(combined)) and len(combined.split()) >= 3


def ask_kind_for(kind: str, choices: list[dict[str, Any]] | None = None) -> str:
    if kind == "external_step":
        return "action"
    if kind in ("approval", "choice"):
        return "decision"
    real_choices = [c for c in (choices or []) if isinstance(c, dict) and c.get("id") != "answer-text"]
    if len(real_choices) >= 2:
        return "decision"
    return "question"


def _normalize_extracted_options(raw_options: Any) -> dict[str, dict[str, Any]]:
    """Build {lowercase_label: {label, consequence, recommended}} from rich or plain string extractor options."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_options, list):
        return out
    for item in raw_options:
        if isinstance(item, dict):
            raw_lbl = _flat(item.get("label") or item.get("text") or item.get("name") or "")
            if not raw_lbl:
                continue
            _, clean_lbl, tag_rec = _clean_choice_label(raw_lbl)
            cons = _flat(item.get("consequence") or item.get("explain") or item.get("detail") or "")
            rec = bool(item.get("recommended") is True or tag_rec)
            out[clean_lbl.casefold()] = {"label": clean_lbl, "consequence": cons, "recommended": rec}
            out[raw_lbl.casefold()] = {"label": clean_lbl, "consequence": cons, "recommended": rec}
        elif isinstance(item, str) and item.strip():
            lbl, cons, rec = _parse_option_line_parts(item)
            _, clean_lbl, tag_rec = _clean_choice_label(lbl or item)
            if clean_lbl:
                out[clean_lbl.casefold()] = {
                    "label": clean_lbl,
                    "consequence": cons,
                    "recommended": bool(rec or tag_rec),
                }
    return out


def build_brief(
    *,
    kind: str,
    title: str = "",
    scope_markdown: str = "",
    choices: list[dict[str, Any]] | None = None,
    span: str = "",
    reply: str = "",
    extracted: dict[str, Any] | None = None,
    human_request: dict[str, Any] | None = None,
    overdue: bool = False,
) -> dict[str, Any]:
    """Build a canonical v1 brief object from extracted step data, Kanban human_request, or request fields."""
    ext = extracted if isinstance(extracted, dict) else {}
    hr = human_request if isinstance(human_request, dict) else {}
    choices_list = [c for c in (choices or []) if isinstance(c, dict)]

    # Gather text sources in priority order.
    hr_scope = str(hr.get("scope") or "")
    hr_action = str(hr.get("action") or "")
    hr_why = str(hr.get("why_human") or "")
    hr_evidence = str(hr.get("evidence") or "")
    primary_text = scope_markdown or "\n\n".join(x for x in (hr_action, hr_why, hr_scope, hr_evidence) if x) or title
    parse_text = "\n\n".join(x for x in (hr_scope, scope_markdown, reply) if x) or primary_text
    secs = extract_sections(hr_scope or scope_markdown or primary_text)

    # 1. Tried & why_you
    tried = _flat(ext.get("tried") or secs.get("tried") or "")
    why_you = _flat(ext.get("why_you") or secs.get("why_you") or "")
    if hr_why:
        hr_tried, hr_only = _split_why_human(hr_why)
        if not tried and hr_tried:
            tried = hr_tried
        if not why_you and hr_only:
            why_you = hr_only

    # 2. Questions
    raw_ext_qs = ext.get("questions") if isinstance(ext.get("questions"), list) else []
    questions: list[str] = []
    seen_q: set[str] = set()
    for q in raw_ext_qs:
        fq = _flat(q)
        if fq and fq.casefold() not in seen_q:
            seen_q.add(fq.casefold())
            questions.append(fq)
    if not questions:
        for q in extract_questions(scope_markdown or primary_text, span=span):
            if q.casefold() not in seen_q:
                seen_q.add(q.casefold())
                questions.append(q)
    if not questions and hr_action:
        for q in extract_questions(hr_action):
            if q.casefold() not in seen_q:
                seen_q.add(q.casefold())
                questions.append(q)

    # 3. Options
    extracted_details = _normalize_extracted_options(ext.get("option_details") or ext.get("options"))
    defs = parse_option_definitions(secs.get("options") or parse_text)
    hr_choices = hr.get("choices") if isinstance(hr.get("choices"), list) else []

    brief_options: list[dict[str, Any]] = []
    source_letters: dict[str, str] = {}
    pickable = [c for c in choices_list if c.get("id") != "answer-text"]
    # Source identity first: an explicit letter on the choice, a bare-letter label, or the option's own label.
    # The display letter below is only layout; it must never select a source definition, or reordering the
    # canonical choices would attach another option's consequence and recommendation.
    parsed_choices: list[tuple[str, str, bool, str]] = []
    for ch in pickable:
        own_letter, clean_label, tag_rec = _clean_choice_label(str(ch.get("label") or ""))
        bare = _BARE_CODE.match(_flat(clean_label))
        ident = own_letter or (bare.group(1).upper() if bare and bare.group(1).isalpha() else "")
        parsed_choices.append((own_letter, clean_label, tag_rec, ident))
    matches: list[dict[str, Any]] = []
    claimed: set[int] = set()
    for own_letter, clean_label, _tag_rec, ident in parsed_choices:
        if not ident and _is_bare_code_label(clean_label):
            m: dict[str, Any] = {}  # a bare number names no option label
        else:
            m = _match_option_def(ident, clean_label, defs, extracted_details, claimed=claimed)
        if m.get("def_index", -1) >= 0:
            claimed.add(m["def_index"])
        matches.append(m)
    for idx, ch in enumerate(pickable):
        own_letter, clean_label, tag_rec, _ident = parsed_choices[idx]
        letter = own_letter or chr(65 + idx) if idx < 26 else str(idx + 1)
        matched = matches[idx]
        if matched.get("source_letter"):
            source_letters[str(ch.get("id") or f"answer-{idx}")] = matched["source_letter"]
        hr_opt = hr_choices[idx] if idx < len(hr_choices) and isinstance(hr_choices[idx], dict) else {}
        consequence = _flat(
            ch.get("explain")
            or hr_opt.get("explain")
            or matched.get("consequence")
            or ""
        )
        # If no consequence on approval choices, fall back to outcomes[effect] if meaningful.
        recommended = bool(
            ch.get("recommended") is True
            or hr_opt.get("recommended") is True
            or tag_rec
            or matched.get("recommended") is True
        )
        brief_options.append({
            "choice_id": str(ch.get("id") or f"answer-{idx}"),
            "letter": letter,
            "label": clean_label,
            "consequence": consequence,
            "recommended": recommended,
        })

    # 4. Recommendation
    recommendation = extract_recommendation(
        parse_text,
        brief_options,
        explicit_reason=str(ext.get("recommend_reason") or ""),
        sections=secs,
        source_letters=source_letters if any(d.get("letter") for d in defs) else None,
    )

    # 5. Context
    explicit_ctx = _flat(ext.get("context") or "")
    context = ""
    if explicit_ctx and not is_hollow_meta_reference(explicit_ctx, "", "", []):
        context = explicit_ctx
    elif secs.get("situation"):
        context = _flat(secs["situation"])
    elif hr_action and not _is_bare_choice_shell(hr_action, brief_options):
        ctx_parts = [_flat(hr_action)]
        if hr_evidence:
            ctx_parts.append(_flat(hr_evidence))
        context = " ".join(p for p in ctx_parts if p).strip()
    else:
        context = _strip_boilerplate_and_lists(scope_markdown or primary_text, questions, brief_options)
        if not context and not is_hollow_meta_reference(title, span, scope_markdown, questions):
            # If the whole ask is a concrete single-sentence question with context (e.g. "Disk is 94% full — should I grow it?"),
            # keep a clean context summary when available; leave empty for bare choice shells.
            if questions and len(questions[0].split()) >= 5 and not _is_bare_choice_shell(questions[0], brief_options):
                context = questions[0]

    # 6. If skipped
    if_skipped = extract_if_skipped(
        parse_text,
        explicit=str(ext.get("if_skipped") or ""),
        sections=secs,
        overdue=overdue,
    )

    brief: dict[str, Any] = {
        "version": BRIEF_VERSION,
        "ask_kind": ask_kind_for(kind, choices_list),
        "context": context,
        "questions": questions,
        "options": brief_options,
    }
    if tried:
        brief["tried"] = tried
    if why_you:
        brief["why_you"] = why_you
    if recommendation is not None:
        brief["recommendation"] = recommendation
    if if_skipped:
        brief["if_skipped"] = if_skipped
    return brief


def build_brief_from_request(request: dict[str, Any], *, human_request: dict[str, Any] | None = None, overdue: bool = False) -> dict[str, Any]:
    """Build a canonical v1 brief from an existing canonical v2 request dict."""
    scope = request.get("scope") if isinstance(request.get("scope"), dict) else {}
    return build_brief(
        kind=str(request.get("kind") or "input"),
        title=str(request.get("title") or ""),
        scope_markdown=str(scope.get("markdown") or ""),
        choices=request.get("choices") if isinstance(request.get("choices"), list) else [],
        human_request=human_request,
        overdue=overdue,
    )


def validate_brief_dict(brief: Any) -> dict[str, Any]:
    """Strictly validate a v1 brief dict for ActionRequest v2 schema compliance."""
    if not isinstance(brief, dict):
        raise ValueError("brief must be an object")
    extra = set(brief) - set(_BRIEF_REQUIRED) - set(_BRIEF_OPTIONAL)
    missing = set(_BRIEF_REQUIRED) - set(brief)
    if extra or missing:
        raise ValueError("Invalid brief fields")
    if type(brief["version"]) is not int or brief["version"] != BRIEF_VERSION:
        raise ValueError("brief.version must be 1")
    if brief["ask_kind"] not in ASK_KINDS:
        raise ValueError("brief.ask_kind must be decision, question, or action")
    if not isinstance(brief["context"], str):
        raise ValueError("brief.context must be a string")
    for opt_str in ("tried", "why_you", "if_skipped"):
        if opt_str in brief and not isinstance(brief[opt_str], str):
            raise ValueError(f"brief.{opt_str} must be a string")
    if not isinstance(brief["questions"], list) or not all(isinstance(q, str) for q in brief["questions"]):
        raise ValueError("brief.questions must be a list of strings")
    if not isinstance(brief["options"], list):
        raise ValueError("brief.options must be a list")
    for opt in brief["options"]:
        if not isinstance(opt, dict) or set(opt) != set(_OPTION_KEYS):
            raise ValueError("Invalid brief.options entry")
        for k in ("choice_id", "letter", "label", "consequence"):
            if not isinstance(opt[k], str):
                raise ValueError(f"brief.options[].{k} must be a string")
        if type(opt["recommended"]) is not bool:
            raise ValueError("brief.options[].recommended must be a boolean")
    if "recommendation" in brief:
        rec = brief["recommendation"]
        if not isinstance(rec, dict) or set(rec) != set(_RECOMMENDATION_KEYS):
            raise ValueError("Invalid brief.recommendation")
        for k in _RECOMMENDATION_KEYS:
            if not isinstance(rec[k], str):
                raise ValueError(f"brief.recommendation.{k} must be a string")
    return brief


def validate_brief(
    brief: dict[str, Any],
    kind: str,
    scope_markdown: str,
    *,
    choices: list[dict[str, Any]] | None = None,
    text: str = "",
    span: str = "",
) -> tuple[list[str], list[str]]:
    """Return ``(all_gaps, blocking_gaps)`` for a brief.

    ``all_gaps`` records every missing quality element (advisory + blocking).
    ``blocking_gaps`` is non-empty when publishing as an ``open`` red card would
    produce a hollow/useless ask (meta-reference without questions, bare
    'Answer in your own words' with no concrete question/prompt, or a choice ask
    with no pickable options or neither context nor consequences).
    """
    gaps: list[str] = []
    blocking: list[str] = []
    questions = brief.get("questions") if isinstance(brief.get("questions"), list) else []
    options = brief.get("options") if isinstance(brief.get("options"), list) else []
    context = str(brief.get("context") or "").strip()
    real_opts = [o for o in options if o.get("choice_id") != "answer-text"]

    hollow = is_hollow_meta_reference(text, span, scope_markdown, questions)
    if hollow:
        gaps.append("hollow_meta_reference")
        blocking.append("hollow_meta_reference")

    if kind == "input":
        if not questions:
            if hollow or not _has_concrete_input_prompt(text, span, scope_markdown):
                gaps.append("missing_questions")
                blocking.append("missing_questions")
        if not context and not questions:
            gaps.append("missing_context")
    elif kind == "choice":
        if len(real_opts) == 0:
            gaps.append("missing_options")
            if not context and not questions:
                gaps.append("missing_context")
                blocking.append("missing_options")
                blocking.append("missing_context")
        elif len(real_opts) >= 2:
            if all(_is_bare_code_label(o.get("label", "")) for o in real_opts):
                gaps.append("opaque_option_labels")
                blocking.append("opaque_option_labels")
            # Detect lettered-choice text ("Reply A, B or C") paired only with generic fallback
            # Unblock/Archive buttons and no inline option descriptions.
            combined_ask = "\n".join(x for x in (text, span, scope_markdown) if x)
            opt_labels_low = {_flat(o.get("label", "")).casefold() for o in real_opts}
            if (
                _LETTERED_PICK_PROMPT.search(combined_ask)
                and opt_labels_low
                and opt_labels_low <= _FALLBACK_UNBLOCK_LABELS
                and not any(str(o.get("consequence") or "").strip() for o in real_opts)
            ):
                gaps.append("mismatched_fallback_choices")
                blocking.append("mismatched_fallback_choices")
            if not any(str(o.get("consequence") or "").strip() for o in real_opts):
                gaps.append("missing_option_consequences")
            if not context and not questions:
                gaps.append("missing_context")
            if "missing_option_consequences" in gaps and "missing_context" in gaps:
                blocking.append("missing_option_consequences")
                blocking.append("missing_context")
    elif kind == "approval":
        if not context and not _flat(scope_markdown):
            gaps.append("missing_context")
    elif kind == "external_step":
        if hollow:
            gaps.append("missing_action_steps")
            blocking.append("missing_action_steps")

    # Deduplicate preserving order.
    return list(dict.fromkeys(gaps)), list(dict.fromkeys(blocking))


def brief_allows_collapse(request: dict[str, Any] | None) -> bool:
    """True only when the request's brief carries the questions/options + context inline.

    Chat prose must NOT be collapsed into a passive 'Decision reference' box when
    the linked card lacks a complete brief.
    """
    if not isinstance(request, dict):
        return False
    if request.get("state") == "needs_context":
        return False
    brief = request.get("brief")
    if not isinstance(brief, dict):
        return False
    kind = str(request.get("kind") or "input")
    scope = request.get("scope") if isinstance(request.get("scope"), dict) else {}
    scope_md = str(scope.get("markdown") or "")
    _, blocking = validate_brief(
        brief,
        kind,
        scope_md,
        choices=request.get("choices") if isinstance(request.get("choices"), list) else [],
        text=str(request.get("title") or ""),
    )
    if blocking:
        return False
    ask_kind = brief.get("ask_kind")
    if ask_kind == "question":
        return bool(brief.get("questions")) or _has_concrete_input_prompt(
            str(request.get("title") or ""), "", scope_md
        )
    if ask_kind == "decision":
        real_opts = [o for o in (brief.get("options") or []) if isinstance(o, dict) and o.get("choice_id") != "answer-text"]
        has_context = bool(str(brief.get("context") or "").strip() or brief.get("questions"))
        has_consequences = any(str(o.get("consequence") or "").strip() for o in real_opts)
        if len(real_opts) >= 2:
            return has_context or has_consequences
        return has_context
    return bool(str(brief.get("context") or "").strip() or str(request.get("title") or "").strip())


def _topic_tokens(text: str) -> tuple[set[str], set[str]]:
    """Return (explicit_ids, topic_words) for matching a meta-reference back to its source ask."""
    raw = _flat(text)
    ids = {m.upper() for m in _TICKET_ID.findall(raw)} | {m.lower().replace(" ", "") for m in _TIME_TOKEN.findall(raw)}
    words = {
        w for w in re.findall(r"[a-z0-9]{3,}", raw.casefold())
        if w not in _TOPIC_STOP and not w.isdigit()
    }
    return ids, words


def _step_has_substantive_ask(entry: dict[str, Any]) -> bool:
    """True when a prior step/request holds real literal questions or pickable options."""
    if not isinstance(entry, dict):
        return False
    brief = entry.get("brief")
    if isinstance(brief, dict):
        if brief.get("questions"):
            return True
        real_opts = [o for o in (brief.get("options") or []) if isinstance(o, dict) and o.get("choice_id") != "answer-text"]
        if len(real_opts) >= 2:
            return True
    para = str(entry.get("paragraph") or entry.get("verbatim_span") or entry.get("text") or "")
    if extract_questions(para):
        return True
    opts = entry.get("options") or entry.get("labels") or []
    real_labels = [o for o in opts if str(o or "").strip() and "in your own words" not in str(o).casefold()]
    return len(real_labels) >= 2


def find_prior_for_meta_ref(
    candidate: dict[str, Any],
    prior_steps: list[dict[str, Any]],
    open_asks: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Match a hollow meta-reference back to an open or recent substantive ask in the same session.

    Returns:
      - ``("open_repeat", ask_or_step)`` when an already-open ask/step in the session holds the real questions/options.
      - ``("hydrate", prior_step)`` when a recent prior step holds the real questions/options to hydrate from.
      - ``None`` when no substantive prior ask matches.
    """
    cand_text = "\n".join(str(candidate.get(k) or "") for k in ("text", "verbatim_span", "paragraph"))
    c_ids, c_words = _topic_tokens(cand_text)

    def score(text: str) -> int:
        t_ids, t_words = _topic_tokens(text)
        if c_ids and (c_ids & t_ids):
            return 100 + len(c_words & t_words)
        overlap = len(c_words & t_words)
        if overlap >= 2:
            return 10 + overlap
        if overlap == 1 and len(c_words) <= 2:
            return 5
        return 0

    # 1. Prefer already-open asks/steps in this session -> treat as repeat (no duplicate tile).
    open_candidates: list[tuple[int, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for ask in reversed(open_asks or []):
        if not isinstance(ask, dict):
            continue
        step = ask.get("step") if isinstance(ask.get("step"), dict) else None
        probe = step or ask
        if not _step_has_substantive_ask(probe):
            continue
        aid = str(ask.get("id") or (step or {}).get("id") or "")
        if aid:
            seen_ids.add(aid)
        txt = "\n".join(str(x or "") for x in (
            ask.get("title"),
            (step or {}).get("text"),
            (step or {}).get("paragraph"),
            (step or {}).get("verbatim_span"),
        ))
        sc = score(txt)
        open_candidates.append((sc, ask))

    for st in reversed(prior_steps or []):
        if not isinstance(st, dict) or st.get("status") != "open":
            continue
        if st.get("id") in seen_ids or st.get("requestId") in seen_ids:
            continue
        if not _step_has_substantive_ask(st):
            continue
        txt = "\n".join(str(st.get(k) or "") for k in ("text", "paragraph", "verbatim_span"))
        open_candidates.append((score(txt), {"id": st.get("requestId") or st.get("id"), "step": st, "title": st.get("text")}))

    best_open = max(open_candidates, key=lambda pair: pair[0], default=None)
    if best_open is not None and best_open[0] > 0:
        return ("open_repeat", best_open[1])
    # Pure pointer ("see above", "answer the two questions") with no topic words and a unique open substantive ask.
    if not c_ids and not c_words and len(open_candidates) == 1:
        return ("open_repeat", open_candidates[0][1])

    # 2. Check recent non-open prior steps in the same session to hydrate missing questions + context.
    recent_candidates: list[tuple[int, dict[str, Any]]] = []
    for st in reversed(prior_steps or []):
        if not isinstance(st, dict) or st.get("status") == "open":
            continue
        if not _step_has_substantive_ask(st):
            continue
        txt = "\n".join(str(st.get(k) or "") for k in ("text", "paragraph", "verbatim_span"))
        recent_candidates.append((score(txt), st))

    best_recent = max(recent_candidates, key=lambda pair: pair[0], default=None)
    if best_recent is not None and best_recent[0] > 0:
        return ("hydrate", best_recent[1])
    if not c_ids and not c_words and len(recent_candidates) == 1:
        return ("hydrate", recent_candidates[0][1])
    return None
