"""Repoptimizer bridge: telemetry.

Loaded privately by repopt_bridge to preserve its per-instance namespace.
Cross-component names are resolved in that facade, including monkeypatches.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse

log = logging.getLogger("inbox.repopt_bridge")

_ROLE_POLICY_FIELDS: tuple[str, ...] = (
    "role_policy",
    "effective_role_policy",
    "role_policy_set_by",
    "role_policy_set_at",
    "role_policy_expires_at",
)

_GUARDIAN_FIELDS: tuple[str, ...] = (
    "guardian_mode",
    "guardian_mode_set_by",
    "guardian_mode_set_at",
    "guardian_state",
    "guardian_updated_at",
)
GUARDIAN_MODES: frozenset[str] = frozenset({"off", "advise", "auto"})
GUARDIAN_TRIGGER_KINDS: frozenset[str] = frozenset({"accelerate", "retro"})

ROLE_ORDER: tuple[str, ...] = (
    "builder",
    "vetter",
    "judge",
    "retro",
    "accelerate",
    "manager",
    "scout",
    "critic",
    "promoter",
    "shepherd",
)
_ROLE_RANK: dict[str, int] = {r: idx for idx, r in enumerate(ROLE_ORDER)}

ROLE_META: dict[str, dict[str, str]] = {
    "builder": {"label": "Builder", "color": "#3b82f6"},
    "vetter": {"label": "Vetter", "color": "#a855f7"},
    "judge": {"label": "Judge", "color": "#f59e0b"},
    "retro": {"label": "Retro", "color": "#10b981"},
    "accelerate": {"label": "Accelerate", "color": "#f97316"},
    "manager": {"label": "Manager", "color": "#6366f1"},
    "scout": {"label": "Scout", "color": "#22c55e"},
    "critic": {"label": "Critic", "color": "#ec4899"},
    "promoter": {"label": "Promoter", "color": "#14b8a6"},
    "shepherd": {"label": "Shepherd", "color": "#06b6d4"},
}

ROLE_POLICY_PRESETS: frozenset[str] = frozenset({
    "blitz_build",
    "balanced",
    "harden_simplify",
    "explore_ideate",
    "custom",
})
ROLE_POLICY_DIAL_KEYS: tuple[str, ...] = (
    "build",
    "accelerate",
    "retro_hygiene",
    "judge",
    "discover",
)
ROLE_POLICY_DIAL_LEVELS: frozenset[str] = frozenset({"off", "low", "med", "high"})


def _extract_role_policy(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {k: None for k in _ROLE_POLICY_FIELDS}
    return {k: ln.get(k) for k in _ROLE_POLICY_FIELDS}


def _extract_guardian(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {
            "guardian_mode": "advise",
            "guardian_mode_set_by": None,
            "guardian_mode_set_at": None,
            "guardian_state": {},
            "guardian_updated_at": None,
        }
    raw_mode = ln.get("guardian_mode")
    mode = str(raw_mode).strip().lower() if raw_mode is not None and str(raw_mode).strip() else "advise"
    if mode not in GUARDIAN_MODES:
        mode = "advise"
    raw_state = ln.get("guardian_state")
    state = dict(raw_state) if isinstance(raw_state, dict) else {}
    return {
        "guardian_mode": mode,
        "guardian_mode_set_by": ln.get("guardian_mode_set_by"),
        "guardian_mode_set_at": ln.get("guardian_mode_set_at"),
        "guardian_state": state,
        "guardian_updated_at": ln.get("guardian_updated_at"),
    }


def _lane_summary(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {
            "status": "missing_lane",
            "session_id": None,
            "running": 0,
            "ready": 0,
            "scheduled": 0,
            "blocked": 0,
            "remaining": 0,
            "max_concurrent_runs": None,
            "max_concurrent_runs_reason": None,
            "max_concurrent_runs_set_by": None,
            "max_concurrent_runs_expires_at": None,
            "concurrency_capped": False,
            "paused": False,
            "settled": 0,
            "total": 0,
            "settled_pct": 0.0,
            "in_ci_mq": 0,
            "closed_today": 0,
            "daily_cards_used": 0,
            "next_gate": None,
            "title": None,
            **_extract_role_policy(None),
            **_extract_guardian(None),
        }
    counts = ln.get("counts") if isinstance(ln.get("counts"), dict) else {}

    def _int_field(*keys: str, default: int = 0) -> int:
        for k in keys:
            v = ln.get(k)
            if v is None:
                v = counts.get(k)
            if v is not None:
                try:
                    return int(v)
                except (TypeError, ValueError):
                    continue
        return default

    running = _int_field("running")
    ready = _int_field("ready")
    scheduled = _int_field("scheduled")
    blocked = _int_field("blocked")
    in_ci_mq = _int_field("in_ci_mq", "ci_mq", "review")
    settled = _int_field("settled", "done")
    total = _int_field("total", default=running + ready + scheduled + blocked + in_ci_mq + settled)
    remaining = _int_field("remaining", default=max(0, total - settled))
    if ln.get("settled_pct") is not None:
        try:
            settled_pct = round(float(ln["settled_pct"]), 1)
        except (TypeError, ValueError):
            settled_pct = round((settled / total) * 100.0, 1) if total > 0 else 0.0
    else:
        settled_pct = round((settled / total) * 100.0, 1) if total > 0 else 0.0
    closed_today = _int_field("closed_today", "done_24h")
    daily_cards_used = _int_field("daily_cards_used")
    paused = bool(ln.get("paused"))
    return {
        "status": "paused" if paused else "active",
        "session_id": ln.get("session_id"),
        "running": running,
        "ready": ready,
        "scheduled": scheduled,
        "blocked": blocked,
        "remaining": remaining,
        "max_concurrent_runs": ln.get("max_concurrent_runs"),
        "max_concurrent_runs_reason": ln.get("max_concurrent_runs_reason"),
        "max_concurrent_runs_set_by": ln.get("max_concurrent_runs_set_by"),
        "max_concurrent_runs_expires_at": ln.get("max_concurrent_runs_expires_at"),
        "concurrency_capped": bool(ln.get("concurrency_capped")),
        "paused": paused,
        "pause_epoch": ln.get("pause_epoch"),
        "available_actions": ln.get("available_actions", []),
        "settled": settled,
        "total": total,
        "settled_pct": settled_pct,
        "in_ci_mq": in_ci_mq,
        "closed_today": closed_today,
        "daily_cards_used": daily_cards_used,
        "next_gate": ln.get("next_gate"),
        "title": ln.get("title") or ln.get("display_name") or ln.get("name"),
        **_extract_role_policy(ln),
        **_extract_guardian(ln),
    }


def _project_backlog_drift(view, lane, cards, *, now=None):
    """Enrich the Deck and Guardian advice without mutating CP policy on a GET."""
    tel = view.setdefault("telemetry", {})
    metrics = tel.get("metrics") or {}
    drift = _backlog_drift_health(
        lane, cards, closed_24h=metrics.get("closed24h"),
        tokens_per_min=view.get("live_tokens_per_min"), now=now,
    )
    tel["backlogDrift"] = drift
    health = view.setdefault("health", {})
    health["backlog_drift"] = drift
    if drift["status"] != "warn":
        return
    if health.get("status") != "error":
        health["status"] = "warn"
    guardian = view.setdefault("guardian", _extract_guardian(lane))
    # Copy CP-owned state: cached lane rows must not acquire local advice.
    state = dict(guardian.get("guardian_state") or {})
    guardian["guardian_state"] = state
    state["backlog_drift"] = drift
    if guardian.get("guardian_mode") != "off":
        suggestions = [s for s in state.get("pending_suggestions", [])
                       if not isinstance(s, dict) or s.get("id") != "backlog-drift"]
        state["pending_suggestions"] = [*suggestions, drift["recommendation"]]


def _extract_portfolio_telemetry(
    view: dict[str, Any],
    base: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Project rich RepoLoopView v2 telemetry onto a compact portfolio loop card dict."""
    out: dict[str, Any] = {}
    if not isinstance(view, dict):
        return out, []

    tel = view.get("telemetry") if isinstance(view.get("telemetry"), dict) else {}
    metrics = tel.get("metrics") if isinstance(tel.get("metrics"), dict) else {}
    header = view.get("header") if isinstance(view.get("header"), dict) else {}
    queue = view.get("queue") if isinstance(view.get("queue"), dict) else {}

    def _opt_int(d: dict[str, Any], key: str) -> Optional[int]:
        v = d.get(key)
        if v is not None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        return None

    def _opt_float(d: dict[str, Any], key: str) -> Optional[float]:
        v = d.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        return None

    m_total = _opt_int(metrics, "total")
    m_done = _opt_int(metrics, "done")
    base_total = int(base.get("total") or 0)
    if m_total is not None and (m_total > 0 or base_total == 0):
        done_val = m_done if m_done is not None else 0
        total_val = max(done_val, m_total)
        m_pct = _opt_float(metrics, "settledPct")
        settled_pct = round(m_pct, 1) if m_pct is not None else (round((done_val / total_val) * 100.0, 1) if total_val > 0 else 0.0)
        out["settled"] = done_val
        out["done"] = done_val
        out["total"] = total_val
        out["settled_pct"] = settled_pct
        out["pct"] = settled_pct
        m_built = _opt_float(metrics, "builtPct")
        if m_built is not None:
            out["built_pct"] = round(m_built, 1)
        header_pipeline = header.get("pipeline") if isinstance(header.get("pipeline"), dict) else {}
        header_conc = header.get("concurrency") if isinstance(header.get("concurrency"), dict) else {}
        header_counts = header.get("counts") if isinstance(header.get("counts"), dict) else {}
        m_run = next(
            (
                v
                for v in (
                    _opt_int(header_pipeline, "running"),
                    _opt_int(header_conc, "running"),
                    _opt_int(header_conc, "active"),
                    _opt_int(header_counts, "running"),
                    _opt_int(metrics, "running"),
                )
                if v is not None
            ),
            None,
        )
        if m_run is not None:
            out["running"] = m_run
        p_ci = _opt_int(header_pipeline, "pr_ci")
        p_mq = _opt_int(header_pipeline, "merge_queue")
        if p_ci is not None or p_mq is not None:
            out["in_ci_mq"] = (p_ci or 0) + (p_mq or 0)
        m_sched = _opt_int(metrics, "scheduled")
        if m_sched is not None:
            out["scheduled"] = m_sched
        m_blk = _opt_int(metrics, "blocked")
        if m_blk is not None:
            out["blocked"] = m_blk
        m_rem = _opt_int(metrics, "remaining")
        out["remaining"] = m_rem if m_rem is not None else max(0, total_val - done_val)

    for src_key, dst_key, cast in (
        ("closedToday", "closed_today", int),
        ("closed24h", "closed_24h", int),
        ("closed72h", "closed_72h", int),
        ("cbTrippedCount", "cb_tripped", int),
        ("soakDays", "soak_days", int),
        ("rollingRatePerDay", "rolling_rate_per_day", float),
        ("burstRatePerDay", "burst_rate_per_day", float),
        ("rollingEtaDays", "rolling_eta_days", float),
        ("burstEtaDays", "burst_eta_days", float),
    ):
        val = _opt_int(metrics, src_key) if cast is int else _opt_float(metrics, src_key)
        if val is not None:
            out[dst_key] = round(val, 2) if cast is float else val

    if isinstance(tel.get("backlogDrift"), dict):
        out["backlog_drift"] = tel["backlogDrift"]
        if tel["backlogDrift"].get("status") == "warn":
            out.update(_extract_guardian(view.get("guardian")))

    next_gate = tel.get("nextFanoutGate")
    if isinstance(next_gate, dict):
        out["next_gate"] = next_gate

    root_blockers = tel.get("rootBlockers")
    if isinstance(root_blockers, list):
        out["root_blockers_count"] = len(root_blockers)
        out["top_blockers"] = [b for b in root_blockers[:5] if isinstance(b, dict)]

    burn_series = tel.get("burnSeries")
    if isinstance(burn_series, list) and burn_series:
        out["burn_series"] = [
            {
                **({"t": p.get("t")} if p.get("t") is not None else {}),
                "label": p.get("label"),
                "scope": p.get("scope"),
                "done": p.get("done"),
                "rem": p.get("rem"),
                "closedWindow": p.get("closedWindow"),
            }
            for p in burn_series[-60:]
            if isinstance(p, dict)
        ]

    active_list = view.get("active")
    if isinstance(active_list, list):
        def _is_running_row(row: Any) -> bool:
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

        out["active_count"] = sum(1 for r in active_list if _is_running_row(r))

    groups = tel.get("groups")
    cards = tel.get("cards") if isinstance(tel.get("cards"), list) else []
    if isinstance(groups, list) and groups:
        done_groups = 0
        for g in groups:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or g.get("name") or "")
            g_cards = [c for c in cards if isinstance(c, dict) and str(c.get("ms") or c.get("group") or "") == gid]
            if g_cards:
                if all(str(c.get("st") or c.get("status") or "").lower() in ("done", "settled", "completed") for c in g_cards):
                    done_groups += 1
            else:
                gt = _opt_int(g, "total") or 0
                gd = _opt_int(g, "done") or _opt_int(g, "settled") or 0
                if gt > 0 and gd >= gt:
                    done_groups += 1
        out["groups_total"] = len(groups)
        out["groups_done"] = done_groups

    outcomes = header.get("outcomes") if isinstance(header.get("outcomes"), dict) else {}
    r4_ratio = _opt_float(outcomes, "r4_fail_timeout_ratio")
    if r4_ratio is not None:
        out["r4_fail_timeout_ratio"] = round(r4_ratio, 3)
    if header.get("r4_health"):
        out["r4_health"] = str(header["r4_health"])
    elif r4_ratio is not None:
        out["r4_health"] = "R4 OK" if r4_ratio <= 0.1 else f"R4 {max(0, round((1.0 - r4_ratio) * 100))}%"

    conc = header.get("concurrency") if isinstance(header.get("concurrency"), dict) else {}
    if isinstance(conc.get("limiter"), dict):
        out["limiter"] = conc["limiter"]

    probes = header.get("probes") if isinstance(header.get("probes"), list) else []
    if probes:
        passing = 0
        failing = 0
        for pr in probes:
            if not isinstance(pr, dict):
                continue
            pts = pr.get("points") if isinstance(pr.get("points"), list) else []
            if pts and isinstance(pts[-1], dict):
                if pts[-1].get("passed") is True:
                    passing += 1
                elif pts[-1].get("passed") is False:
                    failing += 1
        out["probes_summary"] = {"total": len(probes), "passing": passing, "failing": failing}

    proposed_specs = queue.get("proposed_specs") if isinstance(queue.get("proposed_specs"), list) else []
    out["pending_specs"] = len(proposed_specs)

    roles_roi = tel.get("rolesAndRoi") if isinstance(tel.get("rolesAndRoi"), dict) else {}
    if isinstance(roles_roi.get("funnel"), dict):
        out["roles_funnel"] = roles_roi["funnel"]

    spine = tel.get("spineServices")
    if isinstance(spine, list) and spine:
        out["spine_services"] = spine

    workers = tel.get("workers") if isinstance(tel.get("workers"), list) else []
    return out, [w for w in workers if isinstance(w, dict)]


