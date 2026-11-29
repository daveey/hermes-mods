"""long_wait_pending_reply: refuse one long foreground wait while the user of a live chat has had no reply this turn.

Self-heal agent-f1f8b24e9d: asked "ec2 gateway seems stuck", the agent already had `update exit 0` and HTTP 200, then
ran a foreground `sleep 135; ssh …` "waiting for telemetry" and said nothing until the user asked why it was stuck.
The poll_loop rule only counts repeated polls; this rule covers the first single long wait.

Scope (pre_tool_call): a foreground `terminal` call whose sleeps add up to >= MIN_S seconds, or a `process_manage`
wait with timeout >= MIN_S (no timeout = the terminal default, ~180 s), in an interactive turn (not cron, a subagent
or a Kanban worker) whose user has seen no assistant text or interim message yet, and whose ask does not itself ask
for a delay. background=true is never refused. Held once per turn: the same wait again goes through (logged), so the
rule can never loop. Every check fails open.
"""
from __future__ import annotations

import ast
import os
import re
import textwrap
import time
from pathlib import Path

RULE = "long_wait_pending_reply"
MIN_S = 60.0
# Self-heal kanban-33c561189f: refused a process_manage wait(300) on a rehome dry-run that finished 14 s later with
# every move refused; the forced reply said the cards "are moving to the hub". Both texts now say how to report work
# that is still running, and the process one offers the short wait (< MIN_S, never refused) that returns the result.
_PENDING = ("Name anything still running as still running with its result unknown, never as done or as working; when "
            "its result lands, report it and correct any earlier claim it contradicts.")
MESSAGE = ("[coach long_wait_pending_reply] The user is waiting and has had no reply this turn. Reply now with what "
           "you know, then run the wait with terminal(background=true, notify=true) and report the rest when it "
           "lands. " + _PENDING + " (This long foreground wait was not run.)")
PROCESS_MESSAGE = ("[coach long_wait_pending_reply] The user is waiting and has had no reply this turn. If this job "
                   f"may finish within a minute, a process_manage wait with timeout under {int(MIN_S)} s is allowed: "
                   "use it to report the actual result. Otherwise reply now with what you know; its completion "
                   "notification brings the result. " + _PENDING + " (This long wait was not run.)")

# Shell `sleep 30` and Python/JS `time.sleep(30)` / `asyncio.sleep(30)` (self-heal: a 240 s `while ...: time.sleep(1)`
# heredoc sampler ran unrefused because only the shell form was matched).
_SLEEP = re.compile(r"\bsleep(?:\s+|\s*\(\s*)(\d+(?:\.\d+)?)([smhd]?)\b")
_UNIT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
# The user asked for the delay: "wait 2 minutes", "check in 5 min", "after the update finishes", "later".
_ASKS_DELAY = re.compile(
    r"\bwait\b|\blater\b|\bafter\b|\bin\s+(?:\d+(?:\.\d+)?|an?|a\s+few|a\s+couple(?:\s+of)?)\s*"
    r"(?:s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)\b", re.I)
_WORKER_ENV = ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK")
_NOT_LIVE = ("cron", "kanban")


def wait_seconds(tool: str, args) -> float | None:
    """Seconds this call blocks the turn by design (sleep / process wait), or None for a non-wait or background call."""
    if not isinstance(args, dict):
        return None
    name = str(tool or "").rsplit("__", 1)[-1]
    if name == "terminal":
        return terminal_wait(args)  # a loop with sleep is unbounded, so the first silent sampler is held too
    if name == "process_manage" and str(args.get("action") or "") == "wait":
        t = args.get("timeout")
        try:
            return float(t) if t is not None else 180.0
        except (TypeError, ValueError):
            return None
    return None


# A decision-button turn opens with core's boilerplate ("... after validating, call action_request ..."), whose
# "after" turned off both wait rules for the whole turn (incident 20261121_045343_355be8: two silent foreground
# samplers, 80 s and 240 s). A button pick never asks for a delay, so it counts as no delay ask.
_DECISION = "Canonical user decision."


def asks_delay(ask) -> bool:
    if not isinstance(ask, str) or ask.lstrip().startswith(_DECISION):
        return False
    return bool(_ASKS_DELAY.search(ask))


def live_turn(platform: str = "", parent_session_id: str = "") -> bool:
    if parent_session_id or str(platform or "").lower() in _NOT_LIVE:
        return False
    return not any(os.environ.get(k) for k in _WORKER_ENV)


