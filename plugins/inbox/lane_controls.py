"""Thin Three-Column lane controls; CP owns policy validation and cadence."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

ACTOR = "operator:desktop"
WRITE_TIMEOUT_S = 20.0
REFRESH_TIMEOUT_S = 2.0
ROLES = {"accelerate", "scout", "retro", "probes"}
LOG_ROLES = ROLES | {"critic", "promoter", "builder", "judge", "vetter", "all"}

def _integer(value, name, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"{name} must be an integer in {lo}..{hi}")
    return value


def _connection(bridge, home, lane):
    if not lane or not lane.strip():
        raise ValueError("lane is required")
    cfg = bridge._cp_config(home)
    if cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    return cfg, f"/v1/lanes/{quote(lane, safe='')}"


def _read_lane(bridge, cfg, lane):
    response = bridge._cp_request(*cfg, "GET", "/v1/lanes", timeout=REFRESH_TIMEOUT_S)
    rows = response.get("lanes") or []
    row = next((row for row in rows if isinstance(row, dict) and row.get("name") == lane), None)
    if not isinstance(row, dict):
        raise RuntimeError("CP lane readback failed")
    return row


def _with_lane_refresh(bridge, cfg, lane, acknowledgement, *, clearing_cap=False):
    try:
        row = _read_lane(bridge, cfg, lane)
    except Exception:
        return {**acknowledgement, "refresh_confirmed": False}
    if clearing_cap and ("max_concurrent_runs" not in row or row["max_concurrent_runs"] is not None
                         or "clear_concurrency" in (row.get("available_actions") or [])):
        return {**acknowledgement, "refresh_confirmed": False}
    acknowledged = acknowledgement.get("lane")
    if isinstance(acknowledged, dict) and "paused" in acknowledged:
        epoch, seen = acknowledged.get("pause_epoch"), row.get("pause_epoch")
        newer = type(epoch) is int and type(seen) is int and seen > epoch
        consistent = type(epoch) is int and type(seen) is int and seen == epoch and row.get("paused") is acknowledged["paused"]
        if not newer and not consistent:
            return {**acknowledgement, "refresh_confirmed": False}
    return {**acknowledgement, "lane": row, "refresh_confirmed": True}


def _write(bridge, cfg, path, body, *, lane):
    if body.get("max_concurrent_runs") is not None:
        raise ValueError("lanes are uncapped; use pause/resume instead")
    groups = {}
    def add(key, value, ttl=None):
        if ttl is not None and type(ttl) is not int:
            raise ValueError("ttl_seconds must be an integer")
        groups.setdefault(ttl, {})[key] = value
    current = None
    if body.get("clear_role_policy"):
        current = bridge._cp_request(*cfg, "GET", path + "/policy", timeout=WRITE_TIMEOUT_S)
        if not isinstance(current, dict) or not isinstance(current.get("switches"), dict):
            raise RuntimeError("CP did not return lane policy switches")
        for key in current["switches"]:
            if key == "roles.preset" or key.startswith("roles.dials."):
                add(key, None)
    policy = body.get("role_policy") or {}
    role_ttl = body.get("role_policy_ttl_seconds")
    if "preset" in policy:
        add("roles.preset", policy["preset"], role_ttl)
    for key, value in policy.get("dials", {}).items():
        add(f"roles.dials.{key}", value, role_ttl)
    for key, value in (body.get("approval_overrides") or {}).items():
        add(f"approvals.{key}", {"limit_usd": value["limit_usd"]} if value is not None else None,
            value.get("ttl_seconds") if value is not None else None)
    if body.get("clear_max_concurrent_runs"):
        add("throttle.mode", "elastic")
        add("throttle.cap", None)
    if not groups:
        raise ValueError("no supported lane policy changes")
    if len(groups) != 1:
        raise ValueError("lane policy changes must use the same TTL")
    ttl, changes = next(iter(groups.items()))
    revision = body.get("expected_revision")
    if revision is None:
        if current is None:
            current = bridge._cp_request(*cfg, "GET", path + "/policy", timeout=WRITE_TIMEOUT_S)
        if not isinstance(current, dict) or type(current.get("revision")) is not int:
            raise RuntimeError("CP did not return lane policy revision")
        revision = current["revision"]
    request = {"actor": body.get("actor", ACTOR),
               "reason": body.get("reason") or "desktop lane policy update",
               "changes": changes, "expected_revision": revision}
    if ttl is not None:
        request["ttl_seconds"] = ttl
    result = bridge._cp_request(*cfg, "PATCH", path + "/policy", body=request, timeout=WRITE_TIMEOUT_S)
    if not isinstance(result, dict) or not isinstance(result.get("policy"), dict):
        raise RuntimeError("CP did not acknowledge lane policy update")
    return _with_lane_refresh(bridge, cfg, lane, result, clearing_cap=bool(body.get("clear_max_concurrent_runs")))


def role_frequency(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    if payload.get("max_concurrent_runs") is not None:
        raise ValueError("lanes are uncapped; use pause/resume instead")
    body: dict[str, Any] = {"actor": ACTOR}
    if "expected_revision" in payload:
        revision = payload["expected_revision"]
        if type(revision) is not int or revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        body["expected_revision"] = revision
    if payload.get("clear"):
        body["clear_role_policy"] = True
    policy = {}
    # CP's registry owns switch names, enum values, limits and TTL constraints.
    if "preset" in payload:
        if not isinstance(payload["preset"], str):
            raise ValueError("preset must be a string")
        policy["preset"] = payload["preset"]
    if "dials" in payload:
        raw = payload["dials"]
        if not isinstance(raw, dict) or not raw or any(not isinstance(k, str) or not isinstance(v, str) for k, v in raw.items()):
            raise ValueError("dials must be a nonempty object of strings")
        policy["dials"] = dict(raw)
    if "approval_overrides" in payload:
        overrides = payload["approval_overrides"]
        if not isinstance(overrides, dict):
            raise ValueError("approval_overrides must be an object")
        for key, entry in overrides.items():
            if not isinstance(key, str) or (entry is not None and (not isinstance(entry, dict) or set(entry) - {"limit_usd", "ttl_seconds"} or "limit_usd" not in entry)):
                raise ValueError("invalid approval override")
        body["approval_overrides"] = overrides
    if policy:
        body["role_policy"] = policy
        if payload.get("ttl_seconds") is not None:
            body["role_policy_ttl_seconds"] = payload["ttl_seconds"]
    if not policy and not body.get("approval_overrides") and not body.get("clear_role_policy"):
        raise ValueError("preset, dials or approval_overrides is required")
    try:
        return {"ok": True, **_write(bridge, cfg, path, body, lane=lane)}
    finally:
        bridge.invalidate_cache(lane)


def throttle(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    if payload.get("mode") not in ("elastic", "uncapped") or payload.get("max_concurrent_runs") is not None or payload.get("ttl_seconds") is not None:
        raise ValueError("lanes are uncapped; throttle only clears a legacy cap; use pause/resume instead")
    # target_share_pct remains ignored for compatibility with older clients.
    body = {"actor": ACTOR, "clear_max_concurrent_runs": True, "reason": "desktop elastic"}
    try:
        return {"ok": True, "mode": "elastic", **_write(bridge, cfg, path, body, lane=lane)}
    finally:
        bridge.invalidate_cache(lane)


def governor(bridge, home, lane, payload):
    """Compatibility governor: clear legacy caps and use lifecycle pause/resume."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    if payload.get("max_concurrent_runs") is not None:
        raise ValueError("lanes are uncapped; use pause/resume instead")
    if "paused" in payload and type(payload["paused"]) is not bool:
        raise ValueError("paused must be a boolean")
    clear = "max_concurrent_runs" in payload or payload.get("clear_max_concurrent_runs") is True
    if clear and "paused" in payload:
        raise ValueError("clear legacy caps and pause/resume in separate requests")
    if not clear and "paused" not in payload:
        raise ValueError("paused or clearing a legacy cap is required")
    epoch = payload.get("expected_epoch")
    if (payload.get("paused") is False or epoch is not None) and (type(epoch) is not int or epoch < 0):
        raise ValueError("expected_epoch must be a nonnegative integer")
    cfg, path = _connection(bridge, home, lane)
    body = {"actor": ACTOR, "reason": payload.get("reason") or "desktop lane governor update"}
    try:
        result = {}
        if clear:
            result = _write(bridge, cfg, path, {**body, "clear_max_concurrent_runs": True}, lane=lane)
        if "paused" in payload:
            action = "pause" if payload["paused"] else "resume"
            if action == "resume":
                body["expected_epoch"] = epoch
            response = bridge._cp_request(*cfg, "POST", path + "/" + action, body=body, timeout=WRITE_TIMEOUT_S)
            if not isinstance(response, dict) or not isinstance(response.get("lane"), dict):
                raise RuntimeError("CP did not acknowledge lane lifecycle update")
            result = _with_lane_refresh(bridge, cfg, lane, response)
        return {"ok": True, **result}
    finally:
        bridge.invalidate_cache(lane)