def _finalize_role_mix(
    agg: dict[str, dict[str, Any]],
    series_by_role: dict[str, list[dict[str, Any]]],
    window_days: int,
) -> Optional[dict[str, Any]]:
    if not agg:
        return None
    tot_min = sum(r["active_minutes"] for r in agg.values())
    tot_tok = sum(r["tokens"] for r in agg.values())
    tot_cost = sum(r["cost_usd"] for r in agg.values())
    tot_runs = sum(r["runs"] for r in agg.values())
    if tot_runs <= 0 and tot_min <= 0 and tot_tok <= 0 and tot_cost <= 0:
        return None

    by_role = [
        {
            "role": rname,
            "runs": r["runs"],
            "completed_runs": r["completed_runs"],
            "active_minutes": round(r["active_minutes"], 1),
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "tokens": r["tokens"],
            "cost_usd": round(r["cost_usd"], 2),
            "time_pct": round((r["active_minutes"] / tot_min) * 100.0, 1) if tot_min > 0 else 0.0,
            "tokens_pct": round((tokens := r["tokens"]) / tot_tok * 100.0, 1) if tot_tok > 0 else 0.0,
            "cost_pct": round((r["cost_usd"] / tot_cost) * 100.0, 1) if tot_cost > 0 else 0.0,
            "series": series_by_role.get(rname, []),
        }
        for rname, r in agg.items()
    ]
    by_role.sort(
        key=lambda x: (
            -x["active_minutes"],
            -x["tokens"],
            -x["cost_usd"],
            -x["runs"],
            _ROLE_RANK.get(x["role"], len(ROLE_ORDER)),
            x["role"],
        )
    )

    max_buckets = max((len(r["series"]) for r in by_role if r.get("series")), default=0)
    project_series: list[dict[str, Any]] = []
    if max_buckets > 0:
        project_series = [
            {"bucket": i, "runs": 0, "active_minutes": 0.0, "tokens": 0, "cost_usd": 0.0}
            for i in range(max_buckets)
        ]
        for r in by_role:
            for i, pt in enumerate(r.get("series") or ()):
                if i >= max_buckets or not isinstance(pt, dict):
                    continue
                if "bucket" in pt:
                    project_series[i]["bucket"] = int(pt["bucket"])
                project_series[i]["runs"] += int(pt.get("runs") or 0)
                project_series[i]["active_minutes"] = round(
                    project_series[i]["active_minutes"] + float(pt.get("active_minutes") or 0.0), 2
                )
                project_series[i]["tokens"] += int(pt.get("tokens") or 0)
                project_series[i]["cost_usd"] = round(
                    project_series[i]["cost_usd"] + float(pt.get("cost_usd") or 0.0), 4
                )

    return {
        "window_days": window_days,
        "totals": {
            "runs": tot_runs,
            "active_minutes": round(tot_min, 1),
            "tokens": tot_tok,
            "cost_usd": round(tot_cost, 2),
        },
        "by_role": by_role,
        "series": project_series,
    }


