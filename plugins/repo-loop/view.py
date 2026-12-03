"""RepoLoopView v1: one server-computed view model of a lane's loop (pure; no I/O).

Inputs are the control-plane reads the API layer already did (lane row, situational slug, the lane card list,
lane dependency edges, lane asks, workers) plus the loop registry entry. Every number on the page comes from here;
the Desktop renders it and never counts rows itself.

Active ("being worked on") = everything between claim and merge: a live run, an open PR/CI or merge-queue wait, a
card in review, or a blocked card waiting on a human or on its manager. Everything else is Queue.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

VERSION = 1
TERMINAL = frozenset({"done", "archived", "cancelled"})
HUMAN_BLOCK_KINDS = frozenset({"human", "needs_input"})
MANAGER_BLOCK_KINDS = frozenset({"owning_session", "orchestrator", "assignment"})
PR_WAIT_KINDS = frozenset({"github_pr_checks", "ci"})
TIMER_WAIT_KINDS = frozenset({"clock", "timer"})
STARTING_S = 60
REPORTED_PHASE_FRESH_S = 600
REPORTED_PHASES = frozenset({"starting", "implementing", "testing", "judging", "pr_open", "merge_queue"})
PARKED_ROWS = 50
MAX_TREE_DEPTH = 3
GROUP_ORDER = ("needs_you", "manager", "running", "pr_ci", "merge_queue")


def parse_ts(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _meta(card: Mapping[str, Any]) -> dict:
    m = card.get("metadata")
    return m if isinstance(m, dict) else {}


def _open_waits(card: Mapping[str, Any]) -> list[dict]:
    return [w for w in (card.get("waits") or []) if isinstance(w, dict) and (w.get("state") or "waiting") == "waiting"]


def _active_holds(card: Mapping[str, Any]) -> list[dict]:
    return [h for h in (card.get("holds") or []) if isinstance(h, dict) and (h.get("state") or "active") == "active"]


def _tier(card: Mapping[str, Any]) -> Optional[str]:
    m = _meta(card)
    src = m.get("source")
    if isinstance(src, str) and src:
        return src
    ctx = m.get("context")
    if isinstance(ctx, dict) and ctx.get("tier") == "T1":
        return "T1"
    return None


def _subsystem(card: Mapping[str, Any]) -> Optional[str]:
    v = _meta(card).get("subsystem")
    return v if isinstance(v, str) and v else None


def _pr_from(card: Mapping[str, Any], waits: list[dict]) -> Optional[dict]:
    for w in waits:
        if w.get("pr_number"):
            repo = w.get("repo")
            num = int(w["pr_number"])
            return {"number": num, "repo": repo,
                    "url": f"https://github.com/{repo}/pull/{num}" if repo else None,
                    "checks": None, "mq_position": None}
    num = _meta(card).get("pr_number")
    if isinstance(num, int) or (isinstance(num, str) and num.isdigit()):
        return {"number": int(num), "repo": None, "url": None, "checks": None, "mq_position": None}
    return None


def lease_health(card: Mapping[str, Any], now: float) -> Optional[str]:
    """ok < 35 s since heartbeat, late < 60 s, expiring < 90 s or lease near expiry, lost once the lease expired."""
    if not card.get("current_run_id"):
        return None
    exp = parse_ts(card.get("lease_expires_at"))
    if exp is not None and exp < now:
        return "lost"
    hb = parse_ts(card.get("last_heartbeat_at")) or parse_ts(card.get("current_run_started_at"))
    if hb is None:
        return "late"
    age = now - hb
    if age < 35:
        return "ok"
    if age < 60:
        return "late"
    return "expiring"


def classify(card: Mapping[str, Any], *, has_open_ask: bool, now: float) -> tuple[Optional[str], Optional[str], str]:
    """Return ``(group, phase, phase_source)``; group None means the card belongs to the Queue."""
    status = card.get("status")
    holds = _active_holds(card)
    waits = _open_waits(card)
    bk = card.get("block_kind")
    human_hold = any(h.get("clear_authority") == "human" for h in holds)
    owner_hold = any(h.get("clear_authority") == "owning_session" for h in holds)
    if status in TERMINAL:
        return None, None, "derived"
    if human_hold or (status == "blocked" and (has_open_ask or (bk in HUMAN_BLOCK_KINDS and not owner_hold))):
        return "needs_you", "blocked", "derived"
    if owner_hold or (status == "blocked" and bk in MANAGER_BLOCK_KINDS):
        return "manager", "blocked", "derived"
    if card.get("current_run_id") or status == "running":
        meta = _meta(card)
        reported = card.get("current_run_phase")
        if isinstance(reported, dict):
            at = parse_ts(reported.get("at"))
            val = reported.get("value")
            if val in REPORTED_PHASES and at is not None and now - at <= REPORTED_PHASE_FRESH_S:
                return "running", val, "reported"
        if meta.get("role") == "judge" or meta.get("blind_first"):
            return "running", "judging", "derived"
        started = parse_ts(card.get("current_run_started_at"))
        hb = parse_ts(card.get("last_heartbeat_at"))
        if started is not None and now - started < STARTING_S and (hb is None or hb <= started):
            return "running", "starting", "derived"
        return "running", "working", "derived"
    if any(w.get("kind") == "merge_queue" for w in waits):
        return "merge_queue", "merge_queue", "derived"
    if any(w.get("kind") in PR_WAIT_KINDS for w in waits):
        return "pr_ci", "pr_open", "derived"
    if status == "review":
        return "pr_ci", "review", "derived"
    if status in ("scheduled", "blocked") and _meta(card).get("pr_number") and not waits:
        return "pr_ci", "pr_open", "derived"
    return None, None, "derived"


def _ask_view(ask: Mapping[str, Any]) -> dict:
    return {
        "id": ask.get("id"),
        "revision": ask.get("revision"),
        "request_id": ask.get("request_id"),
        "ask_kind": ask.get("ask_kind"),
        "interaction": ask.get("interaction"),
        "question": ask.get("question") or ask.get("title"),
        "choices": [{"id": c.get("id"), "label": c.get("label")} for c in (ask.get("choices") or [])
                    if isinstance(c, dict)],
        "recommended_choice_id": ask.get("recommended_choice_id"),
        "recommendation_reason": ask.get("recommendation_reason"),
        "brief": {k: ask.get(k) for k in ("situation", "tried", "why_human", "if_skipped", "unblock_effect")},
    }


def _info(card: Mapping[str, Any]) -> Optional[str]:
    m = _meta(card)
    for v in (card.get("blocking_question"), card.get("last_error"), m.get("schedule_reason"), m.get("woken_reason")):
        if isinstance(v, str) and v.strip():
            return v.strip()[:400]
    return None


def _active_row(card: Mapping[str, Any], group: str, phase: str, source: str, *, ask: Optional[Mapping[str, Any]],
                high_pressure: set[str], now: float) -> dict:
    waits = _open_waits(card)
    started = parse_ts(card.get("current_run_started_at"))
    since = started if group == "running" else (parse_ts(card.get("blocked_at")) or parse_ts(card.get("updated_at")))
    reported = card.get("current_run_phase")
    if source == "reported" and isinstance(reported, dict):
        since = parse_ts(reported.get("at")) or since
    branch = card.get("branch_name") or (f"wip/{card['id']}" if card.get("current_run_id") else None)
    return {
        "card_id": card["id"],
        "title": card.get("title"),
        "group": group,
        "phase": phase,
        "phase_source": source,
        "phase_since": iso(since),
        "claimed_at": iso(started),
        "status": card.get("status"),
        "subsystem": _subsystem(card),
        "tier": _tier(card),
        "lease": ({
            "owner": card.get("lease_owner"),
            "last_heartbeat_at": card.get("last_heartbeat_at"),
            "expires_at": card.get("lease_expires_at"),
            "health": lease_health(card, now),
            "max_runtime_s": card.get("max_runtime_seconds"),
        } if card.get("current_run_id") else None),
        "runs": int(card.get("run_count") or 0),
        "high_pressure": card["id"] in high_pressure,
        "consecutive_failures": int(card.get("consecutive_failures") or 0),
        "pr": _pr_from(card, waits),
        "wip": {"branch": branch} if branch else None,
        "working_session_id": card.get("worker_session_id"),
        "owning_session_id": card.get("owning_session_id"),
        "ask": _ask_view(ask) if ask else None,
        "info": _info(card),
        "actions": list(card.get("available_actions") or []),
        "version": card.get("version"),
    }


def _queue_row(card: Mapping[str, Any], now: float, wait_for: Optional[dict] = None) -> dict:
    created = parse_ts(card.get("created_at"))
    return {
        "card_id": card["id"],
        "title": card.get("title"),
        "status": card.get("status"),
        "priority": int(card.get("priority") or 0),
        "subsystem": _subsystem(card),
        "tier": _tier(card),
        "age_s": int(now - created) if created is not None else None,
        "wait_for": wait_for,
        "actions": list(card.get("available_actions") or []),
        "version": card.get("version"),
    }


def _free_worker_slots(workers: Optional[Iterable[Mapping[str, Any]]]) -> Optional[int]:
    if workers is None:
        return None
    free = 0
    for w in workers:
        if w.get("status") != "online" or w.get("draining"):
            continue
        try:
            free += max(0, int(w.get("max_slots") or 0) - int(w.get("active_slots") or 0))
        except (TypeError, ValueError):
            continue
    return free


def _online_capabilities(workers: Optional[Iterable[Mapping[str, Any]]]) -> Optional[list[set[str]]]:
    if workers is None:
        return None
    return [set(w.get("capabilities") or []) for w in workers if w.get("status") == "online" and not w.get("draining")]


def limiter(*, lane: Mapping[str, Any], ready: int, running: int, free_slots: Optional[int]) -> dict:
    """Why ready work is not running, in the order a dispatcher would refuse it."""
    max_conc = lane.get("max_concurrent_runs")
    if ready <= 0:
        return {"kind": "none", "text": "nothing dispatchable"}
    if lane.get("paused"):
        return {"kind": "paused", "text": "lane paused"}
    if lane.get("capped"):
        return {"kind": "daily_cap", "text": "daily card cap reached (resets 00:00 UTC)"}
    if max_conc is not None and running >= int(max_conc):
        return {"kind": "concurrency", "text": f"at max concurrency ({running}/{max_conc})"}
    if free_slots == 0:
        return {"kind": "fleet_full", "text": "fleet full (0 free workers)"}
    if free_slots is None:
        return {"kind": "unknown", "text": "worker capacity unknown"}
    share = lane.get("target_share_pct")
    return {"kind": "lane_gate", "text": f"waiting for admission to lane (target share {share}%)"
            if share is not None else "waiting for admission to lane"}


def _parked_reason(card: Mapping[str, Any]) -> str:
    waits = _open_waits(card)
    if any(w.get("probe_name") or (w.get("kind") == "named_probe") for w in waits) or _meta(card).get("wake_check"):
        return "wake_check"
    if waits and all(w.get("kind") in TIMER_WAIT_KINDS for w in waits):
        return "timer"
    if waits:
        return "external_watch"
    return "timer"


def _next_wake(card: Mapping[str, Any]) -> Optional[float]:
    cands = [parse_ts(_meta(card).get("scheduled_until"))]
    cands += [parse_ts(w.get("wake_deadline_at")) for w in _open_waits(card)]
    vals = [c for c in cands if c is not None]
    return min(vals) if vals else None


def _waiting_rows(waiting: list[Mapping[str, Any]], by_id: Mapping[str, Mapping[str, Any]],
                  edges: Optional[list[Mapping[str, Any]]], section_of: Mapping[str, str], now: float) -> list[dict]:
    """Dependency tree: each waiting card appears once, nested under one unmet prerequisite (running first)."""
    if edges is None:
        rows = []
        for c in sorted(waiting, key=lambda c: (-int(c.get("priority") or 0), str(c.get("created_at") or ""), c["id"])):
            n = int(c.get("unmet_dependencies") or 0)
            rows.append({**_queue_row(c, now, {"kind": "dependency", "text": f"Waits on {n} card(s)"}),
                         "parent": None, "depth": 0, "prereq": None, "prereq_state": None, "unmet": n})
        return rows
    unmet: dict[str, list[Mapping[str, Any]]] = {}
    for e in edges:
        if e.get("met"):
            continue
        unmet.setdefault(str(e["dependent_id"]), []).append(e)
    waiting_ids = {c["id"] for c in waiting}

    def prereq_rank(e: Mapping[str, Any]) -> tuple:
        return (0 if e.get("prereq_status") == "running" else 1, str(e.get("prereq_id")))

    parent_of: dict[str, Optional[str]] = {}
    chosen: dict[str, Optional[Mapping[str, Any]]] = {}
    for c in waiting:
        es = sorted(unmet.get(c["id"], []), key=prereq_rank)
        chosen[c["id"]] = es[0] if es else None
        p = str(es[0]["prereq_id"]) if es else None
        parent_of[c["id"]] = p if p in waiting_ids else None

    def depth(cid: str) -> int:
        d, seen, cur = 0, {cid}, parent_of.get(cid)
        while cur is not None and cur not in seen:
            d += 1
            seen.add(cur)
            cur = parent_of.get(cur)
        if cur is not None:  # cycle: treat the card as a root
            return 0
        return d

    children: dict[Optional[str], list[str]] = {}
    for c in waiting:
        p = parent_of[c["id"]]
        if p is not None and depth(c["id"]) == 0:
            p = parent_of[c["id"]] = None
        children.setdefault(p, []).append(c["id"])
    order_key = {c["id"]: (-int(c.get("priority") or 0), str(c.get("created_at") or ""), c["id"]) for c in waiting}

    rows: list[dict] = []

    def emit(cid: str, d: int) -> None:
        c = by_id[cid]
        e = chosen[cid]
        es = unmet.get(cid, [])
        if e is not None:
            pid = str(e["prereq_id"])
            more = len(es) - 1
            label = f"Needs {pid} ({e.get('prereq_status')})" + (f" +{more} more" if more > 0 else "")
            prereq = {"card_id": pid, "title": e.get("prereq_title"), "status": e.get("prereq_status"),
                      "lane": e.get("prereq_lane"), "section": section_of.get(pid)}
            pstate = "running" if e.get("prereq_status") == "running" else "waiting"
        else:
            label, prereq, pstate = "Dependency state unknown", None, None
        rows.append({**_queue_row(c, now, {"kind": "dependency", "text": label}),
                     "parent": parent_of[cid], "depth": min(d, MAX_TREE_DEPTH), "prereq": prereq,
                     "prereq_state": pstate, "unmet": len(es)})
        for child in sorted(children.get(cid, []), key=order_key.__getitem__):
            emit(child, d + 1)

    for root in sorted(children.get(None, []), key=order_key.__getitem__):
        emit(root, 0)
    return rows


def build_view(
    lane_name: str,
    *,
    lane: Mapping[str, Any],
    slug: Optional[Mapping[str, Any]],
    cards: list[Mapping[str, Any]],
    cards_truncated: bool,
    edges: Optional[list[Mapping[str, Any]]],
    asks: Optional[list[Mapping[str, Any]]],
    workers: Optional[list[Mapping[str, Any]]],
    loop: Optional[Mapping[str, Any]],
    now: float,
    cursor: Optional[int] = None,
) -> dict:
    slug = slug or {}
    counts = dict(slug.get("counts") or {})
    high_pressure = {str(c.get("id")) for c in (slug.get("high_pressure_cards") or []) if isinstance(c, dict)}
    asks_by_card: dict[str, Mapping[str, Any]] = {}
    for a in asks or []:
        cid = a.get("card_id")
        if cid and cid not in asks_by_card:
            asks_by_card[str(cid)] = a
    by_id = {str(c["id"]): c for c in cards if c.get("id")}

    active: list[dict] = []
    rest: list[Mapping[str, Any]] = []
    for c in by_id.values():
        group, phase, source = classify(c, has_open_ask=c["id"] in asks_by_card, now=now)
        if group is None:
            rest.append(c)
        else:
            active.append(_active_row(c, group, phase or "working", source, ask=asks_by_card.get(c["id"]),
                                      high_pressure=high_pressure, now=now))
    gidx = {g: i for i, g in enumerate(GROUP_ORDER)}
    active.sort(key=lambda r: (gidx[r["group"]], 0 if r["tier"] == "T1" else 1,
                               r["phase_since"] or "", r["card_id"]))

    caps = _online_capabilities(workers)
    next_up_cards, gated, waiting, triage, parked = [], [], [], [], []
    for c in rest:
        st = c.get("status")
        unmet = int(c.get("unmet_dependencies") or 0)
        if st == "triage":
            triage.append(_queue_row(c, now))
        elif st == "scheduled":
            parked.append(c)
        elif unmet > 0 or c.get("block_kind") == "dependency":
            waiting.append(c)
        elif st == "ready":
            req = set(c.get("required_capabilities") or [])
            if lane.get("paused"):
                gated.append(_queue_row(c, now, {"kind": "lane_paused", "text": "Lane paused"}))
            elif lane.get("capped"):
                gated.append(_queue_row(c, now, {"kind": "daily_cap",
                                                 "text": "Daily cap reached (resets 00:00 UTC)"}))
            elif req and caps is not None and not any(req <= have for have in caps):
                gated.append(_queue_row(c, now, {"kind": "capability",
                                                 "text": "Needs capability: " + ", ".join(sorted(req))}))
            else:
                next_up_cards.append(c)
        elif st == "todo":
            gated.append(_queue_row(c, now, {"kind": "not_promoted", "text": "Todo · not promoted to ready"}))
        else:
            bk = c.get("block_kind") or st
            gated.append(_queue_row(c, now, {"kind": "blocked", "text": f"Blocked: {bk}"}))

    next_up_cards.sort(key=lambda c: (-int(c.get("priority") or 0), str(c.get("created_at") or ""), c["id"]))
    subsystems: dict[str, list[str]] = {}
    for c in next_up_cards:
        s = _subsystem(c)
        if s:
            subsystems.setdefault(s, []).append(c["id"])
    next_up = []
    for i, c in enumerate(next_up_cards, 1):
        row = _queue_row(c, now)
        s = _subsystem(c)
        row["position"] = i
        row["conflicts"] = [x for x in subsystems.get(s, []) if x != c["id"]] if s else []
        next_up.append(row)

    section_of: dict[str, str] = {r["card_id"]: "active" for r in active}
    section_of.update({r["card_id"]: "next_up" for r in next_up})
    section_of.update({r["card_id"]: "gated" for r in gated})
    section_of.update({r["card_id"]: "triage" for r in triage})
    section_of.update({c["id"]: "parked" for c in parked})
    section_of.update({c["id"]: "waiting" for c in waiting})
    waiting_rows = _waiting_rows(waiting, by_id, edges, section_of, now)

    by_reason: dict[str, int] = {}
    parked_rows = []
    for c in parked:
        reason = _parked_reason(c)
        by_reason[reason] = by_reason.get(reason, 0) + 1
        wake = _next_wake(c)
        parked_rows.append((wake if wake is not None else float("inf"), c["id"],
                            {**_queue_row(c, now, {"kind": reason, "text": _info(c) or reason}),
                             "reason": reason, "next_wake_at": iso(wake)}))
    parked_rows.sort(key=lambda t: (t[0], t[1]))
    wakes = [t[0] for t in parked_rows if t[0] != float("inf")]

    running = int(counts.get("running", sum(1 for r in active if r["group"] == "running")))
    # Dispatchable work only: a "ready" card with unmet dependencies is refused by admission and sits in Waiting.
    ready_n = len(next_up)
    lane_payload = dict(lane)
    free = _free_worker_slots(workers)
    group_counts = {g: sum(1 for r in active if r["group"] == g) for g in GROUP_ORDER}
    zoomed_in = list(slug.get("zoomed_in") or [])
    r4 = zoomed_in[-1] if zoomed_in else None
    r4_ratio = (round((r4.get("failed", 0) + r4.get("timed_out", 0)) / r4["total"], 3)
                if r4 and r4.get("total") else None)

    banners = []
    if lane_payload.get("paused"):
        banners.append({"level": "amber", "kind": "paused", "text": "Lane paused: no new workers are admitted."})
    if loop is not None and not (loop.get("pass") or {}).get("cron_job_id"):
        banners.append({"level": "amber", "kind": "no_cron", "text": "No manager passes scheduled."})
    if cards_truncated:
        banners.append({"level": "info", "kind": "truncated",
                        "text": "Showing the first cards only; counts are hub values."})
    if edges is None:
        banners.append({"level": "info", "kind": "no_dependency_edges",
                        "text": "Dependency tree unavailable; waiting cards shown flat."})

    return {
        "version": VERSION,
        "cursor": cursor,
        "generated_at": iso(now),
        "lane": lane_name,
        "source": {"cp": "live", "cp_age_s": 0, "github": "n/a", "github_age_s": None},
        "loop": dict(loop) if loop else None,
        "header": {
            "concurrency": {
                "running": running,
                "max": lane_payload.get("max_concurrent_runs"),
                "free_worker_slots": free,
                "pinned_until": lane_payload.get("max_concurrent_runs_pinned_until"),
                "set_by": lane_payload.get("max_concurrent_runs_set_by"),
                "limiter": limiter(lane=lane_payload, ready=ready_n, running=running, free_slots=free),
            },
            "merge_queue": {"state": "n/a"},
            "main": {"state": "unknown"},
            "outcomes": {"zoomed_out": list(slug.get("zoomed_out") or []), "zoomed_in": zoomed_in,
                         "r4_fail_timeout_ratio": r4_ratio},
            "probes": [],
            "pass": (loop or {}).get("pass"),
            "lane_paused": bool(lane_payload.get("paused")),
            "lane": {k: lane_payload.get(k) for k in ("target_share_pct", "daily_card_cap", "daily_cards_used",
                                                      "capped", "cap_resets_at", "max_concurrent_runs")},
            "counts": counts,
            "pipeline": {
                "intake": None,
                "proposed": None,
                "next_up": len(next_up),
                "running": running,
                "pr_ci": group_counts["pr_ci"],
                "merge_queue": group_counts["merge_queue"],
                "done_24h": None,
                "needs_you": group_counts["needs_you"],
                "parked": len(parked),
                "waiting": len(waiting),
            },
            "banners": banners,
        },
        "active": active,
        "queue": {
            "next_up": next_up,
            "gated": sorted(gated, key=lambda r: (-r["priority"], r["card_id"])),
            "waiting": waiting_rows,
            "triage": triage,
            "parked": {"count": len(parked), "by_reason": by_reason,
                       "next_wake_at": iso(min(wakes)) if wakes else None,
                       "rows": [t[2] for t in parked_rows[:PARKED_ROWS]]},
            "proposed_specs": [],
            "active_specs": [],
        },
        "intake": {"items": [], "stale_s": None},
        "counts_note": "counts are hub values; rows may be truncated",
    }