def _rows(session_id: str, home: str | None = None) -> list | None:
    """The session's newest 200 (role, content, timestamp) state.db rows, newest first; None when unknown (no DB,
    read error). Read-only."""
    if not session_id:
        return None
    path = Path(home or os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")) / "state.db"
    if not path.exists():
        return None
    import sqlite3
    uri = path.resolve().as_uri()
    try:
        try:
            conn = sqlite3.connect(uri + "?mode=ro", uri=True, timeout=0.5)
            conn.execute("select 1 from sqlite_master limit 1")
        except sqlite3.OperationalError:
            # mode=ro fails on a WAL db whose -wal/-shm were deleted: rw + query_only never writes.
            conn = sqlite3.connect(uri + "?mode=rw", uri=True, timeout=0.5)
            conn.execute("PRAGMA query_only=ON")
    except Exception:
        return None
    try:
        return conn.execute("SELECT role, content, timestamp FROM messages WHERE session_id=? ORDER BY id DESC "
                            "LIMIT 200", (session_id,)).fetchall()
    except Exception:
        return None
    finally:
        conn.close()


def persisted_reply(session_id: str, home: str | None = None) -> bool | None:
    """True when state.db holds an assistant row with text after the session's last user row; False when it holds the
    user row and no such reply; None when unknown (no DB, no rows, read error). Read-only; bounded to 200 rows."""
    for role, content, _ts in _rows(session_id, home) or ():
        if role == "assistant" and isinstance(content, str) and content.strip():
            return True
        if role == "user":
            return False
    return None


# ── live_chat_sleep (self-heal agent-57d0cd6941 / agent-9dd87a311d) ──
# long_wait_pending_reply goes quiet after ANY interim text this turn, and a loop of short sleeps never sums to MIN_S.
# Incident: one interim line, ~25 tool calls and 400 s later a foreground `sleep 200; … ship` with no status, then
# "why are you not answering me". This rule refuses, once per turn, a foreground terminal wait of >= MIN_S (a loop
# with sleep counts as unbounded) when the live user's last status is older than STALE_S.
LIVE_RULE = "live_chat_sleep"
STALE_S = 120.0
LIVE_MESSAGE = ("[coach live_chat_sleep] A person is waiting in this chat and has had no status from you for a while; "
                "a foreground wait shows them nothing until it ends. First reply with the status: what is done, what "
                "you are waiting for, and until when. Then run the wait and the retry with terminal(background=true, "
                "notify=true) (or park them on a scheduled card) and end the turn. (This {what} wait was not run.)")
# A real shell loop whose body sleeps. Keep `do` on either the header or a later line.
# Prose `for` and a sleep after `done` are not loops.
_LOOP_SLEEP = re.compile(
    r"(?:^|[;&|({'\"]|\bdo\b|\bthen\b)\s*(?:for|while|until)\b[^\n]*?(?:\bdo|\n\s*do)\b"
    r"(?:(?!\bdone\b)[\s\S])*?\bsleep\s+\d", re.M)
_PY_LOOP = re.compile(r"^([ \t]*)(?:while|for)\b", re.M)


def _python_loop_sleep(command: str) -> bool:
    """Parse each Python loop's suite, never searching past its dedent.

    Commands may wrap Python in a shell heredoc, so parse loop snippets rather than
    the whole shell command. AST body traversal handles nested and inline suites
    without mistaking an `else` suite or string literal for the loop body. This is
    a sampler signal, not a duration estimate (even for a bounded `range`).
    """
    for match in _PY_LOOP.finditer(command):
        indent = len(match[1].expandtabs(8))
        lines = command[match.start():].splitlines(keepends=True)
        end = 1
        for line in lines[1:]:
            if line.strip() and not line.lstrip().startswith("#"):
                prefix = line[:len(line) - len(line.lstrip(" \t"))]
                if len(prefix.expandtabs(8)) <= indent:
                    break
            end += 1
        try:
            tree = ast.parse(textwrap.dedent("".join(lines[:end]).expandtabs(8)))
        except (SyntaxError, ValueError):
            continue
        if not tree.body or not isinstance(tree.body[0], (ast.For, ast.While)):
            continue
        for statement in tree.body[0].body:
            for node in ast.walk(statement):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = node.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
                arg = node.args[0]
                if (name == "sleep" and isinstance(arg, ast.Constant)
                        and isinstance(arg.value, (int, float)) and not isinstance(arg.value, bool)
                        and arg.value >= 0):
                    return True
    return False


def now() -> float:
    return time.time()


def terminal_wait(args) -> float | None:
    """Seconds a foreground terminal call sleeps (inf for a loop with sleep), or None (no sleep, or background)."""
    if not isinstance(args, dict) or args.get("background"):
        return None
    cmd = str(args.get("command") or "")
    if _LOOP_SLEEP.search(cmd) or _python_loop_sleep(cmd):
        return float("inf")
    total = sum(float(n) * _UNIT[u] for n, u in _SLEEP.findall(cmd))
    return total or None


def recent_reply(session_id: str, since: float, home: str | None = None) -> bool | None:
    """True when state.db holds assistant text after the session's last user row stamped at or after `since`; False
    when it holds that user row and no such text; None when unknown. Read-only; bounded to 200 rows."""
    for role, content, ts in _rows(session_id, home) or ():
        if role == "user":
            return False
        if role == "assistant" and isinstance(content, str) and content.strip():
            return isinstance(ts, (int, float)) and ts >= since
    return None


def _coach_off(*names: str, sid: str = "", log=None) -> bool:
    """True when coach's per-rule off-list (off.py: COACH_OFF / settings.off) names any of `names`."""
    try:
        import importlib.util as _ilu
        import sys as _sys
        from pathlib import Path as _P
        cache = _sys.modules.get("_coach_module_cache")
        if cache is None:
            spec = _ilu.spec_from_file_location("_coach_module_cache", _P(__file__).resolve().parent / "module_cache.py")
            assert spec and spec.loader
            cache = _ilu.module_from_spec(spec)
            spec.loader.exec_module(cache)
            cache = _sys.modules.setdefault("_coach_module_cache", cache)
        return bool(cache.load_sibling(_P(__file__).resolve().parent, "off").is_off(*names, sid=sid, log=log))
    except Exception:
        return False


def check_stale(turns: dict, session_id: str, tool: str, args, log) -> str | None:
    """live_chat_sleep: the block message for this call, or None. Runs after check(): a turn that rule already held
    is left alone (one redirect per turn), so a call it let through is never refused twice."""
    if str(tool or "").rsplit("__", 1)[-1] != "terminal":
        return None
    if _coach_off(LIVE_RULE, "long_wait", sid=session_id, log=log):
        return None
    secs = terminal_wait(args)
    if secs is None or secs < MIN_S:
        return None
    t = turns.get(session_id or "")
    if not t or not t.get("live") or t.get("delay") or t.get("held") or not live_turn():
        return None
    at = t.get("replied_at")
    if isinstance(at, (int, float)) and now() - at < STALE_S:
        return None
    rec_secs = None if secs == float("inf") else secs
    if t.get("held_live"):
        log({"event": "live_chat_sleep_repeat", "rule": LIVE_RULE, "session_id": session_id, "secs": rec_secs})
        return None
    if recent_reply(session_id, now() - STALE_S):  # the interim hook is queued and can lag this call
        t["replied_at"] = now()
        return None
    t["held_live"] = True
    log({"event": "agent_block", "rule": LIVE_RULE, "session_id": session_id, "tool": "terminal", "secs": rec_secs,
         "command": str(args.get("command") or "")[:200]})
    return LIVE_MESSAGE.format(what="loop-with-sleep" if rec_secs is None else f"{int(secs)} s")


def check(turns: dict, session_id: str, tool: str, args, log) -> str | None:
    """The block message for this call, or None. `turns[session_id]` is the pre_llm_call record
    {"turn", "live", "delay", "replied", "held"}; `log(rec)` writes the coach log."""
    secs = wait_seconds(tool, args)
    if secs is None or secs < MIN_S:
        return None
    if _coach_off(RULE, "long_wait", sid=session_id, log=log):
        return None
    t = turns.get(session_id or "")
    if not t or not t.get("live") or t.get("delay") or t.get("replied") or not live_turn():
        return None
    name = str(tool).rsplit("__", 1)[-1]
    if t.get("held"):
        log({"event": "long_wait_repeat", "rule": RULE, "session_id": session_id, "tool": name,
             "secs": None if secs == float("inf") else secs})
        return None
    if persisted_reply(session_id):  # the interim hook is queued; text sent with this very call may not be in yet
        t["replied"] = True
        t["replied_at"] = now()  # text the hook has not delivered yet is this moment's status (live_chat_sleep)
        return None
    t["held"] = True
    log({"event": "agent_block", "rule": RULE, "session_id": session_id, "tool": name,
         "secs": None if secs == float("inf") else secs})
    return PROCESS_MESSAGE if name == "process_manage" else MESSAGE
