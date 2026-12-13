"""Refuse asks that tell the owner to run a shell command; the agent runs it with run_in_user_terminal.

The rule lives in the asking-the-user skill ("Never ask the user to run a shell command themselves") and
ask-gate used to enforce it on chat replies. Kanban and Inbox asks were never checked, so a worker card could
file ``kanban_ask_human(... "On the Mac, run: sudo /usr/sbin/DevToolsSecurity -enable")``. ``check(tool, args)``
returns a refusal message for such an ask, else None. Decisions, approvals and GUI/physical steps with no
command ("click Allow on the prompt") pass.

Detection is sentence-level: a sentence refuses when it addresses the owner with a run/paste cue AND carries a
command (sudo, a code span that starts with a known command, a ``$`` prompt line), or names the owner's own
terminal ("in your terminal"). First-person plans ("I will run `git push`") carry no cue and pass.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

REFUSAL = (
    "[ask-command-guard] Refused: this ask tells the owner to run a shell command. Never hand the owner a "
    "command: call run_in_user_terminal with the exact command (reason + command; it opens a terminal window "
    "on the owner's Mac where they only type their password; a deferred tool: tool_call name "
    "run_in_user_terminal). Then block the card only on that job_id (resume it with run_in_user_terminal"
    "(job_id=...)) and continue once it ran. If owner-surface admission refuses a remote worker, retain that "
    "boundary: request the owner-terminal flow from the owner chat on this card, without commands to paste; "
    "do not fabricate a job_id. Re-file the ask only for a true decision or a GUI/physical step "
    "that has no command in it (e.g. click Allow on a prompt). Matched: {why}"
)

_COMMANDS = frozenset(
    "sudo su brew git ssh scp rsync curl wget npm npx pnpm yarn pip pip3 pipx uv python python3 node launchctl "
    "defaults xcode-select xcodebuild security spctl codesign open chmod chown rm mv cp mkdir touch kill killall "
    "pkill systemctl journalctl docker docker-compose gh hermes tailscale softwareupdate swift cargo make bash sh "
    "zsh diskutil networksetup pmset tccutil osascript cd export source echo cat tee ln "
    "devtoolssecurity dscl sysadminctl csrutil nvram scutil mdutil plutil xattr sqlite3 aws terraform kubectl "
    "apt apt-get dnf yum snap ufw mount umount crontab visudo".split())
_SPAN = re.compile(r"`([^`\n]+)`")
_FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.S)
_PROMPT_LINE = re.compile(r"(?m)^\s*(?:[$#>]\s+\S|sudo\s+\S)")
_SENTENCE = re.compile(r"(?<!\d[.!?])(?<=[.!?])\s+(?=[A-Z`\"(])|\n+")
# The owner is addressed: imperative at clause start, or "you/David ... run".
_IMPERATIVE = re.compile(
    r"(?:^|[,:;(\u2014-])\s*(?:\*\*)?(?:please\s+|then\s+|first\s+|next\s+|now\s+)*"
    r"(?:run|execute|paste|type|enter|issue|invoke)\b(?!\s+(?:out|of)\b)", re.I)
_ADDRESSED = re.compile(
    r"\b(?:you|david|user|owner)\s+(?:(?:will\s+|would\s+)?need\s+to|needs\s+to|must|should|have\s+to|has\s+to|"
    r"to|please|can|could|may|just|then|also)?\s*(?:run|execute|paste|type|enter)\b", re.I)
_OWN_TERMINAL = re.compile(
    r"\b(?:in|into|from|via|on)\s+(?:your|a|the|an)\s+(?:own\s+|local\s+|interactive\s+|real\s+)?"
    r"(?:terminal(?:\.app)?|iterm2?|shell|command[- ]line|console)\b|\bopen\s+(?:a\s+|the\s+)?terminal\b", re.I)
_SUDO = re.compile(r"(?<![\w-])sudo\s+[\w/./~-]", re.I)


def _mask_spans(text: str) -> str:
    return _SPAN.sub(" CODE ", text)


def _span_is_command(span: str) -> bool:
    s = span.strip().lstrip("$#> ").strip()
    if not s:
        return False
    first = re.split(r"\s+", s, maxsplit=1)[0].lower().rsplit("/", 1)[-1]
    if first in _COMMANDS:
        return True
    return s.startswith(("/usr/", "/bin/", "/sbin/", "/opt/", "./", "~/")) and " " in s or bool(
        re.match(r"^[\w./-]+\s+--?[A-Za-z][\w-]*", s))


def _has_command(text: str) -> bool:
    if _SUDO.search(text) or _PROMPT_LINE.search(text):
        return True
    if any(_span_is_command(m.group(1)) for m in _SPAN.finditer(text)):
        return True
    # Plain text commands after a directive are common in structured asks.
    return any(_span_is_command(m.group(1)) for m in re.finditer(
        r"\b(?:run|execute|paste|type|enter)\s*:?\s+(.+)", text, re.I))


def _sentences(text: str) -> Iterable[str]:
    # Keep code spans intact (a path's dots must not split a sentence): split on a masked copy's offsets.
    protected = _SPAN.sub(lambda m: " " * len(m.group(0)), text)
    offset = 0
    for split in _SENTENCE.finditer(protected):
        yield text[offset:split.start()]
        offset = split.end()
    yield text[offset:]


def violation(text: Any, *, strong_only: bool = False, label: bool = False) -> str | None:
    """Return the matched evidence when ``text`` tells the owner to run a command, else None.
    ``label``: a choice label/consequence is a button, never a place for a command ("I ran `sudo ...`")."""
    if not isinstance(text, str) or not text.strip():
        return None
    if label and _has_command(text):
        return text.strip()[:160]
    for match in (() if strong_only else _FENCE.finditer(text)):
        fence = match.group(1)
        prefix = text[:match.start()].strip()
        if re.search(r"\bI\s+(?:already\s+)?(?:ran|executed|will\s+run|will\s+execute)\b[^.!?]*$", prefix, re.I):
            text = text.replace(match.group(0), " " * len(match.group(0)), 1)
            continue
        if _PROMPT_LINE.search(fence) or any(_span_is_command(line) for line in fence.splitlines() if line.strip()):
            return "fenced command block"
    for sentence in _sentences(text):
        s = sentence.strip()
        if not s:
            continue
        if _OWN_TERMINAL.search(s) and not re.search(r"\bI\s+(?:will\s+)?open\s+Terminal", s, re.I):
            return s[:160]
        if _ADDRESSED.search(s) and _has_command(s):
            return s[:160]
        if strong_only and re.match(r"(?:\d+[.)]|[-*])\s+", s):
            continue
        if _IMPERATIVE.search(s) and _has_command(s):
            return s[:160]
        if _PROMPT_LINE.search(s):
            return s[:160]
    return None


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _choice_texts(choices: Any) -> Iterable[tuple[str, str]]:
    for c in choices if isinstance(choices, list) else []:
        if isinstance(c, dict):
            for k in ("label", "consequence"):
                if isinstance(c.get(k), str):
                    yield k, c[k]


def _fields(tool: str, args: dict) -> list[tuple[str, Any, Any]]:
    """(field, text, mode) for the owner-facing text of an ask tool; [] for anything else."""
    if tool == "kanban_ask_human":
        out = [(k, args.get(k), False) for k in
               ("title", "situation", "why_human", "question", "unblock_effect", "if_skipped", "action")]
        return out + [("choices", t, "label" if k == "label" else False)
                    for k, t in _choice_texts(args.get("choices"))]
    if tool == "inbox_post":
        ask = args.get("ask") if isinstance(args.get("ask"), dict) else {}
        return [("ask.action", ask.get("action"), False), ("ask.why_human", ask.get("why_human"), False),
                ("title", args.get("title"), False)]
    if tool in {"action_request", "session_outcome"}:
        scope = args.get("scope") if isinstance(args.get("scope"), dict) else {}
        out = [(k, args.get(k), False) for k in ("title", "question", "action", "prompt")]
        out += [("choices", t, "label" if k == "label" else False)
                    for k, t in _choice_texts(args.get("choices"))]
        # A frozen plan lists what the agent will run; only text aimed at the owner counts there.
        return out + [("scope.markdown", t, True) for t in _strings(scope.get("markdown"))]
    return []


def check(tool_name: str, args: Any, _depth: int = 0) -> str | None:
    """Refusal message when this tool call is an ask telling the owner to run a command, else None."""
    if not isinstance(args, dict):
        return None
    tool = (tool_name or "").removeprefix("mcp__")
    if tool == "tool_call" and _depth == 0:
        for call in args.get("calls") or []:
            if isinstance(call, dict):
                msg = check(str(call.get("name") or ""), call.get("arguments"), 1)
                if msg:
                    return msg
        return None
    for field, text, mode in _fields(tool, args):
        why = violation(text, strong_only=mode is True, label=mode == "label")
        if why:
            return REFUSAL.format(why=f"{tool}.{field}: {why!r}")
    return None
