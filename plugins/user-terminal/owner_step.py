"""kanban_unblock of an owner-terminal ask: say that the owner step still has to run (self-heal kanban-e23aa32ffd).

A card whose run needs a command only the owner's own chat may launch (run_in_user_terminal refuses Kanban workers)
blocks with ``human_request.interaction = "user_terminal"`` and the canonical host_only ask ("From your own Hermes
chat open the owner-terminal flow for task t_…"). When David then says "approved, unblock", the chat called
``kanban_unblock`` and reported "ready and queued": the step the approval was for never ran, and no worker could run
it. ``kanban_unblock`` returns only status/queue/priority fields, so nothing told the chat otherwise.

``transform_unblock_result`` is the plugin's ``transform_tool_result`` hook body for ``kanban_unblock``. In a chat (no
Kanban worker identity in the environment), after a successful unblock (status ``ready``), it reads the task's latest
``blocked`` event (the unblock already cleared the current request). When that ask was an owner-terminal step
(``interaction == "user_terminal"``, or its text names host_only / the owner-terminal flow) and nothing shows the step
ran after the block, it adds ``next_step`` (and ``owner_step``: the ask's action/scope) to the result. Proof the step
ran is either a local user-terminal job for the task (meta owner card == task, or the task id in its reason/command)
whose final status is ``ran`` and whose final status file is newer than the block, or a card comment after the
block carrying a user-terminal job id (a screenless gateway relays the job to the Mac, so the job store is not
local; the asking-the-user skill has the chat comment the job id and log path).
Card history comes only from the Aurora Control Plane. If it is disabled or unavailable, the already committed
unblock result is left unchanged.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re

from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

log = logging.getLogger("user_terminal")

WORKER_ENV = ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_MANAGED_WORKER")
_OWNER_TEXT = re.compile(r"host[_ -]only|owner[- ]terminal", re.I)
JOB_ID = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{6}\b")  # jobs_dir() names: %Y%m%d-%H%M%S-<6 hex>
NEXT_STEP = ("This card's ask was an owner-terminal step (interaction=user_terminal, host_only). Unblocking did not "
             "run it, and no Kanban worker can run it. Run it now from this chat with run_in_user_terminal (the "
             "command is in owner_step.scope / the card's ask and handoff comments), comment the job id and result "
             "on the card, then let the card verify. Do not report 'ready'/'queued' or a priority raise as progress.")


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _card_history(task: str) -> tuple[dict, Callable[[Any], float | None]]:
    """Admit only configured CP Kanban, before making any storage request."""
    cp = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        home = os.environ.get("HERMES_HOME") or Path.home() / ".hermes"
    else:
        home = get_hermes_home()
    # A successful canonical unblock may use URL/token-only configuration.
    env = cp["read_root_env"](home)
    env.update(os.environ)
    if str(env.get("HERMES_AURORA_KANBAN") or "").strip().lower() in cp["FALSY"]:
        raise RuntimeError("Aurora CP Kanban is required; local board readers are retired")
    try:
        from hermes_cli.control_plane import configured_url, configured_token
    except ImportError:
        # Portable plugin-only installs retain the same no-local contract.
        env["HERMES_AURORA_PRIMARY"] = "1"
        config = cp["config"](home, env=env, default_url="")
        url, token = config or ("", "")
    else:
        url = configured_url(read_file=True)
        token = configured_token(read_file=True)
    if not url or not token:
        raise RuntimeError("Aurora CP Kanban is required; local board readers are retired")
    detail = cp["get_card"](url, token, quote(task, safe=""), timeout=2.0)
    return detail, cp["parse_ts"]


def owner_terminal_request(payload: dict) -> dict | None:
    """The block's human_request when it asks for an owner-terminal step, else None."""
    req = payload.get("human_request")
    if not isinstance(req, dict):
        return None
    if str(req.get("interaction") or "").strip().lower() == "user_terminal":
        return req
    text = " ".join(str(req.get(k) or "") for k in ("action", "why_human")) + " " + str(payload.get("reason") or "")
    return req if _OWNER_TEXT.search(text) else None


def _job_ran_for(task: str, jobs: Path, since: float) -> bool:
    if not jobs.is_dir():
        return False
    for job in jobs.iterdir():
        if not job.is_dir():
            continue
        final = job / "final.lock" / "result.json"
        status_file = final if final.exists() else job / "status.json"
        try:
            if json.loads(status_file.read_text()).get("status") != "ran" or status_file.stat().st_mtime <= since:
                continue
        except (OSError, ValueError, AttributeError):
            continue
        try:
            owner = (json.loads((job / "meta.json").read_text()) or {}).get("owner") or {}
        except (OSError, ValueError):
            owner = {}
        if isinstance(owner, dict) and task in (owner.get("task_id"), owner.get("task")):
            return True
        text = ""
        for name in ("reason.txt", "cmd.sh"):
            try:
                text += (job / name).read_text(errors="replace")
            except OSError:
                pass
        if re.search(rf"\b{re.escape(task)}\b", text):
            return True
    return False


def transform_unblock_result(tool_name: str, args: Any, result: Any, *, jobs_root: Callable[[], Path],
                             db_path: Callable[[str | None], str] | None = None) -> str | None:
    """New result string for a chat's kanban_unblock of an unrun owner-terminal step, else None (unchanged)."""
    # The registered hook still passes db_path. Never resolve it, even during a CP outage.
    if tool_name != "kanban_unblock" or any(os.environ.get(k) for k in WORKER_ENV):
        return None
    try:
        res = json.loads(result) if isinstance(result, str) else None
    except ValueError:
        return None
    if not isinstance(res, dict) or res.get("ok") is not True or res.get("source") not in (None, "aurora"):
        return None
    card = res.get("card")
    status = res.get("status") or (card.get("status") if isinstance(card, dict) else None)
    if status != "ready":
        return None
    task = str((args or {}).get("task_id") or res.get("task_id") or "")
    if not task:
        return None
    try:
        detail, parse_ts = _card_history(task)
        card = detail.get("card", detail)
        if not isinstance(card, dict) or card.get("id") != task:
            return None
        events = detail.get("events", card.get("events"))
        comments = detail.get("comments", card.get("comments"))
        if not isinstance(events, list) or not isinstance(comments, list):
            return None
        blocks = [event for event in events if isinstance(event, dict)
                  and event.get("kind") in ("blocked", "card.blocked")]
        if not blocks:
            return None

        def event_key(event):
            created = parse_ts(event.get("created_at"))
            if created is None or not math.isfinite(created):
                raise ValueError("invalid CP block timestamp")
            # Canonical event IDs break timestamp ties when available.
            return created, int(event.get("id") or 0)

        block = max(reversed(blocks), key=event_key)
        payload = block.get("payload")
        req = owner_terminal_request(payload) if isinstance(payload, dict) else None
        if req is None:
            return None
        blocked_at, _ = event_key(block)
        for comment in comments:
            if not isinstance(comment, dict) or not JOB_ID.search(str(comment.get("body") or "")):
                continue
            posted_at = parse_ts(comment.get("created_at"))
            if posted_at is not None and math.isfinite(posted_at) and posted_at > blocked_at:
                return None
        if _job_ran_for(task, Path(jobs_root()), blocked_at):
            return None
    except Exception as exc:  # fail open: the unblock already committed; this is advisory
        log.warning("user_terminal owner_step: could not check kanban_unblock of %s: %s", task, exc)
        return None
    res["next_step"] = NEXT_STEP
    res["owner_step"] = {k: str(req.get(k) or "")[:1500] for k in ("interaction", "action", "scope")}
    return json.dumps(res)
