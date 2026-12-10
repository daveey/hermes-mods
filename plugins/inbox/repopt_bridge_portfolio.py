"""Repoptimizer bridge: portfolio.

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

def _ask_lane(ask: dict[str, Any]) -> str:
    ctx_obj = ask.get("context") if isinstance(ask.get("context"), dict) else {}
    card_obj = ask.get("card") if isinstance(ask.get("card"), dict) else {}
    sid = str(ask.get("session_id") or "").strip()
    m = re.search(r"(?:^|:)project_inbox_(.+)$", sid)
    inbox_ln = m.group(1) if m else ""
    return str(ask.get("lane") or ctx_obj.get("lane") or card_obj.get("lane") or inbox_ln).strip()


def _schedule_list_refresh(home: Path, repopt: Any, win: str, win_hours: int, cache_key: str) -> None:
    with _CACHE_LOCK:
        if cache_key in _LIST_REFRESHING:
            return
        _LIST_REFRESHING.add(cache_key)

    def _worker() -> None:
        try:
            with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
                _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)
        except Exception:
            log.debug("repopt_bridge: background list refresh failed for %s", cache_key, exc_info=True)
        finally:
            with _CACHE_LOCK:
                _LIST_REFRESHING.discard(cache_key)

    threading.Thread(target=_worker, name=f"repopt-list-{win}", daemon=True).start()


def list_loops_and_repos(
    hermes_home: Path,
    *,
    window: str = "7d",
    force_refresh: bool = False,
) -> dict[str, Any]:
    """List configured `.repopt/` loops joined with Aurora lanes, Aurora-only lanes, and unconfigured repos."""
    global _CACHE_GEN
    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    win, win_hours = _normalize_window(window)
    cache_key = f"{home}|{win}"
    now = time.monotonic()
    if force_refresh:
        home_key = str(home)
        with _CACHE_LOCK:
            _CACHE_GEN += 1
            _LIST_CACHE.pop(cache_key, None)
            for vk in [k for k in _VIEW_CACHE if k[0] == home_key]:
                _VIEW_CACHE.pop(vk, None)
    else:
        stale_hit: Optional[dict[str, Any]] = None
        with _CACHE_LOCK:
            hit = _LIST_CACHE.get(cache_key)
            if hit is not None:
                age = now - hit[0]
                if age < _TTL_S:
                    return hit[1]
                if age < _STALE_TTL_S:
                    stale_hit = hit[1]
        if stale_hit is not None:
            _schedule_list_refresh(home, repopt, win, win_hours, cache_key)
            return stale_hit

    with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
        if not force_refresh:
            now = time.monotonic()
            with _CACHE_LOCK:
                hit = _LIST_CACHE.get(cache_key)
                if hit is not None and (now - hit[0]) < _TTL_S:
                    return hit[1]
        return _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)


def _compute_loops_and_repos(
    home: Path,
    repopt: Any,
    win: str,
    win_hours: int,
    cache_key: str,
) -> dict[str, Any]:
    with _CACHE_LOCK:
        start_gen = _CACHE_GEN
    discovered = _discover_loops(home, repopt)

    cp_cfg = _cp_config(home)
    cp_available = False
    raw_aurora_lanes: dict[str, dict[str, Any]] = {}
    role_policy_presets: Optional[Any] = None
    shared_cp_responses: dict[str, dict[str, Any]] = {}
    needs_you_by_lane: dict[str, int] = {}
    if cp_cfg is not None:
        base_url, token = cp_cfg
        try:
            resp = _aurora_cp().get(base_url, token, "/v1/lanes", timeout=6.0)
            if isinstance(resp, dict):
                shared_cp_responses["/v1/lanes"] = resp
            lanes_list = resp.get("lanes") if isinstance(resp, dict) else None
            if isinstance(resp, dict):
                raw_presets = resp.get("role_policy_presets")
                if isinstance(raw_presets, (dict, list)) and raw_presets:
                    role_policy_presets = raw_presets
            if isinstance(lanes_list, list):
                cp_available = True
                for ln in lanes_list:
                    if not isinstance(ln, dict):
                        continue
                    name = str(ln.get("name") or "").strip()
                    if name:
                        raw_aurora_lanes[name] = ln
        except Exception:
            log.debug("repopt_bridge: GET /v1/lanes failed", exc_info=True)
        try:
            asks_resp = _aurora_cp().get(base_url, token, "/v1/asks", timeout=4.0)
            if isinstance(asks_resp, dict):
                shared_cp_responses["/v1/asks"] = asks_resp
                asks_list = asks_resp.get("asks")
                if isinstance(asks_list, list):
                    for ask in asks_list:
                        if isinstance(ask, dict) and (ask_lane := _ask_lane(ask)):
                            needs_you_by_lane[ask_lane] = needs_you_by_lane.get(ask_lane, 0) + 1
        except Exception:
            log.debug("repopt_bridge: GET /v1/asks failed", exc_info=True)

    configured_lanes: set[str] = set()
    configured_paths: set[Path] = set()
    configured_slugs: set[str] = set()
    loops: list[dict[str, Any]] = []
    for lp in discovered:
        lane_name = str(lp.get("lane") or "").strip()
        if not lane_name:
            continue
        configured_lanes.add(lane_name)
        raw_slug = str(lp.get("repo") or "").strip()
        if "/" in raw_slug:
            configured_slugs.add(raw_slug.lower())
        rp = lp.get("repo_path")
        if rp:
            try:
                configured_paths.add(Path(rp).expanduser().resolve())
            except OSError:
                pass
        summary = _lane_summary(raw_aurora_lanes.get(lane_name))
        repo_short = raw_slug.rsplit("/", 1)[-1]
        loops.append({
            **lp,
            **summary,
            "title": summary.get("title") or repo_short or lane_name,
        })

    for lname in [
        k
        for k, v in raw_aurora_lanes.items()
        if _is_idle_ephemeral_probe_lane(
            k,
            v,
            configured_lanes=configured_lanes,
            needs_you=needs_you_by_lane.get(k, 0),
        )
    ]:
        raw_aurora_lanes.pop(lname, None)

    fleet_workers: list[dict[str, Any]] = []
    enrich_loops = repopt is not None and bool(loops)
    enriched_lanes: set[str] = set()
    if enrich_loops:
        for entry in loops:
            lname = str(entry.get("lane") or "").strip()
            if lname:
                enriched_lanes.add(lname)

    extra_rm_lanes: list[str] = []
    seen_extra: set[str] = set()
    if not enrich_loops:
        for entry in loops:
            lname = str(entry.get("lane") or "").strip()
            if lname and entry.get("status") != "missing_lane" and lname not in seen_extra:
                seen_extra.add(lname)
                extra_rm_lanes.append(lname)
    for lname in sorted(raw_aurora_lanes):
        if lname and lname not in enriched_lanes and lname not in seen_extra:
            seen_extra.add(lname)
            extra_rm_lanes.append(lname)

    fetch_extra_rmixes = cp_cfg is not None and bool(extra_rm_lanes)
    role_mix_by_lane: dict[str, dict[str, Any]] = {}

    if enrich_loops or fetch_extra_rmixes:
        if enrich_loops and cp_cfg is not None:
            try:
                workers_resp = _aurora_cp().get(cp_cfg[0], cp_cfg[1], "/v1/workers", timeout=6.0)
                if isinstance(workers_resp, dict):
                    shared_cp_responses["/v1/workers"] = workers_resp
            except Exception:
                log.debug("repopt_bridge: shared GET /v1/workers failed", exc_info=True)

        def _enrich_one(entry: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, Any]], Optional[dict[str, Any]]]:
            lname = str(entry.get("lane") or "").strip()
            patch: dict[str, Any] = {}
            workers: list[dict[str, Any]] = []
            role_mix: Optional[dict[str, Any]] = None
            view_attempted_7d_role_mix = False
            try:
                view = get_loop_view(
                    home,
                    lname,
                    _discovered=discovered,
                    _raw_lane=raw_aurora_lanes.get(lname),
                    _shared_responses=shared_cp_responses or None,
                )
                patch, workers = _extract_portfolio_telemetry(view, entry)
                tel = view.get("telemetry") if isinstance(view, dict) else None
                if win == "7d" and isinstance(tel, dict):
                    view_attempted_7d_role_mix = True
                    if isinstance(tel.get("roleMix"), dict):
                        role_mix = tel["roleMix"]
            except Exception:
                log.warning("repopt_bridge: portfolio telemetry enrichment failed for %s", lname, exc_info=True)
            if (
                role_mix is None
                and not (win == "7d" and view_attempted_7d_role_mix)
                and cp_cfg is not None
                and entry.get("status") != "missing_lane"
            ):
                role_mix = _fetch_lane_role_mix(cp_cfg[0], cp_cfg[1], lname, window=win)
            if isinstance(role_mix, dict) and role_mix.get("by_role"):
                patch["role_mix"] = role_mix
            else:
                role_mix = None
            return lname, patch, workers, role_mix

        def _fetch_one_rmix(lname: str) -> tuple[str, Optional[dict[str, Any]]]:
            assert cp_cfg is not None
            return lname, _fetch_lane_role_mix(cp_cfg[0], cp_cfg[1], lname, window=win)

        total_tasks = (len(loops) if enrich_loops else 0) + (len(extra_rm_lanes) if fetch_extra_rmixes else 0)
        with ThreadPoolExecutor(max_workers=min(_PORTFOLIO_ENRICH_MAX_WORKERS, max(1, total_tasks))) as pool:
            enrich_futs = [pool.submit(_enrich_one, entry) for entry in loops] if enrich_loops else []
            rmix_futs = [pool.submit(_fetch_one_rmix, lname) for lname in extra_rm_lanes] if fetch_extra_rmixes else []
            enriched_results = [f.result() for f in enrich_futs]
            rmix_results = [f.result() for f in rmix_futs]

        if enriched_results:
            by_lane_patch = {lname: patch for lname, patch, _, _ in enriched_results if patch}
            for lname, _, workers, rmix in enriched_results:
                if workers and not fleet_workers:
                    fleet_workers = workers
                if lname and isinstance(rmix, dict) and rmix.get("by_role"):
                    role_mix_by_lane[lname] = rmix
            for entry in loops:
                patch = by_lane_patch.get(str(entry.get("lane") or "").strip())
                if patch:
                    entry.update(patch)

        for lname, rmix in rmix_results:
            if isinstance(rmix, dict) and rmix.get("by_role"):
                role_mix_by_lane[lname] = rmix

        if cp_available:
            mono_now = time.monotonic()
            home_str = str(home)
            candidate_lanes = (
                {str(lp.get("lane") or "").strip() for lp in loops if lp.get("status") != "missing_lane"}
                | set(extra_rm_lanes)
            )
            candidate_lanes.discard("")
            with _CACHE_LOCK:
                for lname, rmix in role_mix_by_lane.items():
                    _ROLE_MIX_LAST_GOOD[(home_str, win, lname)] = (mono_now, rmix)
                for lname in candidate_lanes:
                    if lname not in role_mix_by_lane:
                        prev = _ROLE_MIX_LAST_GOOD.get((home_str, win, lname))
                        if prev is not None and (mono_now - prev[0]) < _ROLE_MIX_STALE_TTL_S:
                            role_mix_by_lane[lname] = prev[1]

    tokens_per_sec_by_lane: dict[str, float] = {}
    tokens_per_min_by_lane: dict[str, float] = {}
    for lname, rmix in role_mix_by_lane.items():
        pts = rmix.get("series") if isinstance(rmix.get("series"), list) else []
        if pts and isinstance(pts[-1], dict):
            bucket_s = max(1.0, (float(win_hours) * 3600.0) / float(len(pts)))
            last_tok = int(pts[-1].get("tokens") or 0)
            if last_tok > 0:
                raw_tps = last_tok / bucket_s
                tokens_per_sec_by_lane[lname] = round(raw_tps, 1)
                tokens_per_min_by_lane[lname] = round(raw_tps * 60.0, 1)
        else:
            tot_tok = int((rmix.get("totals") or {}).get("tokens") or 0)
            if tot_tok > 0 and win_hours > 0:
                raw_tps = tot_tok / (float(win_hours) * 3600.0)
                tokens_per_sec_by_lane[lname] = round(raw_tps, 1)
                tokens_per_min_by_lane[lname] = round(raw_tps * 60.0, 1)

    loops_by_lane: dict[str, dict[str, Any]] = {}
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if lname:
            ng = entry.get("next_gate")
            has_hold = bool(isinstance(ng, dict) and ng.get("hasHumanHold"))
            entry["tokens_per_sec"] = tokens_per_sec_by_lane.get(lname, 0.0)
            entry["tokens_per_min"] = tokens_per_min_by_lane.get(lname, 0.0)
            entry["needs_you"] = max(needs_you_by_lane.get(lname, 0), 1 if has_hold else 0)
            loops_by_lane[lname] = entry
            if lname in role_mix_by_lane:
                entry["role_mix"] = role_mix_by_lane[lname]

    aurora_lanes: dict[str, dict[str, Any]] = {}
    for name in sorted(raw_aurora_lanes):
        raw_ln = raw_aurora_lanes[name]
        summary = _lane_summary(raw_ln)
        ng = summary.get("next_gate")
        has_hold = bool(isinstance(ng, dict) and ng.get("hasHumanHold"))
        aurora_entry: dict[str, Any] = {
            **raw_ln,
            **summary,
            "name": name,
            "lane": name,
            "has_loop": name in configured_lanes,
            "tokens_per_sec": tokens_per_sec_by_lane.get(name, 0.0),
            "tokens_per_min": tokens_per_min_by_lane.get(name, 0.0),
            "needs_you": max(needs_you_by_lane.get(name, 0), int((loops_by_lane.get(name) or {}).get("needs_you") or 0), 1 if has_hold else 0),
        }
        if name in role_mix_by_lane:
            aurora_entry["role_mix"] = role_mix_by_lane[name]
        aurora_lanes[name] = aurora_entry

    project_role_mixes: list[dict[str, Any]] = []
    for lname, rmix in role_mix_by_lane.items():
        loop_entry = loops_by_lane.get(lname)
        aurora_entry = aurora_lanes.get(lname)
        title = str(
            (loop_entry or {}).get("title")
            or (aurora_entry or {}).get("title")
            or lname
        )
        raw_status = str(
            (loop_entry or {}).get("status")
            or (aurora_entry or {}).get("status")
            or "active"
        )
        entry_status = "paused" if raw_status == "paused" else "active"
        raw_ln = raw_aurora_lanes.get(lname)
        raw_ln_dict = raw_ln if isinstance(raw_ln, dict) else {}
        policy_fields = _extract_role_policy(raw_ln)
        src_counts = loop_entry or aurora_entry or {}
        guardian_fields = _extract_guardian(raw_ln)
        project_role_mixes.append({
            "lane": lname,
            "session_id": raw_ln_dict.get("session_id"),
            "title": title,
            "has_loop": lname in configured_lanes,
            "status": entry_status,
            "running": int(src_counts.get("running") or 0),
            "ready": int(src_counts.get("ready") or 0),
            "scheduled": int(src_counts.get("scheduled") or 0),
            "blocked": int(src_counts.get("blocked") or 0),
            "cb_tripped": int((loop_entry or {}).get("cb_tripped") or 0),
            "concurrency_capped": bool((loop_entry or aurora_entry or raw_ln_dict).get("concurrency_capped")),
            "tokens_per_sec": tokens_per_sec_by_lane.get(lname, 0.0),
            "tokens_per_min": tokens_per_min_by_lane.get(lname, 0.0),
            "needs_you": max(needs_you_by_lane.get(lname, 0), int((loop_entry or {}).get("needs_you") or 0), int((aurora_entry or {}).get("needs_you") or 0)),
            "paused": bool(src_counts.get("paused")),
            "max_concurrent_runs": raw_ln_dict.get("max_concurrent_runs"),
            "max_concurrent_runs_set_by": raw_ln_dict.get("max_concurrent_runs_set_by"),
            "max_concurrent_runs_reason": raw_ln_dict.get("max_concurrent_runs_reason"),
            "max_concurrent_runs_expires_at": raw_ln_dict.get("max_concurrent_runs_expires_at"),
            **policy_fields,
            **guardian_fields,
            **rmix,
            "role_roi": rmix.get("role_roi") if isinstance(rmix.get("role_roi"), dict) else None,
        })

    project_role_mixes.sort(
        key=lambda p: (
            -float((p.get("totals") or {}).get("active_minutes") or 0.0),
            -int((p.get("totals") or {}).get("tokens") or 0),
            -float((p.get("totals") or {}).get("cost_usd") or 0.0),
            -int((p.get("totals") or {}).get("runs") or 0),
            str(p.get("lane") or ""),
        )
    )
    portfolio_role_mix = _aggregate_role_mix(list(role_mix_by_lane.values()))
    if isinstance(portfolio_role_mix, dict):
        portfolio_role_mix["window"] = win
        portfolio_role_mix["window_hours"] = win_hours

    factory_share = _compute_factory_share(project_role_mixes, window=win, window_hours=win_hours)

    code_dir = _code_root()
    unconfigured_repos = _scan_unconfigured_repos(code_dir, configured_paths, configured_slugs)

    all_heartbeat_lanes = (
        {str(lp.get("lane") or "").strip() for lp in loops}
        | {str(pm.get("lane") or "").strip() for pm in project_role_mixes}
        | set(aurora_lanes.keys())
    )
    all_heartbeat_lanes.discard("")
    hb_bundle = _collect_loop_heartbeats(home, sorted(all_heartbeat_lanes))
    system_health = hb_bundle["system_health"]
    per_lane_health = hb_bundle["per_lane"]

    def _lane_health(lname: str) -> dict[str, Any]:
        h = per_lane_health.get(lname)
        if isinstance(h, dict):
            return h
        return {"manager": None, "watch_main": None, "stalled": False, "status": "ok"}

    saturation_by_lane: dict[str, dict[str, Any]] = {}
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if not lname:
            continue
        health = _lane_health(lname)
        entry["health"] = health
        wm_entry = health.get("watch_main") if isinstance(health.get("watch_main"), dict) else None
        manifest_conc = _read_manifest_concurrency(entry, repopt)
        raw_rp = entry.get("repo_path")
        repo_dir_cand = Path(str(raw_rp)).expanduser() if raw_rp else None
        sat = _compute_lane_saturation(
            running=int(entry.get("running") or 0),
            ready=int(entry.get("ready") or 0),
            cap=_opt_nonneg_int(entry.get("max_concurrent_runs")),
            paused=bool(entry.get("paused")) or str(entry.get("status") or "") == "paused",
            missing_lane=str(entry.get("status") or "") == "missing_lane",
            set_by=entry.get("max_concurrent_runs_set_by"),
            set_reason=entry.get("max_concurrent_runs_reason"),
            wm_entry=wm_entry,
            manifest_conc=manifest_conc,
            repo_dir=repo_dir_cand,
            has_loop=True,
        )
        entry["saturation"] = sat
        saturation_by_lane[lname] = sat

    for name, a_entry in aurora_lanes.items():
        if not name:
            continue
        health = _lane_health(name)
        a_entry["health"] = health
        if name in saturation_by_lane:
            a_entry["saturation"] = saturation_by_lane[name]
        else:
            wm_entry = health.get("watch_main") if isinstance(health.get("watch_main"), dict) else None
            sat = _compute_lane_saturation(
                running=int(a_entry.get("running") or 0),
                ready=int(a_entry.get("ready") or 0),
                cap=_opt_nonneg_int(a_entry.get("max_concurrent_runs")),
                paused=bool(a_entry.get("paused")) or str(a_entry.get("status") or "") == "paused",
                missing_lane=False,
                set_by=a_entry.get("max_concurrent_runs_set_by"),
                set_reason=a_entry.get("max_concurrent_runs_reason"),
                wm_entry=wm_entry,
                manifest_conc=None,
                repo_dir=None,
                has_loop=False,
            )
            a_entry["saturation"] = sat
            saturation_by_lane[name] = sat

    lanes_without_loop = [aurora_lanes[name] for name in sorted(aurora_lanes) if name not in configured_lanes]

    for pm in project_role_mixes:
        lname = str(pm.get("lane") or "").strip()
        if lname:
            pm["health"] = _lane_health(lname)
            if lname in saturation_by_lane:
                pm["saturation"] = saturation_by_lane[lname]

    fleet_active_runs = 0
    fleet_ready_cards = 0
    fleet_total_cap = 0
    for name, a_entry in aurora_lanes.items():
        if bool(a_entry.get("paused")) or str(a_entry.get("status") or "") == "paused":
            continue
        lp_entry = loops_by_lane.get(name)
        lane_running = (
            int(lp_entry.get("running") or 0)
            if lp_entry is not None
            else int(a_entry.get("running") or 0)
        )
        fleet_active_runs += lane_running
        fleet_ready_cards += int(a_entry.get("ready") or 0)
        if (cap_int := _opt_nonneg_int(a_entry.get("max_concurrent_runs"))):
            fleet_total_cap += cap_int

    starved_lanes: list[str] = []
    throttled_lanes: list[str] = []
    seen_loop_lanes: set[str] = set()
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if not lname or lname in seen_loop_lanes:
            continue
        seen_loop_lanes.add(lname)
        sat = entry.get("saturation") if isinstance(entry.get("saturation"), dict) else {}
        if sat.get("starved"):
            starved_lanes.append(lname)
        wm = (entry.get("health") or {}).get("watch_main") if isinstance(entry.get("health"), dict) else None
        if isinstance(wm, dict) and str(wm.get("main_state") or "").strip().lower() == "red":
            throttled_lanes.append(lname)

    starved_lanes.sort()
    throttled_lanes.sort()

    fleet_saturation = {
        "active_runs": fleet_active_runs,
        "ready_cards": fleet_ready_cards,
        "total_cap": fleet_total_cap,
        "utilization_pct": round((fleet_active_runs / fleet_total_cap) * 100.0, 1) if fleet_total_cap > 0 else None,
        "starved_lanes": starved_lanes,
        "throttled_lanes": throttled_lanes,
    }

    result = {
        "available": repopt is not None,
        "cp_available": cp_available,
        "window": win,
        "window_hours": win_hours,
        "loops": loops,
        "workers": fleet_workers,
        "role_mix": portfolio_role_mix,
        "factory_share": factory_share,
        "project_role_mixes": project_role_mixes,
        "role_policy_presets": role_policy_presets,
        "lanes_without_loop": lanes_without_loop,
        "aurora_lanes": aurora_lanes,
        "unconfigured_repos": unconfigured_repos,
        "system_health": system_health,
        "fleet_saturation": fleet_saturation,
    }
    with _CACHE_LOCK:
        if _CACHE_GEN == start_gen:
            _LIST_CACHE[cache_key] = (time.monotonic(), result)
    return result
