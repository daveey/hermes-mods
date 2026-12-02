"""spin-out core: read a session's transcript and turn the follow-up work at its END into
self-contained child-session prompts (each with a pointer back to the parent).

Read-only on state.db. The LLM call is injected (`llm`) so tests can fake it; production uses
Hermes' auxiliary client (task "spin_out" -> `auxiliary.spin_out.*` config, else the auto model).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

MAX_TASKS = 6
TAIL_MSGS = 40          # transcript window sent to the planner
LAST_REPLY_CHARS = 9000  # the final assistant reply is where the follow-ups live: keep it whole
OLDER_MSG_CHARS = 900

LLM = Callable[[list, int], str]  # (messages, max_tokens) -> text


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))


def _ro_connect(path, timeout=10):
    """Read-only open. mode=ro fails on a WAL db while its -wal/-shm is absent (writers delete them on last close),
    so fall back to mode=rw + query_only, which reads the same data and never writes rows."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
        c.execute("select 1 from sqlite_master limit 1")
        return c
    except sqlite3.OperationalError:
        c = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=timeout)
        c.execute("PRAGMA query_only=ON")
        return c


def _db(path: Optional[Path] = None) -> sqlite3.Connection:
    p = path or hermes_home() / "state.db"
    con = _ro_connect(p, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _norm(s: str) -> str:
    return re.sub(r"[ \t]+", " ", (s or "")).strip()


def _lineage(con, session_id: str, depth: int = 4) -> list[str]:
    """This session plus its compression ancestors (oldest first)."""
    ids, cur = [], session_id
    for _ in range(depth + 1):
        row = con.execute("select id, parent_session_id from sessions where id=?", (cur,)).fetchone()
        if not row:
            break
        ids.append(row["id"])
        parent = row["parent_session_id"]
        if not parent:
            break
        prow = con.execute("select end_reason from sessions where id=?", (parent,)).fetchone()
        if not prow or "compress" not in str(prow["end_reason"] or ""):
            break
        cur = parent
    return list(reversed(ids))


def _is_default_state_db(db_path: Optional[Path]) -> bool:
    if db_path is None:
        return True
    try:
        return Path(db_path).expanduser().resolve() == (hermes_home() / "state.db").expanduser().resolve()
    except Exception:
        return False


def _use_aurora_sessions(db_path: Optional[Path] = None) -> bool:
    if not _is_default_state_db(db_path):
        return False
    try:
        from hermes_cli import aurora_sessions as _as  # type: ignore
        return bool(_as.is_aurora_primary_enabled())
    except Exception:
        return os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")


def _aurora_kanban_enabled() -> bool:
    try:
        from hermes_cli import aurora_kanban as _ak  # type: ignore
        return bool(_ak.is_primary() or _ak.is_enabled())
    except Exception:
        return os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")


def _use_aurora_kanban(home: Optional[Path] = None) -> bool:
    if not _aurora_kanban_enabled():
        return False
    if home is None:
        return True
    try:
        return Path(home).expanduser().resolve() == hermes_home().expanduser().resolve()
    except Exception:
        return False


def _session_info_aurora(session_id: str) -> dict:
    try:
        from hermes_cli import aurora_sessions as _as  # type: ignore
        row = _as.get_session(session_id)
        if not row:
            return {}
        info = {k: row[k] for k in ("id", "title", "cwd", "git_branch", "git_repo_root", "model", "profile_name")
                if k in row}
        resp = _as.get_messages(session_id, limit=500, order="latest", channel="all", include_ancestors=True)
        raw_msgs = (resp or {}).get("messages") or []
        msgs: list[dict] = []
        for m in raw_msgs:
            role = m.get("role")
            if role not in ("user", "assistant"):
                continue
            dk = m.get("display_kind")
            if (dk if dk is not None else "user") not in ("user", ""):
                continue
            content = m.get("content")
            if content is not None and not isinstance(content, str):
                try:
                    content = json.dumps(content, ensure_ascii=False)
                except Exception:
                    content = str(content)
            tc = m.get("tool_calls")
            if isinstance(tc, (list, dict)):
                try:
                    tc = json.dumps(tc, ensure_ascii=False)
                except Exception:
                    tc = None
            msgs.append({"role": role, "content": content, "tool_calls": tc})
        info["messages"] = msgs
        return info
    except Exception as exc:
        return {"error": f"Aurora session read failed: {type(exc).__name__}: {exc}"[:300]}


def session_info(session_id: str, db_path: Optional[Path] = None) -> dict:
    if _use_aurora_sessions(db_path):
        return _session_info_aurora(session_id)
    con = _db(db_path)
    try:
        row = con.execute("select * from sessions where id=?", (session_id,)).fetchone()
        if not row:
            return {}
        keys = row.keys()
        info = {k: row[k] for k in ("id", "title", "cwd", "git_branch", "git_repo_root", "model", "profile_name")
                if k in keys}
        ids = _lineage(con, session_id)
        q = ",".join("?" * len(ids))
        msgs = con.execute(
            f"""select role, content, tool_calls from messages
                where session_id in ({q}) and role in ('user','assistant')
                and coalesce(display_kind,'user') in ('user','') order by id""", ids).fetchall()
        info["messages"] = [dict(m) for m in msgs]
        return info
    finally:
        con.close()


def touched_files(messages: list[dict], limit: int = 20) -> list[str]:
    seen: list[str] = []
    for m in messages:
        raw_tc = m.get("tool_calls")
        if isinstance(raw_tc, list):
            calls = raw_tc
        else:
            try:
                calls = json.loads(raw_tc or "[]") or []
            except Exception:
                continue
        for call in calls if isinstance(calls, list) else []:
            fn = (call or {}).get("function") or {}
            if fn.get("name") not in ("write_file", "patch", "read_file"):
                continue
            try:
                args = fn.get("arguments")
                path = (args if isinstance(args, dict) else json.loads(args or "{}")).get("path")
            except Exception:
                path = None
            if path and path not in seen:
                seen.append(path)
    return seen[-limit:]


def _transcript(messages: list[dict]) -> str:
    msgs = [m for m in messages if (m.get("content") or "").strip()]
    window = msgs[-TAIL_MSGS:]
    out = []
    for i, m in enumerate(window):
        last = i == len(window) - 1 or (m["role"] == "assistant" and all(x["role"] != "assistant" for x in window[i + 1:]))
        cap = LAST_REPLY_CHARS if last else OLDER_MSG_CHARS
        text = _norm(m["content"])
        if len(text) > cap:
            text = text[:cap] + " …[truncated]"
        out.append(f"### {m['role'].upper()}\n{text}")
    return "\n\n".join(out)


def _parse_json(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


PLAN_SYSTEM = """You split the follow-up work left at the END of an AI agent session into independent child sessions.

Find the follow-up work: next steps, open items, "not done yet", gaps, proposed fixes, things the assistant
offered or said should happen next, and user requests that were never completed. Look mainly at the LAST
assistant reply and the latest user messages. Ignore work that is already done.

Rules:
- One task per independent piece of work. Merge items that touch the same code/change. At most %d tasks.
- Every follow-up item becomes a task; never drop or "leave" one for the human. Items that need the human (a
  decision, credentials, a purchase, a physical action like re-plugging a device) are still tasks: the child
  does all the agent-side work (diagnose, gather options, prepare the change, check current state), then asks
  the human for exactly the one thing it needs, and verifies the result once they have done it.
- Each child starts with NO access to this transcript, so its prompt must be self-contained: what the goal is,
  why, the environment (working dir, repo, branch, hosts, services), exact file paths, commands, IDs, URLs,
  decisions already made and constraints, what was already tried or is done, and a concrete done-when check.
  Copy facts verbatim from the transcript; never invent paths, IDs or results.
- Write each prompt as a direct instruction to the child agent ("Fix ...", "Add ..."), in Markdown, 80-350 words.
- Set needs_parent=true when the child will likely need to read the parent transcript for details you could
  not fit (long logs, earlier designs).

Reply with ONLY JSON:
{"tasks": [{"title": "<=7 words", "prompt": "...", "needs_parent": bool}]}""" % MAX_TASKS


def plan(session_id: str, llm: LLM, db_path: Optional[Path] = None, auto: bool = False,
         ledger: Optional[Path] = None) -> dict:
    """``auto=True`` (fired after every finished turn) skips the planner unless the last reply hints at follow-ups.
    Follow-ups already spun out of this session (the ledger) are excluded."""
    info = session_info(session_id, db_path)
    if info.get("error"):
        return {"tasks": [], "skipped": [], "error": info["error"]}
    if not info:
        return {"tasks": [], "skipped": [], "error": "unknown session"}
    idx, reply = last_reply(info)
    if idx < 0:
        return {"tasks": [], "skipped": [], "error": "session has no assistant reply yet"}
    if auto and not has_followups(reply):
        return {"tasks": [], "skipped": [], "auto_skip": "no follow-up cues in the last reply", "reply_index": idx}
    files = touched_files(info["messages"])
    spun = spun_items(session_id, db_path, ledger)
    already = ("ALREADY SPUN OUT (owned by other sessions/cards; never return these or reworded copies):\n"
               + "\n".join(f"- {r['title']}" for r in spun) + "\n\n") if spun else ""
    user = (
        already +
        f"Session title: {info.get('title') or '(none)'}\n"
        f"Working dir: {info.get('cwd') or '(none)'}\n"
        f"Repo: {info.get('git_repo_root') or '(none)'}  branch: {info.get('git_branch') or '(none)'}\n"
        f"Files the session read/edited: {', '.join(files) or 'none'}\n\n"
        f"TRANSCRIPT (latest messages, oldest first):\n\n{_transcript(info['messages'])[-60000:]}"
    )
    try:
        out = _parse_json(llm([{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": user}], 6000))
    except Exception as exc:
        return {"tasks": [], "skipped": [], "error": f"planner failed: {type(exc).__name__}: {exc}"[:300]}
    tasks = []
    for t in (out.get("tasks") or [])[:MAX_TASKS]:
        if not isinstance(t, dict) or not str(t.get("prompt") or "").strip():
            continue
        tasks.append({"title": str(t.get("title") or "Follow-up").strip()[:80],
                      "prompt": str(t["prompt"]).strip(),
                      "needs_parent": bool(t.get("needs_parent"))})
    # Safety net: a model that still returns "skipped" items gets them promoted to tasks, never left behind.
    for s in out.get("skipped") or []:
        if len(tasks) >= MAX_TASKS:
            break
        item = str((s.get("item") if isinstance(s, dict) else s) or "").strip()
        if not item:
            continue
        reason = str(s.get("reason") or "").strip() if isinstance(s, dict) else ""
        tasks.append({"title": item[:80], "needs_parent": True,
                      "prompt": f"{item}\n\n" + (f"Context: {reason}\n\n" if reason else "")
                      + "Read the parent session for details. Do all the agent-side work (diagnose, check current "
                        "state, prepare options or the change), then ask the human for exactly what only they can "
                        "do or decide, and verify the result after they do it."})
    tasks = drop_spun(tasks, spun)
    return {"tasks": tasks, "skipped": [], "title": info.get("title") or "", "cwd": info.get("cwd") or "",
            "profile": info.get("profile_name") or "default", "reply_index": idx}


FOLLOWUP_CUES = re.compile(
    r"(?i)\b(next steps?|follow[- ]ups?|still (open|owed|to do|todo|needed|pending|missing)|not (done|built|wired|tested) yet"
    r"|remaining|left (to do|for you|open)|todo\b|pending|is owed|next is|next up|phase \d|want me to|shall i|should i"
    r"|i can (also|then)|after that|later,? (i|we)|open (items|threads|questions)|not yet)\b")


def last_reply(info: dict) -> tuple[int, str]:
    """(index, text) of the final assistant message with content; (-1, '') when none."""
    msgs = info.get("messages") or []
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m["role"] == "assistant" and (m.get("content") or "").strip():
            return i, m["content"]
    return -1, ""


def has_followups(text: str) -> bool:
    """Cheap pre-filter for the automatic check: only spend a planner call when the last reply hints at more work."""
    return bool(FOLLOWUP_CUES.search(text or ""))


def kanban_cards(tasks: list[dict], parent_id: str, profile: str, cwd: str = "", board: Optional[str] = None,
                 kb=None, created_by: str = "spin-out", key_prefix: str = "spin-out") -> dict:
    """Create one Kanban card per task (title + full child message as body) on ``board`` (None = active board).

    Cards are assigned to ``profile``, linked to the parent session (``session_id``), and work in the parent's
    directory when it still exists (``dir`` workspace), else the board default. ``idempotency_key`` makes a
    second click return the same card instead of a duplicate. ``kb`` = (kanban_db, kanban_db_connect) for tests.
    """
    if kb is None and _aurora_kanban_enabled():
        lane = (board or "default").strip() or "default"
        try:
            from hermes_cli import aurora_kanban as _ak  # type: ignore
            client = _ak.AuroraKanbanClient(timeout_s=10.0)
        except Exception as exc:
            error = f"Aurora card creation unavailable: {type(exc).__name__}: {exc}"[:300]
            return {"board": lane, "cards": [
                {"title": str(t.get("title") or "Follow-up").strip()[:80], "error": error}
                for t in tasks]}
        has_dir = bool(cwd and os.path.isdir(cwd))
        ws_kind = "dir" if has_dir else "scratch"
        meta = {"workspace_path": cwd} if has_dir else {}
        out = []
        for t in tasks:
            title = str(t.get("title") or "Follow-up").strip()[:80]
            try:
                resp = _ak.create_card_from_fields(
                    title=title,
                    body=t.get("message") or t.get("prompt") or "",
                    lane=lane,
                    assignee=profile or "default",
                    created_by=created_by,
                    owning_session_id=parent_id or None,
                    idempotency_key=t.get("key") or f"{key_prefix}:{parent_id}:{title}",
                    workspace_kind=ws_kind,
                    metadata=dict(meta) if meta else None,
                    client=client,
                )
                card = resp.get("card") or resp.get("task") or {}
                tid = str(card.get("id") or "")
                if tid:
                    out.append({"title": title, "task_id": tid})
                else:
                    out.append({"title": title, "error": "Aurora create_card returned no card id"})
            except Exception as exc:
                out.append({"title": title, "error": f"{type(exc).__name__}: {exc}"[:300]})
        return {"board": lane, "cards": out}
    if kb is None:
        from hermes_cli import kanban_db, kanban_db_connect  # type: ignore
        kb = (kanban_db, kanban_db_connect)
    db, connect = kb
    try:
        db.init_db(board=board)
    except Exception:
        pass
    ws = {"workspace_kind": "dir", "workspace_path": cwd} if cwd and os.path.isdir(cwd) else {}
    out, slug = [], board
    con = connect.connect(board=board)
    try:
        try:
            slug = board or db.get_current_board()
        except Exception:
            slug = board or "default"
        for t in tasks:
            title = str(t.get("title") or "Follow-up").strip()[:80]
            try:
                tid = db.create_task(con, title=title, body=t.get("message") or t.get("prompt") or "",
                                     assignee=profile or "default", created_by=created_by, session_id=parent_id,
                                     idempotency_key=t.get("key") or f"{key_prefix}:{parent_id}:{title}",
                                     board=board, **ws)
                out.append({"title": title, "task_id": tid})
            except Exception as exc:
                out.append({"title": title, "error": f"{type(exc).__name__}: {exc}"[:300]})
    finally:
        con.close()
    return {"board": slug, "cards": out}


def child_message(task: dict, parent_id: str, profile: str, parent_title: str) -> str:
    ref = f"@session:{profile or 'default'}/{parent_id}"
    named = f' ("{parent_title}")' if parent_title else ""
    if task.get("needs_parent"):
        tail = (f"Spun out of parent session {ref}{named}. Read the parent transcript for details this brief "
                "does not cover before you start.")
    else:
        tail = (f"Spun out of parent session {ref}{named}. The brief above should be enough; read the parent only "
                "if you hit a gap.")
    return f"{task['prompt']}\n\n---\n{tail}"


# ── spun-out ledger ─────────────────────────────────────────────────────
# Every follow-up launched as a child session or put on Kanban is recorded per parent session in
# <hermes_home>/spin-out/spun.json. The agent hook (`__init__.py`, pre_llm_call) tells the parent once, on its
# next turn, that those items now live elsewhere (with a pointer), so it stops offering them; the planner skips them.
_LEDGER_LOCK = threading.Lock()
SPUN_KEEP = 40  # per parent


def ledger_path() -> Path:
    return hermes_home() / "spin-out" / "spun.json"


def _load_ledger(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_ledger(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def record_spun(parent_id: str, items: list[dict], path: Optional[Path] = None) -> int:
    """Append ``items`` ({title, ref}) to ``parent_id``'s ledger as undelivered. Same title+ref is recorded once."""
    path = path or ledger_path()
    added = 0
    with _LEDGER_LOCK:
        data = _load_ledger(path)
        rows = data.setdefault(parent_id, [])
        have = {(r.get("title"), r.get("ref")) for r in rows}
        for it in items:
            title, ref = str(it.get("title") or "").strip()[:120], str(it.get("ref") or "").strip()
            if not title or (title, ref) in have:
                continue
            rows.append({"title": title, "ref": ref, "at": int(time.time()), "delivered": False})
            have.add((title, ref))
            added += 1
        data[parent_id] = rows[-SPUN_KEEP:]
        if added:
            _save_ledger(path, data)
    return added


def _lineage_ids(session_id: str, db_path: Optional[Path]) -> list[str]:
    if _use_aurora_sessions(db_path):
        try:
            from hermes_cli import aurora_sessions as _as  # type: ignore
            row = _as.get_session(session_id)
            if isinstance(row, dict):
                lids = row.get("_lineage_ids")
                if isinstance(lids, list) and lids:
                    return list(lids)
        except Exception:
            pass
        return [session_id]
    try:
        con = _db(db_path)
        try:
            return _lineage(con, session_id) or [session_id]
        finally:
            con.close()
    except Exception:
        return [session_id]


def spun_items(session_id: str, db_path: Optional[Path] = None, path: Optional[Path] = None) -> list[dict]:
    """Everything spun out of this session or its compression ancestors."""
    data = _load_ledger(path or ledger_path())
    return [r for sid in _lineage_ids(session_id, db_path) for r in data.get(sid) or []]


def take_undelivered(session_id: str, db_path: Optional[Path] = None, path: Optional[Path] = None) -> list[dict]:
    """Undelivered items for this session (lineage-aware), marked delivered. The note rides that turn's user message,
    whose exact bytes are replayed on later turns, so one delivery is enough."""
    path = path or ledger_path()
    ids = _lineage_ids(session_id, db_path)
    out = []
    with _LEDGER_LOCK:
        data = _load_ledger(path)
        for sid in ids:
            for r in data.get(sid) or []:
                if not r.get("delivered"):
                    r["delivered"] = True
                    out.append(r)
        if out:
            _save_ledger(path, data)
    return out


def spun_note(items: list[dict]) -> str:
    lines = [f"- {r['title']}" + (f" → {r['ref']}" if r.get("ref") else "") for r in items]
    return ("[spin-out] The user spun these follow-ups out of this session. They are owned elsewhere now: do not "
            "offer, plan or redo them here; if they come up, point to where they live.\n" + "\n".join(lines))


def drop_spun(tasks: list[dict], spun: list[dict]) -> list[dict]:
    done = {str(r.get("title") or "").strip().lower() for r in spun}
    return [t for t in tasks if str(t.get("title") or "").strip().lower() not in done]


def aux_llm(messages: list, max_tokens: int) -> str:
    from agent.auxiliary_client import call_llm  # type: ignore
    resp = call_llm(task="spin_out", messages=messages, max_tokens=max_tokens, temperature=0, timeout=120)
    return (getattr(resp.choices[0].message, "content", None) or "").strip()


# ── a spun-out child takes over the parent's cards ────────────────────────────────────────────────────
# A brief like "Drive kanban card t_… to completion" hands the parent's card to the child chat. Without a link the
# child's task list is empty and its waits have no visible owner (kanban-abb8d6e8a7: hub chat
# 20261113_195327_45059d). On the child's first turn the agent hook links every card the brief names that the parent
# chat is linked to and that is still open, through core's supported path (``adopt_next_step``: a tui
# ``notify-subscribe`` for a card on this gateway, ``hermes-hub adopt-task`` for another gateway's card).
SPUN_MARK = re.compile(r"Spun out of parent session @session:([\w.-]+)/([\w.-]+)")
CARD_ID = re.compile(r"\bt_[0-9a-f]{16}\b")
CLOSED = ("done", "archived")
MAX_LINKS = 4
LINK_TIMEOUT = 45


def _board_dbs(home: Path) -> list[tuple[str, Path]]:
    out = [("default", home / "kanban.db")] if (home / "kanban.db").exists() else []
    boards = home / "kanban" / "boards"
    if boards.is_dir():
        out += [(d.name, d / "kanban.db") for d in sorted(boards.iterdir()) if (d / "kanban.db").exists()]
    return out


def _parent_open_cards(path: Path, parent_id: str, wanted: list[str]) -> list[str]:
    """``wanted`` cards linked to ``parent_id`` (an unreleased chat link or a tui subscription), not closed."""
    q = ",".join("?" * len(wanted))
    con = _ro_connect(path, timeout=5)
    try:
        have = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        linked: set[str] = set()
        if "task_chat_links" in have:
            linked |= {r[0] for r in con.execute(
                f"select task_id from task_chat_links where chat_session=? and released=0 and task_id in ({q})",
                (parent_id, *wanted))}
        if "kanban_notify_subs" in have:
            linked |= {r[0] for r in con.execute(
                f"select task_id from kanban_notify_subs where platform='tui' and chat_id=? and task_id in ({q})",
                (parent_id, *wanted))}
        if linked and "tasks" in have:
            status = dict(con.execute(f"select id, status from tasks where id in ({q})", wanted).fetchall())
            linked = {t for t in linked if status.get(t) not in CLOSED}
        return [t for t in wanted if t in linked]
    finally:
        con.close()


def _core_next_step(task_id: str, board: str, env: dict) -> dict:
    try:
        from hermes_cli.kanban_origin import adopt_next_step  # type: ignore
    except ImportError as exc:
        return {"ok": False, "error": f"kanban_origin unavailable: {exc}"}
    return adopt_next_step(task_id, board, env=env)


def _run(argv: list[str]) -> tuple[int, str]:
    import shutil
    import subprocess
    exe = shutil.which(argv[0])
    if not exe:
        return 127, f"{argv[0]}: not on PATH"
    try:
        p = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=LINK_TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {LINK_TIMEOUT}s"
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()[-400:]


def _link_spun_cards_aurora(session_id: str, parent_id: str, named: list[str], next_step=None,
                            runner=None) -> list[dict]:
    import shlex
    out: list[dict] = []
    try:
        from hermes_cli import aurora_kanban as _ak  # type: ignore
        client = _ak.AuroraKanbanClient(timeout_s=5.0)
    except Exception as exc:
        return [{"task_id": tid, "board": "", "ok": False, "step": "",
                 "output": f"Aurora card lookup unavailable: {type(exc).__name__}: {exc}"[:300]}
                for tid in list(dict.fromkeys(named))[:MAX_LINKS]]
    for tid in named:
        if len(out) >= MAX_LINKS or any(r["task_id"] == tid for r in out):
            continue
        try:
            resp = client.get_card(tid)
        except Exception as exc:
            out.append({"task_id": tid, "board": "", "ok": False, "step": "",
                        "output": f"Aurora card lookup failed: {type(exc).__name__}: {exc}"[:300]})
            continue
        card = resp.get("card") if isinstance(resp, dict) else None
        if not isinstance(card, dict):
            continue
        if str(card.get("status") or "") in (*CLOSED, "cancelled"):
            continue
        linked = set(_ak._card_linked_sessions(card))
        if parent_id not in linked:
            continue
        board = str(card.get("lane") or _ak._card_board_slug(card) or "default")
        row = {"task_id": tid, "board": board, "ok": False, "step": "", "output": ""}
        if next_step is not None:
            ns, run_fn = next_step, runner or _run
            try:
                hint = ns(tid, board, {"HERMES_SESSION_ID": session_id})
                row["step"] = str(hint.get("next_step") or "")
                if not hint.get("complete") or not row["step"]:
                    row["output"] = "no complete link command"
                else:
                    rc, row["output"] = run_fn(shlex.split(row["step"]))
                    row["ok"] = rc == 0
            except Exception as exc:
                row["output"] = f"{type(exc).__name__}: {exc}"[:300]
        else:
            # Metadata membership is not an adoption/notification receipt. The legacy
            # resolver reads local SQLite; never invoke it in Aurora-primary mode.
            row["output"] = ("no supported Aurora adoption step supplied; use the supported card adoption "
                             "flow, then confirm this card appears in the child chat's task list")
        out.append(row)
    return out


def link_spun_cards(session_id: str, message: str, home: Optional[Path] = None, next_step=None,
                    runner=None) -> list[dict]:
    """Link the parent's open cards named in a spun-out brief to the child chat ``session_id``.

    Returns one ``{task_id, board, ok, step, output}`` per card tried; ``[]`` when ``message`` is no spin-out brief
    or names none of the parent's open cards."""
    import shlex
    m = SPUN_MARK.search(message or "")
    if not m or not session_id:
        return []
    parent_id = m.group(2)
    named = list(dict.fromkeys(CARD_ID.findall(message[:m.start()])))
    if not named:
        return []
    if _use_aurora_kanban(home):
        return _link_spun_cards_aurora(session_id, parent_id, named, next_step=next_step, runner=runner)
    next_step, runner = next_step or _core_next_step, runner or _run
    out: list[dict] = []
    for board, path in _board_dbs(home or hermes_home()):
        try:
            cards = _parent_open_cards(path, parent_id, named)
        except sqlite3.Error:
            continue
        for tid in cards:
            if len(out) >= MAX_LINKS or any(r["task_id"] == tid for r in out):
                continue
            row = {"task_id": tid, "board": board, "ok": False, "step": "", "output": ""}
            try:
                hint = next_step(tid, board, {"HERMES_SESSION_ID": session_id})
                row["step"] = str(hint.get("next_step") or "")
                if not hint.get("complete") or not row["step"]:
                    row["output"] = "no complete link command"
                else:
                    rc, row["output"] = runner(shlex.split(row["step"]))
                    row["ok"] = rc == 0
            except Exception as exc:  # never fail the turn over bookkeeping
                row["output"] = f"{type(exc).__name__}: {exc}"[:300]
            out.append(row)
    return out


def linked_note(rows: list[dict]) -> str:
    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]
    lines = []
    if ok:
        lines.append("[spin-out] This chat took over these Kanban cards from its parent session and is now linked to "
                     "them (a card on another gateway shows up once its owner confirms): "
                     + ", ".join(f"{r['task_id']} (board {r['board']})" for r in ok)
                     + ". Wait on them through the card (its notices wake this chat), not a sleep timer.")
    for r in bad:
        lines.append(f"[spin-out] Linking card {r['task_id']} to this chat failed ({r['output'] or 'unknown'}). "
                     f"This chat drives it, so link it first: run `{r['step'] or 'hermes-hub adopt-task ...'}` in a "
                     "terminal here, then confirm it appears in this chat's task list.")
    return "\n".join(lines)
