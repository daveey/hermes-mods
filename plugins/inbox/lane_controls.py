"""Thin Three-Column lane controls; CP remains authoritative.

CP commits first, then the locked cron update. Either failure is an error;
retrying the same desired frequency reconciles cron (not a distributed commit).
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

ACTOR = "operator:desktop"
WRITE_TIMEOUT_S = 20.0
FREQUENCIES = {"off": None, "low": 120, "med": 60, "high": 30}
DIALS = {"build", "accelerate", "retro_hygiene", "judge", "discover"}
PRESETS = {"balanced", "blitz_build", "harden_simplify", "explore_ideate", "custom"}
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


def _write(bridge, cfg, path, body):
    result = bridge._cp_request(*cfg, "PUT", path, body=body, timeout=WRITE_TIMEOUT_S)
    if not isinstance(result, dict) or not isinstance(result.get("lane"), dict):
        raise RuntimeError("CP did not acknowledge lane update")
    return result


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
            if current is None:
                raise KeyError(f"unknown lane: {lane}")
            existing = current.get("effective_role_policy") or current.get("role_policy") or {}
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
        result = _write(bridge, cfg, path, body)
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
        cap = 0 if mode == "paused" else _integer(cap, "max_concurrent_runs", 0, 32)
        if mode == "burst" and ttl is None:
            raise ValueError("burst requires a TTL")
    body: dict[str, Any] = {"actor": ACTOR}
    if "target_share_pct" in payload:
        body["target_share_pct"] = _integer(payload["target_share_pct"], "target_share_pct", 5, 60)
    if mode == "elastic":
        body.update(clear_max_concurrent_runs=True, reason="desktop elastic")
    else:
        # watch-main and saturate share the existing human pin marker. CP TTL
        # expires the cap to elastic; it does not restore a previous ceiling.
        body.update(max_concurrent_runs=cap,
                    reason=f"no-throttle pin-red: desktop {mode}",
                    max_concurrent_runs_ttl_seconds=ttl)
    try:
        return {"ok": True, "mode": mode, **_write(bridge, cfg, path, body)}
    finally:
        bridge.invalidate_cache(lane)


def trigger_role(bridge, home, lane, payload):
    cfg, path = _connection(bridge, home, lane)
    role = payload.get("role")
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError("role must be accelerate, scout, retro or probes")
    if role in {"accelerate", "retro"}:
        result = bridge._cp_request(*cfg, "POST", path + "/guardian/trigger",
                                    body={"actor": ACTOR, "kind": role}, timeout=WRITE_TIMEOUT_S)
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


def enrich_view(view, lane):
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
    view["working_now"] = [r for r in view.get("active", []) if r.get("group") != "needs_you"]
    view.setdefault("working_soon", (view.get("queue") or {}).get("next_up", []))
    measured = [r.get("tok_per_min") for r in view["role_timeline"] if isinstance(r.get("tok_per_min"), (int, float))]
    view["live_tokens_per_min"] = sum(measured) if measured else None
    view["throttle_attribution"] = {k: lane.get("max_concurrent_runs_" + k) for k in ("set_by", "set_at", "reason", "expires_at")}
    view["approval_overrides"] = lane.get("approval_overrides") or {}
    return view
