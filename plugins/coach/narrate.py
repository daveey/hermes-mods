"""One bounded reminder per live turn after four silent tool calls.

Only public assistant text counts; reasoning and recalled context are not narration.
"""
from __future__ import annotations

import os
import re

RULE = "narrate"
BUDGET_CALLS = 4
MESSAGE = ("[coach narrate] Four consecutive tool calls had no visible assistant text. "
           "Before more tools, write one plain visible line saying what you are checking and why. "
           "Do not put it in reasoning. This call was not run; retry it after that line.")


def visible_text(text) -> str:
    if not isinstance(text, str):
        return ""
    for tag in ("think", "thinking", "memory-context"):
        text = re.sub(rf"<{tag}\b[^>]*>.*?(?:</{tag}>|$)", "", text, flags=re.S | re.I)
    return text.strip() if text.strip() != "(empty)" else ""


def arm(turns, sid, live):
    t = turns.get(sid)
    if t is not None:
        t.update(narrate_live=live, narrate_calls=0, narrate_held=False)


def note_text(turns, sid, text):
    if visible_text(text) and sid in turns:
        turns[sid]["narrate_calls"] = 0
        return True
    return False


def check(turns, sid, tool, args, log, off=None):
    t = turns.get(sid)
    if (not t or not t.get("narrate_live")
            or any(os.environ.get(k) for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK"))
            or os.environ.get("COACH_NARRATE", "1").strip().lower() in ("0", "off", "false", "no")
            or (off is not None and off(RULE, sid=sid, log=log))):
        return None
    calls = t.get("narrate_calls", 0)
    if calls >= BUDGET_CALLS and not t.get("narrate_held"):
        t["narrate_held"] = True
        log({"event": "agent_block", "rule": RULE, "session_id": sid,
             "tool": str(tool or "").rsplit("__", 1)[-1], "calls": calls})
        return MESSAGE
    t["narrate_calls"] = calls + 1
    return None