def trigger_role(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    role = payload.get("role")
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError("role must be accelerate, scout, retro or probes")
    if role in {"accelerate", "retro"}:
        result = bridge._cp_put_or_create_lane(
            *cfg,
            lane,
            {"actor": ACTOR, "kind": role},
            method="POST",
            subpath="/guardian/trigger",
            timeout=WRITE_TIMEOUT_S,
        )
        card_id = result.get("card_id")
        if not card_id:
            raise RuntimeError("CP did not acknowledge role trigger")
        card = bridge._cp_request(*cfg, "GET", f"/v1/cards/{quote(card_id, safe='')}").get("card", {})
    else:
        # A client key provides safe retries without permanently deduplicating
        # separate deliberate clicks. Never retry an ambiguous POST internally.
        key = payload.get("idempotency_key")
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise ValueError("scout/probes require idempotency_key (1..128 characters)")
        result = bridge._cp_request(*cfg, "POST", "/v1/cards", body={
            "title": f"{role}: one-shot lane pass", "lane": lane,
            "body": f"Run one bounded {role} pass for this lane using its repository manifest and role instructions. "
                    "For scout, inspect and propose ideas only; do not implement or auto-approve. "
                    "For probes, execute existing declared probes only; report real results, do not change code. "
                    "Settle this card with a completion receipt and numerical summary.",
            "status": "ready", "created_by": ACTOR, "human_approved": True,
            "assignee": "default", "workspace_kind": "scratch", "required_capabilities": [],
            "max_runtime_seconds": 900, "max_runs": 1, "max_retries": 0,
            "idempotency_key": f"desktop-role:{lane}:{role}:{key}",
            "metadata": {"role": role, "triggered_by": ACTOR, "quiet_exit": True}}, timeout=WRITE_TIMEOUT_S)
        card = result.get("card") or {}
        card_id = card.get("id")
        if not card_id:
            raise RuntimeError("CP did not acknowledge role card")
    bridge.invalidate_cache(lane)
    return {"ok": True, "card_id": card_id, "session_id": card.get("worker_session_id")}


def _text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def normalize_logs(messages, limit):
    entries = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        at = msg.get("created_at")
        meta = msg.get("metadata") or {}
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            fn = call.get("function") or call
            name = str(fn.get("name") or "tool")
            kind = "mutation" if any(s in name for s in ("kanban_", "lane", "card", "inbox_post")) else "tool"
            if "complete" in name:
                kind = "done"
            entries.append({"at": at, "kind": kind, "text": f"{name}: {_text(fn.get('arguments', ''))}"})
        content = msg.get("content")
        if content:
            kind = None
            if msg.get("role") == "tool":
                kind = "done" if "complete" in str(msg.get("tool_name")) else "tool"
            elif msg.get("channel") in {"analysis", "reasoning", "summary"} or meta.get("reasoning_summary"):
                kind = "thought"
            elif msg.get("role") == "assistant":
                kind = "done" if msg.get("finish_reason") == "stop" else "thought"
            if kind:
                entries.append({"at": at, "kind": kind, "text": _text(content)})
    return entries[-limit:]


def role_logs(bridge, home, lane, role, session_id=None, limit=80):
    cfg, path = _connection(bridge, home, lane)
    if role not in LOG_ROLES:
        raise ValueError("invalid log role")
    _integer(limit, "limit", 1, 100)
    result = bridge._cp_request(*cfg, "GET", path + "/role-runs",
                                params={"role": "all" if role == "probes" else role, "limit": 100})
    runs = result.get("runs") or []
    if role == "probes":
        runs = [r for r in runs if r.get("role") == role]
    # Prevent an unrelated session from being exposed through a lane/role link.
    if session_id and not any(r.get("session_id") == session_id for r in runs):
        raise KeyError("session is not in this lane's role runs")
    sid = session_id or (runs[0].get("session_id") if runs else None)
    entries = []
    if sid:
        response = bridge._cp_request(*cfg, "GET", f"/v1/sessions/{quote(sid, safe='')}/messages",
                                      params={"channel": "all", "order": "latest", "limit": limit})
        entries = normalize_logs(response.get("messages") or [], limit)
    return {"ok": True, "runs": runs, "session_id": sid, "entries": entries}


_FIX_MAIN_TITLE_RE = re.compile(
    r"(?:\[repopt:saturate:fix_main\]|\bfix[-_ ]main\b|\bfix\s*\(\s*main\s*\)|\brepair[-_ ]main\b|\brestore\s+green\s+main\b|\bgreen\s+main\b)",
    re.IGNORECASE,
)
_RED_MAIN_REASON_PREFIX_RE = re.compile(r"^red_main_cap\s*[:=]?\s*", re.IGNORECASE)
_RESTORE_CAP_TAG_RE = re.compile(r"\s*\[restore_cap=(\d+)\]\s*", re.IGNORECASE)


def _is_fix_main_card(card: dict[str, Any]) -> bool:
    if not isinstance(card, dict):
        return False
    role = str(card.get("role") or card.get("tier") or "").strip().lower()
    if role in {"fix_main", "fix-main"}:
        return True
    meta = card.get("metadata") if isinstance(card.get("metadata"), dict) else {}
    if meta.get("fix_main") or str(meta.get("role") or meta.get("tier") or "").strip().lower() in {"fix_main", "fix-main"}:
        return True
    title = str(card.get("title") or "").strip()
    return bool(title and _FIX_MAIN_TITLE_RE.search(title))


def _project_fix_main_card(card: dict[str, Any]) -> dict[str, Any]:
    lease = card.get("lease") if isinstance(card.get("lease"), dict) else {}
    wip = card.get("wip") if isinstance(card.get("wip"), dict) else {}
    pr = card.get("pr") if isinstance(card.get("pr"), dict) else None
    ask = card.get("ask") if isinstance(card.get("ask"), dict) else None
    raw_status = str(card.get("status") or card.get("state") or card.get("group") or "").strip().lower()
    if raw_status in {"in_progress", "claimed"}:
        status = "running"
    elif raw_status in {"running", "ready", "blocked", "scheduled"}:
        status = raw_status
    elif lease.get("owner"):
        status = "running"
    else:
        status = "ready"

    progress = str(card.get("info") or "").strip() or None
    if not progress and ask:
        progress = str(ask.get("summary") or ask.get("question") or ask.get("prompt") or "Waiting on operator").strip() or None
    if not progress and pr:
        pr_num = pr.get("number")
        pr_checks = str(pr.get("checks") or pr.get("state") or "").strip()
        if pr_num is not None:
            progress = f"PR #{pr_num}" + (f" ({pr_checks})" if pr_checks else "")

    runs_val = card.get("runs")
    if runs_val is None:
        runs_val = card.get("run_count")
    try:
        runs_int = int(runs_val) if runs_val is not None else 0
    except (TypeError, ValueError):
        runs_int = 0
    try:
        consec_fail = int(card.get("consecutive_failures") or 0)
    except (TypeError, ValueError):
        consec_fail = 0

    return {
        "card_id": str(card.get("card_id") or card.get("id") or "").strip(),
        "title": str(card.get("title") or "").strip(),
        "status": status,
        "phase": str(card.get("phase") or "").strip() or None,
        "worker": str(lease.get("owner") or card.get("worker_id") or "").strip() or None,
        "lease_health": str(lease.get("health") or "").strip() or None,
        "last_heartbeat_at": lease.get("last_heartbeat_at") or None,
        "started_at": card.get("claimed_at") or card.get("phase_since") or card.get("created_at") or None,
        "runs": max(0, runs_int),
        "consecutive_failures": max(0, consec_fail),
        "high_pressure": bool(card.get("high_pressure")),
        "pr": pr,
        "wip_branch": str(wip.get("branch") or "").strip() or None,
        "working_session_id": str(card.get("working_session_id") or "").strip() or None,
        "progress": progress,
    }


def build_main_incident(
    view: dict[str, Any],
    lane: dict[str, Any],
    wm_entry: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Build a structured red-main incident summary: why broken, since when, who is fixing it, and progress."""
    wm = wm_entry if isinstance(wm_entry, dict) else (
        ((view.get("loop") or {}).get("health") or {}).get("watch_main")
        if isinstance(view.get("loop"), dict) else None
    )
    wm = wm if isinstance(wm, dict) else {}
    header = view.get("header") if isinstance(view.get("header"), dict) else {}
    conc = header.get("concurrency") if isinstance(header.get("concurrency"), dict) else {}
    header_main = header.get("main") if isinstance(header.get("main"), dict) else {}

    main_state = str(
        wm.get("main_state") or header_main.get("state") or ""
    ).strip().lower()
    reason = str(
        lane.get("max_concurrent_runs_reason") or conc.get("reason") or ""
    ).strip()
    set_by = str(
        lane.get("max_concurrent_runs_set_by") or conc.get("set_by") or ""
    ).strip()
    is_red = main_state == "red" or "red_main_cap" in reason.lower()
    if not is_red:
        return None

    trigger_reason = _RESTORE_CAP_TAG_RE.sub(" ", _RED_MAIN_REASON_PREFIX_RE.sub("", reason)).strip(" :-") or None
    raw_sha = str(wm.get("sha") or header_main.get("sha") or "").strip()
    short_sha = raw_sha[:8] if raw_sha else None

    # Collect fix-main cards from active + working_soon + queue buckets (next_up, parked.rows,
    # waiting, gated) without N+1 CP calls so scheduled/waiting-on-CI fixers never vanish between runs.
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    queue = view.get("queue") if isinstance(view.get("queue"), dict) else {}
    parked = queue.get("parked") if isinstance(queue.get("parked"), dict) else {}
    parked_rows = parked.get("rows") if isinstance(parked.get("rows"), list) else []
    bucket_sources: list[tuple[Optional[str], list[Any]]] = [
        (None, list(view.get("active") or [])),
        (None, list(view.get("working_soon") or [])),
        ("ready", list(queue.get("next_up") or [])),
        ("scheduled", list(parked_rows)),
        ("blocked", list(queue.get("waiting") or [])),
        ("blocked", list(queue.get("gated") or [])),
    ]
    for default_status, rows in bucket_sources:
        for row in rows:
            if not isinstance(row, dict) or not _is_fix_main_card(row):
                continue
            cid = str(row.get("card_id") or row.get("id") or "").strip()
            if cid and cid in seen_ids:
                continue
            if cid:
                seen_ids.add(cid)
            if default_status and not (row.get("status") or row.get("state") or row.get("group")):
                row = {**row, "status": default_status}
            candidates.append(_project_fix_main_card(row))

    status_rank = {"running": 0, "scheduled": 1, "blocked": 2, "ready": 3}
    candidates.sort(key=lambda c: (status_rank.get(c["status"], 4), -c["runs"], c["card_id"]))

    primary = candidates[0] if candidates else None
    if primary is None:
        fix_state = "unassigned"
    elif primary["status"] == "running":
        fix_state = "fixing"
    elif primary["status"] == "scheduled":
        fix_state = "waiting"
    elif primary["status"] == "blocked":
        fix_state = "blocked"
    else:
        fix_state = "queued"

    broken_since = wm.get("red_since") or None
    if not broken_since and ("red_main_cap" in reason.lower() or set_by == "repopt:watch-main"):
        broken_since = lane.get("max_concurrent_runs_set_at") or None
    if not broken_since and primary:
        broken_since = primary.get("started_at")

    restore_match = _RESTORE_CAP_TAG_RE.search(reason)
    restore_cap = int(restore_match.group(1)) if restore_match else conc.get("restore_cap")
    return {
        "broken": True,
        "main_state": "red",
        "broken_since": broken_since,
        "trigger_reason": trigger_reason,
        "sha": short_sha,
        "cap": lane.get("max_concurrent_runs") if lane.get("max_concurrent_runs") is not None else conc.get("max"),
        "restore_cap": restore_cap,
        "fix_state": fix_state,
        "primary_fixer": primary,
        "fixers": candidates,
        "queued_count": sum(1 for c in candidates[1:] if c["status"] in {"ready", "scheduled"}) if primary else 0,
    }


def _is_actively_running_row(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    raw_st = str(row.get("status") or row.get("st") or "").strip().lower()
    if raw_st and raw_st not in {"running", "in_progress"}:
        return False
    grp = str(row.get("group") or "").strip().lower()
    if grp:
        return grp == "running"
    if raw_st:
        return True
    lease = row.get("lease") if isinstance(row.get("lease"), dict) else {}
    return bool(
        row.get("current_run_id")
        or lease.get("owner")
        or lease.get("worker_id")
        or row.get("worker")
        or row.get("wk")
        or row.get("claimed_at")
    )


def enrich_view(view, lane, wm_entry=None):
    """Project existing unified-view and lane signals, without N+1 CP reads."""
    state = lane.get("guardian_state") or {}
    view.setdefault("role_timeline", [])
    view["active_meta_ops"] = [r for r in state.get("active_meta_ops", [])
                               if r.get("role") in {"accelerate", "retro"}]
    waiting = list(view.get("waiting_on_you") or [])
    seen = {str(r.get("card_id") or r.get("proposal_id") or r.get("id")) for r in waiting}
    for row in [*(view.get("asks") or []), *(lane.get("asks") or []), *(view.get("pending_idea_approvals") or [])]:
        key = str(row.get("card_id") or row.get("proposal_id") or row.get("id"))
        if key not in seen:
            waiting.append(row)
            seen.add(key)
    view["waiting_on_you"] = waiting
    view["working_now"] = [r for r in view.get("active", []) if _is_actively_running_row(r)]
    view.setdefault("working_soon", (view.get("queue") or {}).get("next_up", []))
    measured = [r.get("tok_per_min") for r in view["role_timeline"] if isinstance(r.get("tok_per_min"), (int, float))]
    view["live_tokens_per_min"] = sum(measured) if measured else None
    view["throttle_attribution"] = {k: lane.get("max_concurrent_runs_" + k) for k in ("set_by", "set_at", "reason", "expires_at")}
    view["approval_overrides"] = lane.get("approval_overrides") or {}
    if isinstance(wm_entry, dict) and wm_entry.get("main_state"):
        header = view.get("header")
        if isinstance(header, dict):
            header_main = header.get("main")
            if not isinstance(header_main, dict) or str(header_main.get("state") or "").lower() in {"", "unknown"}:
                header["main"] = {**(header_main if isinstance(header_main, dict) else {}), "state": wm_entry.get("main_state")}
                if wm_entry.get("sha"):
                    header["main"]["sha"] = str(wm_entry["sha"])[:8]
    view["main_incident"] = build_main_incident(view, lane, wm_entry=wm_entry)
    return view


def ensure_lane_session(bridge, home, lane, payload=None):
    """Resolve CP's canonical lane binding; never create or infer a chat here.

    The compatibility POST endpoint is read-only. CP owns lane/session creation;
    legacy title/repo_path payloads intentionally cannot influence routing.
    """
    cfg, _ = _connection(bridge, home, lane)
    lane_key = lane.strip()
    response = bridge._cp_request(*cfg, "GET", "/v1/lanes")
    lanes = response.get("lanes") if isinstance(response, dict) else None
    row = next((row for row in lanes
                if isinstance(row, dict) and row.get("name") == lane_key), None) if isinstance(lanes, list) else None
    if row is None:
        raise KeyError(f"Lane {lane_key} not found")
    sid = row.get("session_id")
    if not isinstance(sid, str) or not sid.strip():
        raise RuntimeError(f"Lane {lane_key} has no canonical chat session")
    contract = bridge.lane_contract_status(home, lane_key)
    return {"ok": True, "created": False, "session_id": sid,
            "contract": contract, "context": bridge.lane_contract_context(lane_key, contract)}
