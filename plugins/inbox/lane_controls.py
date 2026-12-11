"""Thin Three-Column lane controls; CP remains authoritative.

CP commits first, then the locked cron update. Either failure is an error;
retrying the same desired frequency reconciles cron (not a distributed commit).
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

ACTOR = "operator:desktop"
WRITE_TIMEOUT_S = 20.0
FREQUENCIES = {"off": None, "low": 120, "med": 60, "high": 30}
DIALS = {"build", "accelerate", "retro_hygiene", "judge", "discover"}
PRESETS = {"balanced", "blitz_build", "harden_simplify", "explore_ideate", "custom"}
ROLES = {"accelerate", "scout", "retro", "probes"}
LOG_ROLES = ROLES | {"critic", "promoter", "builder", "judge", "vetter", "all"}
# Sanity bound only (typo guard), not a policy ceiling: unlimited = null cap.
MAX_LANE_CAP = 100_000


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


def _write(bridge, cfg, path, body, *, lane: str | None = None):
    # CP owns validation, revision fencing and effective policy calculation.
    # Lanes are uncapped: this compatibility adapter may clear, never set, a cap.
    if body.get("max_concurrent_runs") is not None:
        raise ValueError("lanes are uncapped; use pause/resume instead")
    changes = {}
    policy = body.get("role_policy") or {}
    if "preset" in policy:
        changes["roles.preset"] = policy["preset"]
    for key, value in policy.get("dials", {}).items():
        changes[f"roles.dials.{key}"] = value
    for key, value in (body.get("approval_overrides") or {}).items():
        changes[f"approvals.{key}"] = value
    if body.get("clear_max_concurrent_runs"):
        changes.update({"throttle.mode": "elastic", "throttle.cap": None})
    if not changes:
        raise ValueError("no supported lane policy changes")
    current = bridge._cp_request(*cfg, "GET", path + "/policy", timeout=WRITE_TIMEOUT_S)
    if not isinstance(current, dict) or type(current.get("revision")) is not int:
        raise RuntimeError("CP did not return lane policy revision")
    request = {"actor": body.get("actor", ACTOR),
               "reason": body.get("reason") or "desktop lane policy update",
               "changes": changes, "expected_revision": current["revision"]}
    if body.get("role_policy_ttl_seconds") is not None:
        request["ttl_seconds"] = body["role_policy_ttl_seconds"]
    result = bridge._cp_request(*cfg, "PATCH", path + "/policy",
                                body=request, timeout=WRITE_TIMEOUT_S)
    if not isinstance(result, dict) or not isinstance(result.get("policy"), dict):
        raise RuntimeError("CP did not acknowledge lane policy update")
    # Preserve the existing Desktop response shape using an authoritative read.
    rows = bridge._cp_request(*cfg, "GET", "/v1/lanes", timeout=WRITE_TIMEOUT_S).get("lanes") or []
    row = next((row for row in rows if row.get("name") == lane), None)
    if not isinstance(row, dict):
        raise RuntimeError("CP updated policy but lane readback failed")
    return {**result, "lane": row}


def role_frequency(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    body: dict[str, Any] = {"actor": ACTOR}
    policy = {}
    if "preset" in payload:
        if not isinstance(payload["preset"], str) or payload["preset"] not in PRESETS:
            raise ValueError("invalid preset")
        policy["preset"] = payload["preset"]
    if "dials" in payload:
        raw = payload["dials"]
        if not isinstance(raw, dict) or not raw or any(k not in DIALS or not isinstance(v, str) or v not in FREQUENCIES for k, v in raw.items()):
            raise ValueError("invalid role frequency dials")
        policy["dials"] = dict(raw)
    # Canonical independent approval overrides; never bury these in role_policy.
    if "approval_overrides" in payload:
        overrides = payload["approval_overrides"]
        if not isinstance(overrides, dict) or any(k not in {"critic_promoter", "vetter"} for k in overrides):
            raise ValueError("invalid approval override roles")
        for entry in overrides.values():
            if entry is None:
                continue
            if not isinstance(entry, dict) or set(entry) - {"limit_usd", "ttl_seconds"}:
                raise ValueError("invalid approval override")
            limit = entry.get("limit_usd")
            if limit != "ask_all" and (type(limit) is not int or limit not in {5, 15, 30}):
                raise ValueError("limit_usd must be ask_all, 5, 15, or 30")
            if entry.get("ttl_seconds") is not None:
                _integer(entry["ttl_seconds"], "ttl_seconds", 1, 31536000)
        body["approval_overrides"] = overrides
    sync = "preset" in policy or "accelerate" in policy.get("dials", {})
    if policy:
        if "preset" not in policy:
            lanes = bridge._cp_request(*cfg, "GET", "/v1/lanes").get("lanes") or []
            current = next((row for row in lanes if row.get("name") == lane), None)
            existing = (current.get("effective_role_policy") or current.get("role_policy") or {}) if isinstance(current, dict) else {}
            policy = {"preset": "custom", "dials": {**(existing.get("dials") or {}), **policy["dials"]}}
        body["role_policy"] = policy
        if payload.get("ttl_seconds") is not None:
            body["role_policy_ttl_seconds"] = _integer(payload["ttl_seconds"], "ttl_seconds", 1, 31536000)
    if len(body) == 1:
        raise ValueError("preset, dials or approval_overrides is required")
    jobs = job = None
    if sync:
        from cron import jobs
        with jobs.use_cron_store(home):
            job = jobs.resolve_job_ref(f"repo-manager-{lane}")
        if job is None:
            raise FileNotFoundError(f"repo-manager-{lane} cron job not found")
    try:
        result = _write(bridge, cfg, path, body, lane=lane)
        if sync:
            assert jobs is not None and job is not None
            ln = result["lane"]
            effective = ln.get("effective_role_policy") or ln.get("role_policy") or {}
            level = (effective.get("dials") or {}).get("accelerate")
            if level not in FREQUENCIES:
                raise RuntimeError("CP response missing effective accelerate frequency; retry to reconcile cron")
            updates = {"enabled": level != "off", "state": "paused" if level == "off" else "scheduled",
                       "attach_to_session": False, "deliver": "local", "failure_deliver": "local"}
            if level != "off":
                updates["schedule"] = {"kind": "interval", "minutes": FREQUENCIES[level]}
            with jobs.use_cron_store(home):
                updated = jobs.update_job(job["id"], updates)
                actual = jobs.get_job(job["id"])
            if updated is None or actual is None or any(actual.get(k) != v for k, v in updates.items()):
                raise RuntimeError("cron frequency sync failed; CP saved, retry to reconcile")
            result["cron"] = {"id": actual["id"], **updates}
        return {"ok": True, **result}
    finally:
        bridge.invalidate_cache(lane)


def throttle(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    mode = payload.get("mode")
    if not isinstance(mode, str) or mode not in {"elastic", "pinned", "burst", "paused", "override_ci_guard"}:
        raise ValueError("invalid throttle mode")
    ttl = payload.get("ttl_seconds")
    if ttl is not None and (type(ttl) is not int or ttl not in {7200, 21600, 86400}):
        raise ValueError("ttl_seconds must be 7200, 21600, 86400 or null")
    cap = payload.get("max_concurrent_runs")
    if mode == "elastic":
        if cap is not None or ttl is not None:
            raise ValueError("elastic requires a null cap and TTL")
    else:
        # No artificial ceiling: lanes are unlimited (null cap) by default and an
        # explicit limit may be any non-negative integer.
        cap = 0 if mode == "paused" else _integer(cap, "max_concurrent_runs", 0, MAX_LANE_CAP)
        if mode == "burst" and ttl is None:
            raise ValueError("burst requires a TTL")
    # target_share_pct (Target Fleet Pool Share) was removed from the UI; older
    # clients may still send it, so it is ignored rather than rejected.
    body: dict[str, Any] = {"actor": ACTOR}
    if mode == "elastic":
        body.update(clear_max_concurrent_runs=True, reason="desktop elastic")
    else:
        # watch-main honors the existing human pin marker. CP TTL
        # expires the cap to elastic; it does not restore a previous ceiling.
        body.update(max_concurrent_runs=cap,
                    reason=f"no-throttle pin-red: desktop {mode}",
                    max_concurrent_runs_ttl_seconds=ttl)
    try:
        return {"ok": True, "mode": mode, **_write(bridge, cfg, path, body, lane=lane)}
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
    return {"ok": True, "created": False, "session_id": sid}
