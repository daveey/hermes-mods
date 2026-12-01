#!/usr/bin/env python3
"""worktree-owner for Claude Code and Codex: the same owner marker, plus session-end removal of merged trees.

Hook command (stdin = the agent's hook JSON; never blocks, always exits 0):

    python3 <this file> claude     # or: codex

Events:
- PreToolUse (Bash/shell, command mentions `worktree add`): stamp the call's start time.
- PostToolUse (same): every gitdir born since the stamp that the command names (attribution guard of the Hermes
  plugin) gets ``<gitdir>/hermes-owner.json`` with agent, agent_session_id, cwd (+ HERMES_KANBAN_TASK if set).
- Stop (at most every STOP_EVERY_S per session) and SessionEnd: a detached child removes this session's marked
  worktrees that are clean, have no live process cwd inside, and are merged: HEAD is an ancestor of the remote
  default branch (after a fetch), or a merged GitHub PR's head is exactly HEAD (squash merges, deleted branches).
  The branch is kept. Everything else is left for mac-worktree-gc. A locked tree (`git worktree lock`) is always
  kept. On Stop (the session still runs) a tree still at its birth HEAD (marker ``born_head``) has no commits of its
  own and is kept: it may just have been handed to a subagent. SessionEnd removes it as before.

Log: ~/.hermes/logs/worktree-owner.log (lines tagged ``agent:<name>``).
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("worktree_owner_base", _HERE / "__init__.py")
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

STATE = Path.home() / ".hermes" / "cache" / "worktree-owner" / "agent-hook"
SLACK_S = 5.0
FALLBACK_WINDOW_S = 600.0  # no PreToolUse stamp (hook added mid-session): look back this far
# Helpers that run `git worktree add` inside a script, so the agent's command text never says it. Unregistered, their
# trees were claimable by any concurrent card command (2026-10-29: `hermes-core-wt new session-outcome-desktop`).
WT_HELPERS = re.compile(r"\bhermes-core-wt\s+new\b")
STOP_EVERY_S = 300.0
END_DELAY_S = 3.0  # let the agent process exit before checking live cwds


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s or "none")[:120]


def _command(payload: dict) -> str:
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        return ""
    c = ti.get("command", ti.get("cmd", ""))
    if isinstance(c, list):
        c = " ".join(str(x) for x in c)
    return str(c or "")


def _dirs_named(cmd: str, cwd: str) -> list[str]:
    out = [cwd]
    for m in re.finditer(r"(?:\bcd|\bgit\s+-C)\s+(['\"]?)([^\s;&|'\"]+)\1", cmd):
        p = os.path.expanduser(m.group(2))
        out.append(p if os.path.isabs(p) else os.path.join(cwd or "/", p))
    return out


def _stamp_path(sid: str, tuid: str) -> Path:
    return STATE / f"pre-{_safe(sid)}-{_safe(tuid)}"


def register(payload: dict, agent: str, env) -> list[dict]:
    cmd = _command(payload)
    if not (base._mentions_worktree_add(cmd) or WT_HELPERS.search(cmd)):
        return []
    sid = str(payload.get("session_id") or "")
    stamp = _stamp_path(sid, str(payload.get("tool_use_id") or ""))
    if payload.get("hook_event_name") == "PreToolUse":
        STATE.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(time.time()))
        return []
    try:
        since = float(stamp.read_text()) - SLACK_S
        stamp.unlink()
    except (OSError, ValueError):
        since = time.time() - FALLBACK_WINDOW_S
    cwd = str(payload.get("cwd") or "")
    owner = dict(base.owner_from_env(env), agent=agent, agent_session_id=sid or None, cwd=cwd or None)
    owner = {k: v for k, v in owner.items() if v}
    recs = base.register_markers(since, env, _dirs_named(cmd, cwd), cmd, "terminal", owner)
    for r in recs:
        base._log(f"agent:{agent} REGISTER {r['path']} session={sid}")
    return recs


# --- teardown --------------------------------------------------------------------------------------------------------

def merged_pr_heads(path: str, branch: str) -> list[str]:
    """Head oids of merged GitHub PRs from *branch* (empty when gh is missing or the remote isn't GitHub)."""
    gh = shutil.which("gh") or ("/opt/homebrew/bin/gh" if os.path.exists("/opt/homebrew/bin/gh") else None)
    if not gh:
        return []
    try:
        r = subprocess.run([gh, "pr", "list", "--head", branch, "--state", "merged", "--json", "headRefOid",
                            "--limit", "10"], cwd=path, capture_output=True, text=True, timeout=30)
        return [p.get("headRefOid") for p in json.loads(r.stdout or "[]")] if r.returncode == 0 else []
    except Exception:  # noqa: BLE001
        return []


_fetched: dict[str, str | None] = {}
_tips: dict[str, set[str]] = {}  # repo -> origin/<default> sha before and after this run's fetch


def _default_ref(main: str) -> str | None:
    """origin/<default>, freshly fetched once per repo per run."""
    if main in _fetched:
        return _fetched[main]
    ref = base._git(main, "rev-parse", "--abbrev-ref", "origin/HEAD", timeout=20).stdout.strip()
    if not ref or ref == "origin/HEAD":
        ref = next((c for c in ("origin/main", "origin/master")
                    if base._git(main, "rev-parse", "-q", "--verify", c, timeout=20).returncode == 0), None)
    tips = set()
    if ref:
        tips.add(base._git(main, "rev-parse", "-q", "--verify", ref, timeout=20).stdout.strip())
        base._git(main, "fetch", "-q", "origin", ref.split("/", 1)[1], timeout=120)
        tips.add(base._git(main, "rev-parse", "-q", "--verify", ref, timeout=20).stdout.strip())
    _tips[main] = {t for t in tips if t}
    _fetched[main] = ref
    return ref


LEGACY_FRESH_S = 24 * 3600.0
EVENTS = ("Stop", "SessionEnd")


def _lock_reason(gd: str | None) -> str | None:
    """`git worktree lock` reason ('' when locked without one), None when not locked."""
    if not gd:
        return None
    try:
        return Path(gd, "locked").read_text().strip()
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable lock file"


def _fresh_reason(path: str, main: str, head: str, rec: dict | None, gd: str | None) -> str | None:
    """Why a clean 'merged' tree is really one nobody has worked in yet (None: it has done its work).

    `HEAD is an ancestor of origin/<default>` is also true of a tree made a minute ago from origin/<default> and
    handed to a subagent (2026-11-18: two such trees were removed 60 s after the turn ended). A tree still at its
    birth HEAD has no commits of its own, so nothing of it can have landed.
    """
    born = (rec or {}).get("born_head")
    if born:
        return "no commits since it was made" if head == born else None
    # Marker written before born_head existed: within a day of registration, HEAD exactly at the remote default tip
    # (before or after this run's fetch) is the same signature. Older legacy markers keep today's rule.
    try:
        age = time.time() - Path(gd, base.MARKER).stat().st_mtime if gd else None
    except OSError:
        age = None
    if age is not None and age < LEGACY_FRESH_S and head in _tips.get(main, set()):
        return "no commits since it was made (legacy marker, HEAD at the remote default tip)"
    return None


def not_merged_reason(path: str, main: str) -> str | None:
    st = base._git(path, "--no-optional-locks", "status", "--porcelain", timeout=300)
    if st.returncode != 0:
        return "git status failed"
    if st.stdout.strip():
        return "uncommitted/untracked changes"
    # Git's clean status (and non-force worktree remove) permits deleting ignored data.
    # Share the card teardown's conservative scan, including its disposable-cache policy.
    try:
        complex_reason = base._complex_reason(path)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return f"scan failed: {exc}"
    if complex_reason:
        return complex_reason
    head = base._git(path, "rev-parse", "HEAD").stdout.strip()
    ref = _default_ref(main)
    if ref and base._git(main, "merge-base", "--is-ancestor", head, ref).returncode == 0:
        return None
    branch = base._git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch and branch != "HEAD" and head in merged_pr_heads(path, branch):
        return None
    return f"not merged into {ref or 'the default branch'} and no merged PR at HEAD"


def remove_if_merged(path: str, why: str, event: str = "Stop", rec: dict | None = None, gd: str | None = None) -> dict:
    """*event* is the hook that started teardown. Anything but SessionEnd counts as Stop: the session still runs."""
    rp = os.path.realpath(path)
    if any(c == rp or c.startswith(rp + "/") or c == path or c.startswith(path + "/") for c in base.live_cwds()):
        base._log(f"KEEP {path} ({why}): a live process works in it")
        return dict(path=path, action="kept: live process")
    if gd is None:
        gd = base._git(path, "rev-parse", "--absolute-git-dir").stdout.strip() or None
    lock = _lock_reason(gd)
    if lock is not None:
        base._log(f"KEEP {path} ({why}): locked ({lock or 'no reason given'})")
        return dict(path=path, action=f"kept: locked ({lock or 'no reason given'})")
    common = base._git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    main = os.path.dirname(common) if common else path
    keep = not_merged_reason(path, main)
    if keep:
        base._log(f"KEEP {path} ({why}): {keep}; mac-worktree-gc handles it after 7 idle days")
        return dict(path=path, action=f"kept: {keep}")
    if event != "SessionEnd":
        fresh = _fresh_reason(path, main, base._git(path, "rev-parse", "HEAD").stdout.strip(), rec, gd)
        if fresh:
            base._log(f"KEEP {path} ({why}): {fresh}; the session is still running")
            return dict(path=path, action=f"kept: {fresh}")
    # Never --force: without it git refuses a locked tree (and dirty ones), even if one appeared since the checks.
    r = base._git(main, "worktree", "remove", path, timeout=600)
    if r.returncode != 0:
        base._log(f"WARN remove {path} failed: {r.stderr.strip()[:200]}")
        return dict(path=path, action=f"kept: remove failed: {r.stderr.strip()[:120]}")
    base._log(f"REMOVED {path} ({why})")
    return dict(path=path, action="removed")


def teardown(sid: str, agent: str, cwd: str = "", event: str = "Stop") -> list[dict]:
    """Serialised per session (Stop and SessionEnd children can overlap) via an flock."""
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f"lock-{_safe(agent)}-{_safe(sid)}", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        return _teardown(sid, agent, cwd, event)


def _teardown(sid: str, agent: str, cwd: str = "", event: str = "Stop") -> list[dict]:
    _fetched.clear()
    _tips.clear()
    out = []
    for common in base._common_dirs([cwd]):
        for gd in glob.glob(os.path.join(common, "worktrees", "*")):
            try:
                rec = json.loads(Path(gd, base.MARKER).read_text())
            except (OSError, ValueError):
                continue
            # Worker trees must go through the board/run/result gate, never Stop.
            if rec.get('task_id'):
                continue
            if rec.get("agent") != agent or rec.get("agent_session_id") != sid:
                continue
            # The marker is metadata, not authority to choose another tree. Require
            # both Git's backlink and the candidate tree's forward gitdir pointer.
            backlink = base._wt_path(gd)
            path = rec.get("path") or backlink
            if not backlink or not path or os.path.realpath(path) != os.path.realpath(backlink):
                base._log(f"KEEP {path} (agent:{agent}): marker path does not match gitdir backlink")
                continue
            actual = base._git(path, "rev-parse", "--absolute-git-dir")
            if actual.returncode != 0 or os.path.realpath(actual.stdout.strip()) != os.path.realpath(gd):
                base._log(f"KEEP {path} (agent:{agent}): worktree gitdir does not match marker gitdir")
                continue
            if os.path.isdir(path):
                out.append(remove_if_merged(path, f"made by {agent} session {sid}", event, rec, gd))
    return out


def end(payload: dict, agent: str, detach: bool = True) -> list[dict]:
    sid = str(payload.get("session_id") or "")
    if not sid:
        return []
    if payload.get("hook_event_name") == "Stop":
        mark = STATE / f"stop-{_safe(agent)}-{_safe(sid)}"
        try:
            if time.time() - mark.stat().st_mtime < STOP_EVERY_S:
                return []
        except OSError:
            pass
        STATE.mkdir(parents=True, exist_ok=True)
        mark.touch()
    cwd = str(payload.get("cwd") or "")
    event = "SessionEnd" if payload.get("hook_event_name") == "SessionEnd" else "Stop"
    if detach:  # never hold the agent up (and outlive its exit at SessionEnd)
        subprocess.Popen(teardown_argv(agent, sid, cwd, event), cwd="/", stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return []
    return teardown(sid, agent, cwd, event)


def teardown_argv(agent: str, sid: str, cwd: str, event: str) -> list[str]:
    delay = END_DELAY_S if event == "SessionEnd" else 0
    return [sys.executable, str(Path(__file__).resolve()), "--teardown", agent, sid, cwd, str(delay), event]


def parse_teardown_argv(argv: list[str]) -> tuple[str, str, str, float, str]:
    """(agent, sid, cwd, delay, event). The event arg is new: an argv without it (spawned by a hook that predates it)
    or with an unknown value means Stop, the keeping side. SessionEnd re-runs teardown when the session really ends,
    so keeping costs at most a later removal; treating it as SessionEnd could remove a tree a subagent is about to
    work in."""
    _, _, agent, sid, cwd, *rest = argv
    try:
        delay = float(rest[0]) if rest else 0.0
    except ValueError:
        delay = 0.0
    event = rest[1] if len(rest) > 1 and rest[1] in EVENTS else "Stop"
    return agent, sid, cwd, delay, event


def _board_db(env) -> str:
    pinned = (env.get("HERMES_KANBAN_DB") or "").strip()
    if pinned:
        return os.path.expanduser(pinned)
    home = (env.get("HERMES_KANBAN_HOME") or "").strip()
    root = os.path.expanduser(home) if home else os.path.join(os.path.expanduser("~"), ".hermes")
    board = (env.get("HERMES_KANBAN_BOARD") or "").strip()
    if board and board != "default":
        return os.path.join(root, "kanban", "boards", board, "kanban.db")
    return os.path.join(root, "kanban.db")


_LIVE_SQL = """
SELECT 1
FROM task_runs r
JOIN tasks t ON t.id = r.task_id AND t.current_run_id = r.id
WHERE r.id = ? AND r.task_id = ?
  AND r.ended_at IS NULL AND r.status = 'running' AND r.claim_lock IS NOT NULL
  AND t.status = 'running' AND t.claim_lock IS NOT NULL
LIMIT 1
"""


def _use_aurora_kanban(env) -> bool:
    if not base._aurora_kanban_enabled():
        return False
    pinned = (env.get("HERMES_KANBAN_DB") or "").strip()
    if pinned and not base._is_default_or_aurora_board(pinned):
        return False
    home = (env.get("HERMES_KANBAN_HOME") or "").strip()
    if home:
        try:
            if Path(home).expanduser().resolve() != base._default_kanban_root():
                return False
        except Exception:
            return False
    return True


def _valid_completion_time(value):
    """Accept only positive, elapsed epoch seconds or zoned ISO wire times.

    Truthiness is not completion evidence. Unknown types/formats and future
    times preserve worker custody, including on clock skew.
    """
    from datetime import datetime
    import math

    if type(value) in (int, float):
        try:
            return math.isfinite(value) and 0 < value <= time.time()
        except (OverflowError, ValueError):
            return False
    # fromisoformat normalizes out-of-range offset minutes (e.g. +00:99).
    # Validate the ASCII wire grammar and offset component ranges first;
    # datetime then validates the calendar and clock components.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value):
        return False
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return math.isfinite(stamp) and 0 < stamp <= time.time()
    except (ValueError, OverflowError, OSError):
        return False


def _run_live_aurora(task: str, run_id: str):
    """Retain custody unless the exact run is authoritatively completed.

    Missing cards (including 404), malformed detail and unknown lifecycle pairs
    are not proof of completion. Dropping identity would let session cleanup
    bypass Aurora's card-owned KEEP policy for newly registered worktrees.
    """
    try:
        from hermes_cli import aurora_kanban as _ak  # type: ignore
        raw = _ak.AuroraKanbanClient(timeout_s=2.0).get_card(task)
    except Exception:  # noqa: BLE001
        return None
    card = raw.get("card") if isinstance(raw, dict) else None
    if (not isinstance(card, dict) or card.get("id") != task
            or "current_run_id" not in card):
        return None
    if card.get("status") == "running" and card["current_run_id"] == run_id:
        return True
    if card.get("status") != "done" or card["current_run_id"] is not None:
        return None
    runs = raw.get("runs")
    if not isinstance(runs, list) or any(not isinstance(r, dict) for r in runs):
        return None
    matches = [r for r in runs if r.get("id") == run_id]
    if len(matches) != 1:
        return None
    run = matches[0]
    if ((run.get("status"), run.get("outcome")) == ("done", "completed")
            and _valid_completion_time(run.get("ended_at"))):
        return False
    return None


def _run_live(env, task: str, run_id: int | str):
    """True live, False not, None when the board cannot be read. Same rule as Hermes startup."""
    if _use_aurora_kanban(env):
        return _run_live_aurora(task, str(run_id))
    import sqlite3
    db = _board_db(env)
    try:
        if not os.path.isfile(db):
            return None
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            conn.execute("select 1 from sqlite_master limit 1")
        except sqlite3.OperationalError:
            conn = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=2)
            conn.execute("PRAGMA query_only=ON")
        try:
            row = conn.execute(_LIVE_SQL, (run_id, task)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return row is not None


def without_finished_identity(env):
    """Drop HERMES_KANBAN_TASK/RUN_ID when that run is finished. Unreadable board: keep them.

    A bare task with no run id is left alone (this hook cannot prove it stale).
    """
    task = (env.get("HERMES_KANBAN_TASK") or "").strip()
    raw = (env.get("HERMES_KANBAN_RUN_ID") or "").strip()
    use_aurora = _use_aurora_kanban(env)
    if not task or (not raw if use_aurora else not raw.isdigit()):
        return env
    live = _run_live(env, task, raw if use_aurora else int(raw))
    if live is None or live:
        return env
    base._log(
        f"dropped finished kanban identity HERMES_KANBAN_TASK={task} HERMES_KANBAN_RUN_ID={raw} (run is not live)"
    )
    if env is os.environ:
        env.pop("HERMES_KANBAN_TASK", None)
        env.pop("HERMES_KANBAN_RUN_ID", None)
        return env
    return {k: v for k, v in env.items() if k not in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID")}


def handle(payload, agent: str, env=None, detach: bool = True) -> list[dict]:
    env = without_finished_identity(os.environ if env is None else env)
    try:
        if not isinstance(payload, dict):
            return []
        ev = payload.get("hook_event_name")
        if ev in ("PreToolUse", "PostToolUse"):
            return register(payload, agent, env)
        if ev in ("Stop", "SessionEnd"):
            return end(payload, agent, detach)
    except Exception as e:  # noqa: BLE001 - a hook must never break the agent
        base._log(f"agent:{agent} WARN hook failed: {type(e).__name__}: {e}")
    return []


def main(argv: list[str]) -> int:
    if len(argv) >= 5 and argv[1] == "--teardown":
        agent, sid, cwd, delay, event = parse_teardown_argv(argv)
        time.sleep(delay)
        try:
            res = teardown(sid, agent, cwd, event)
            base._log(f"agent:{agent} teardown session={sid} event={event}: {len(res)} marked tree(s), "
                      f"{sum(r['action'] == 'removed' for r in res)} removed")
        except Exception as e:  # noqa: BLE001
            base._log(f"agent:{agent} WARN teardown failed: {type(e).__name__}: {e}")
        return 0
    agent = argv[1] if len(argv) > 1 else "claude"
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return 0
    handle(payload, agent)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