def _normalize_role_mix(raw_rt: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Normalize Aurora CP `/v1/lanes/{lane}/role-telemetry` into per-role time/tokens/cost + sparkline series."""
    if not isinstance(raw_rt, dict):
        return None
    raw_by_role = raw_rt.get("by_role")
    if not isinstance(raw_by_role, list) or not raw_by_role:
        return None
    raw_series = raw_rt.get("role_series") if isinstance(raw_rt.get("role_series"), dict) else {}

    agg: dict[str, dict[str, Any]] = {}
    for row in raw_by_role:
        if not isinstance(row, dict):
            continue
        rname = str(row.get("role") or "").strip()
        if not rname:
            continue
        in_tok = int(row.get("input_tokens") or 0)
        out_tok = int(row.get("output_tokens") or 0)
        cur = agg.setdefault(
            rname,
            {"runs": 0, "completed_runs": 0, "active_minutes": 0.0, "input_tokens": 0, "output_tokens": 0, "tokens": 0, "cost_usd": 0.0},
        )
        cur["runs"] += int(row.get("runs") or 0)
        cur["completed_runs"] += int(row.get("completed_runs") or 0)
        cur["active_minutes"] += float(row.get("active_work_seconds") or 0.0) / 60.0
        cur["input_tokens"] += in_tok
        cur["output_tokens"] += out_tok
        cur["tokens"] += in_tok + out_tok
        cur["cost_usd"] += float(row.get("cost_usd") or 0.0)

    series_by_role: dict[str, list[dict[str, Any]]] = {}
    for rname in agg:
        pts_raw = raw_series.get(rname) if isinstance(raw_series.get(rname), list) else []
        series_by_role[rname] = [
            {
                "bucket": int(p.get("bucket", idx)),
                "runs": int(p.get("runs") or 0),
                "active_minutes": round(float(p.get("active_work_seconds") or 0.0) / 60.0, 2),
                "tokens": int(p.get("tokens") or 0),
                "cost_usd": round(float(p.get("cost_usd") or 0.0), 4),
            }
            for idx, p in enumerate(pts_raw)
            if isinstance(p, dict)
        ]
    res = _finalize_role_mix(agg, series_by_role, int(raw_rt.get("window_days") or 7))
    if res is None:
        return None
    raw_roi = raw_rt.get("role_roi")
    res["role_roi"] = dict(raw_roi) if isinstance(raw_roi, dict) else None
    return res


def _aggregate_role_mix(mixes: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Aggregate per-lane `role_mix` dicts into a portfolio-wide role breakdown with summed sparklines."""
    valid = [m for m in mixes if isinstance(m, dict) and isinstance(m.get("by_role"), list) and m["by_role"]]
    if not valid:
        return None
    agg: dict[str, dict[str, Any]] = {}
    series_agg: dict[str, list[dict[str, Any]]] = {}
    for mix in valid:
        for row in mix["by_role"]:
            if not isinstance(row, dict):
                continue
            rname = str(row.get("role") or "").strip()
            if not rname:
                continue
            cur = agg.setdefault(
                rname,
                {"runs": 0, "completed_runs": 0, "active_minutes": 0.0, "input_tokens": 0, "output_tokens": 0, "tokens": 0, "cost_usd": 0.0},
            )
            cur["runs"] += int(row.get("runs") or 0)
            cur["completed_runs"] += int(row.get("completed_runs") or 0)
            cur["active_minutes"] += float(row.get("active_minutes") or 0.0)
            cur["input_tokens"] += int(row.get("input_tokens") or 0)
            cur["output_tokens"] += int(row.get("output_tokens") or 0)
            cur["tokens"] += int(row.get("tokens") or 0)
            cur["cost_usd"] += float(row.get("cost_usd") or 0.0)

            pts = row.get("series") if isinstance(row.get("series"), list) else []
            if pts:
                s_list = series_agg.setdefault(
                    rname,
                    [{"bucket": i, "runs": 0, "active_minutes": 0.0, "tokens": 0, "cost_usd": 0.0} for i in range(len(pts))],
                )
                for i, p in enumerate(pts):
                    if i >= len(s_list) or not isinstance(p, dict):
                        continue
                    s_list[i]["runs"] += int(p.get("runs") or 0)
                    s_list[i]["active_minutes"] = round(s_list[i]["active_minutes"] + float(p.get("active_minutes") or 0.0), 2)
                    s_list[i]["tokens"] += int(p.get("tokens") or 0)
                    s_list[i]["cost_usd"] = round(s_list[i]["cost_usd"] + float(p.get("cost_usd") or 0.0), 4)

    return _finalize_role_mix(agg, series_agg, int(valid[0].get("window_days") or 7))


_LOOP_WINDOWS: dict[str, int] = {
    "1h": 1,
    "1d": 24,
    "7d": 168,
    "30d": 720,
}


def _normalize_window(window: Optional[str]) -> tuple[str, int]:
    key = str(window or "7d").strip().lower()
    if key in _LOOP_WINDOWS:
        return key, _LOOP_WINDOWS[key]
    return "7d", 168


def _fetch_lane_role_mix(base_url: str, token: str, lane: str, *, window: str = "7d") -> Optional[dict[str, Any]]:
    win, hours = _normalize_window(window)
    params: dict[str, Any] = {"window_hours": hours}
    if hours >= 24 and hours % 24 == 0:
        params["window_days"] = hours // 24
    try:
        raw = _aurora_cp().get(
            base_url,
            token,
            f"/v1/lanes/{urllib.parse.quote(lane, safe='')}/role-telemetry",
            params=params,
            timeout=12.0,
        )
        res = _normalize_role_mix(raw)
        if isinstance(res, dict):
            res["window"] = win
            res["window_hours"] = hours
        return res
    except Exception:
        log.debug("repopt_bridge: role-telemetry fetch failed for %s (window=%s)", lane, win, exc_info=True)
        return None


_FACTORY_LANES = frozenset({"hermes", "hermes-cp", "hermes-mods", "hermes-state", "control-plane", "infra", "ops"})
_EPHEMERAL_PROBE_LANE_RE = re.compile(
    r"^(?:noop-release-canary-[0-9a-f]{6,}|[a-z0-9]+-probe(?:-[0-9a-f]{6,})?|probe-[a-z0-9-]+|rv-[0-9a-f]{4,}-[0-9a-f]{6,})$",
    re.IGNORECASE,
)


def _is_idle_ephemeral_probe_lane(
    lane_name: str,
    raw_ln: Any,
    *,
    configured_lanes: set[str],
    needs_you: int,
) -> bool:
    if lane_name in configured_lanes or needs_you > 0 or not _EPHEMERAL_PROBE_LANE_RE.fullmatch(lane_name):
        return False
    summary = _lane_summary(raw_ln if isinstance(raw_ln, dict) else None)
    ng = summary.get("next_gate")
    if isinstance(ng, dict) and ng.get("hasHumanHold"):
        return False
    return (
        int(summary.get("running") or 0) == 0
        and int(summary.get("ready") or 0) == 0
        and int(summary.get("scheduled") or 0) == 0
        and int(summary.get("blocked") or 0) == 0
    )


def _compute_factory_share(
    project_role_mixes: list[dict[str, Any]],
    *,
    window: str = "7d",
    window_hours: int = 168,
) -> Optional[dict[str, Any]]:
    """Compute Hermes (factory self-work) vs. product vs. unclassified (default) share."""
    hermes_min = 0.0
    product_min = 0.0
    default_min = 0.0
    hermes_runs = 0
    product_runs = 0
    default_runs = 0

    for item in project_role_mixes:
        if not isinstance(item, dict):
            continue
        lane = str(item.get("lane") or "").strip().lower()
        totals = item.get("totals") if isinstance(item.get("totals"), dict) else {}
        mins = float(totals.get("active_minutes") or 0.0)
        runs = int(totals.get("runs") or 0)
        if mins <= 0.0 and runs <= 0:
            continue
        if lane in _FACTORY_LANES:
            hermes_min += mins
            hermes_runs += runs
        elif lane in ("default", "", "<none>"):
            default_min += mins
            default_runs += runs
        else:
            product_min += mins
            product_runs += runs

    total_min = hermes_min + product_min + default_min
    total_runs = hermes_runs + product_runs + default_runs
    if total_min <= 0.0 and total_runs <= 0:
        return None

    denom = total_min if total_min > 0.0 else float(total_runs)
    h_num = hermes_min if total_min > 0.0 else float(hermes_runs)
    p_num = product_min if total_min > 0.0 else float(product_runs)
    d_num = default_min if total_min > 0.0 else float(default_runs)

    return {
        "window": window,
        "window_hours": window_hours,
        "hermes_minutes": round(hermes_min, 2),
        "product_minutes": round(product_min, 2),
        "default_minutes": round(default_min, 2),
        "total_minutes": round(total_min, 2),
        "hermes_runs": hermes_runs,
        "product_runs": product_runs,
        "default_runs": default_runs,
        "total_runs": total_runs,
        "hermes_pct": round((h_num / denom) * 100.0, 1) if denom > 0 else 0.0,
        "product_pct": round((p_num / denom) * 100.0, 1) if denom > 0 else 0.0,
        "default_pct": round((d_num / denom) * 100.0, 1) if denom > 0 else 0.0,
    }
