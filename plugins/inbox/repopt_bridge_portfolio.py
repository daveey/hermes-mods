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
import urllib.request

log = logging.getLogger("inbox.repopt_bridge")


def _fetch_hermes_llm_lane_rates(home: Path) -> dict[str, float]:
    """Fetch per-lane live tokens_io/min from hermes-llm (/v1/stats/series?range=15m&by=lane)."""
    cp = _aurora_cp_env_helper()
    url = cp.env_value("HERMES_LLM_URL", home).rstrip("/")
    tok = cp.env_value("HERMES_LLM_TOKEN", home)
    if not url:
        return {}
    if not tok:
        for p in (home.parent / ".config" / "hermes-llm" / "token", Path.home() / ".config" / "hermes-llm" / "token"):
            if p.is_file():
                try:
                    tok = p.read_text(encoding="utf-8").strip()
                    if tok:
                        break
                except OSError:
                    pass
    try:
        headers = {"Accept": "application/json"}
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(f"{url}/v1/stats/series?range=15m&by=lane", headers=headers)
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    pts = data.get("points")
    if not isinstance(pts, list) or not pts:
        return {}
    tail = pts[-6:-1] if len(pts) >= 6 else pts[-5:]
    try:
        step_min = max(1.0, float(data.get("step_seconds") or 60.0) / 60.0)
    except (TypeError, ValueError):
        step_min = 1.0
    denom = max(1.0, len(tail) * step_min)
    totals: dict[str, float] = {}
    for pt in tail:
        by_key = pt.get("by_key") if isinstance(pt, dict) else None
        if not isinstance(by_key, dict):
            continue
        for lane_key, stats in by_key.items():
            if not isinstance(stats, dict):
                continue
            try:
                io_tok = float(stats.get("io_tokens") or 0.0)
            except (TypeError, ValueError):
                continue
            totals[str(lane_key)] = totals.get(str(lane_key), 0.0) + io_tok
    return {k: round(v / denom, 1) for k, v in totals.items() if v > 0}

def _ask_lane(ask: dict[str, Any]) -> str:
    ctx_obj = ask.get("context") if isinstance(ask.get("context"), dict) else {}
    card_obj = ask.get("card") if isinstance(ask.get("card"), dict) else {}
    sid = str(ask.get("session_id") or "").strip()
    m = re.search(r"(?:^|:)project_inbox_(.+)$", sid)
    inbox_ln = m.group(1) if m else ""
    return str(ask.get("lane") or ctx_obj.get("lane") or card_obj.get("lane") or inbox_ln).strip()


_LIST_DIRTY: set[str] = set()
_REVALIDATE_MIN_AGE_S = 12.0
_BG_REFRESH = threading.local()


def _schedule_list_refresh(home: Path, repopt: Any, win: str, win_hours: int, cache_key: str,
                           *, revalidate: bool = False) -> None:
    with _CACHE_LOCK:
        if cache_key in _LIST_REFRESHING:
            if revalidate:
                _LIST_DIRTY.add(cache_key)
            return
        if revalidate:
            hit = _LIST_CACHE.get(cache_key)
            if hit is not None and (time.monotonic() - hit[0]) < _REVALIDATE_MIN_AGE_S:
                return
        _LIST_REFRESHING.add(cache_key)

    def _worker() -> None:
        while True:
            try:
                _BG_REFRESH.active = True
                with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
                    _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)
            except Exception:
                log.debug("repopt_bridge: background list refresh failed for %s", cache_key, exc_info=True)
            finally:
                _BG_REFRESH.active = False
            wait_s = 0.0
            with _CACHE_LOCK:
                if cache_key in _LIST_DIRTY:
                    _LIST_DIRTY.discard(cache_key)
                    hit = _LIST_CACHE.get(cache_key)
                    if hit is not None:
                        wait_s = max(0.0, _REVALIDATE_MIN_AGE_S - (time.monotonic() - hit[0]))
                else:
                    _LIST_REFRESHING.discard(cache_key)
                    return
            if wait_s > 0.0:
                time.sleep(wait_s)

    threading.Thread(target=_worker, name=f"repopt-list-{win}", daemon=True).start()


def list_loops_and_repos(
    hermes_home: Path,
    *,
    window: str = "7d",
    force_refresh: bool = False,
    revalidate: bool = False,
) -> dict[str, Any]:
    """List configured `.repopt/` loops joined with Aurora lanes, Aurora-only lanes, and unconfigured repos."""
    global _CACHE_GEN
    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    win, win_hours = _normalize_window(window)
    cache_key = f"{home}|{win}"
    now = time.monotonic()
    if force_refresh:
        def refresh(_key):
            global _CACHE_GEN
            with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
                with _CACHE_LOCK:
                    _CACHE_GEN += 1
                    _LIST_CACHE.pop(cache_key, None)
                    for vk in [k for k in _VIEW_CACHE if k[0] == str(home)]:
                        # Keep SWR snapshots but expire their enrichment.
                        _VIEW_CACHE[vk] = (time.monotonic() - _TTL_S - 1, _VIEW_CACHE[vk][1])
                return _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)

        return _forced_list_reads().forced(cache_key, lambda: None, refresh)
    else:
        stale_hit: Optional[dict[str, Any]] = None
        with _CACHE_LOCK:
            hit = _LIST_CACHE.get(cache_key)
            if hit is not None:
                age = now - hit[0]
                if not revalidate and age < _TTL_S:
                    return hit[1]
                if age < _STALE_TTL_S:
                    stale_hit = hit[1]
        if stale_hit is not None:
            _schedule_list_refresh(home, repopt, win, win_hours, cache_key, revalidate=revalidate)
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
    background = bool(getattr(_BG_REFRESH, "active", False))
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

        def fetch_shared(path, timeout):
            try:
                return _aurora_cp().get(base_url, token, path, timeout=timeout)
            except Exception:
                log.debug("repopt_bridge: shared GET %s failed", path, exc_info=True)
                return None

        pool = _bridge_pool("_SHARED_CP_POOL", 3, "repopt-shared")
        pending = {path: pool.submit(fetch_shared, path, timeout) for path, timeout in (
            ("/v1/lanes", 6.0), ("/v1/asks", 4.0),
            *([("/v1/workers", 6.0)] if repopt is not None and discovered else []),
        )}
        for path, future in pending.items():
            response = future.result()
            if isinstance(response, dict):
                shared_cp_responses[path] = response
        try:
            resp = shared_cp_responses.get("/v1/lanes")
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
            asks_resp = shared_cp_responses.get("/v1/asks")
            if isinstance(asks_resp, dict):
                shared_cp_responses["/v1/asks"] = asks_resp
                asks_list = asks_resp.get("asks")
                if isinstance(asks_list, list):
                    for ask in asks_list:
                        if isinstance(ask, dict) and ask.get("status", "open") == "open" and (ask_lane := _ask_lane(ask)):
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
    deferred_stale_views: dict[str, dict[str, Any]] = {}

    if background and enrich_loops:
        # Pace expired SWR view recomputations across client-driven background passes so
        # 15+ lanes expiring together do not create a multi-second Python GIL herd in ui-api.
        # Sort by max(cached_ts, last_bg_attempt_ts) ascending so failing lanes rotate cleanly
        # without starving healthy expired lanes, and never self-requeue _LIST_DIRTY.
        now_mono = time.monotonic()
        home_key = str(home)
        budget = max(1, int(globals().get("_PORTFOLIO_BG_EXPIRED_BUDGET", 3)))
        expired_candidates: list[tuple[float, str, tuple[str, str, Optional[str]], dict[str, Any]]] = []
        with _CACHE_LOCK:
            for entry in loops:
                lname = str(entry.get("lane") or "").strip()
                if not lname:
                    continue
                vkey = (home_key, lname, None)
                hit = _VIEW_CACHE.get(vkey)
                if hit is None:
                    continue
                age = now_mono - hit[0]
                if _TTL_S <= age < _STALE_TTL_S:
                    last_touch = max(hit[0], _BG_VIEW_ATTEMPT_AT.get(vkey, 0.0))
                    expired_candidates.append((last_touch, lname, vkey, hit[1]))
            if len(expired_candidates) > budget:
                expired_candidates.sort(key=lambda item: (item[0], item[1]))
                for _, _, vkey, _ in expired_candidates[:budget]:
                    _BG_VIEW_ATTEMPT_AT[vkey] = now_mono
                for _, lname, _, cached_view in expired_candidates[budget:]:
                    deferred_stale_views[lname] = cached_view
            else:
                for _, _, vkey, _ in expired_candidates:
                    _BG_VIEW_ATTEMPT_AT[vkey] = now_mono

    if enrich_loops or fetch_extra_rmixes:
        def _enrich_one(entry: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, Any]], Optional[dict[str, Any]]]:
            lname = str(entry.get("lane") or "").strip()
            patch: dict[str, Any] = {}
            workers: list[dict[str, Any]] = []
            role_mix: Optional[dict[str, Any]] = None
            view_attempted_7d_role_mix = False
            try:
                deferred_view = deferred_stale_views.get(lname)
                view = deferred_view if deferred_view is not None else get_loop_view(
                    home,
                    lname,
                    _discovered=discovered,
                    _raw_lane=raw_aurora_lanes.get(lname),
                    _shared_responses=shared_cp_responses or None,
                )
                patch, workers = _extract_portfolio_telemetry(view, entry)
                patch["deck_view"] = _memoized_compact_loop_view((str(home), lname, None), view)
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

        pool = _bridge_pool("_PORTFOLIO_ENRICH_POOL", _PORTFOLIO_ENRICH_MAX_WORKERS, "repopt-enrich")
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
    llm_tpm_by_lane = _fetch_hermes_llm_lane_rates(home)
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
    for lname, llm_tpm in llm_tpm_by_lane.items():
        if llm_tpm > 0:
            tokens_per_min_by_lane[lname] = round(llm_tpm, 1)
            tokens_per_sec_by_lane[lname] = round(llm_tpm / 60.0, 1)

    loops_by_lane: dict[str, dict[str, Any]] = {}
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if lname:
            entry["tokens_per_sec"] = tokens_per_sec_by_lane.get(lname, 0.0)
            entry["tokens_per_min"] = tokens_per_min_by_lane.get(lname, 0.0)
            entry["needs_you"] = needs_you_by_lane.get(lname, 0)
            loops_by_lane[lname] = entry
            if lname in role_mix_by_lane:
                entry["role_mix"] = role_mix_by_lane[lname]

    aurora_lanes: dict[str, dict[str, Any]] = {}
    for name in sorted(raw_aurora_lanes):
        raw_ln = raw_aurora_lanes[name]
        summary = _lane_summary(raw_ln)
        aurora_entry: dict[str, Any] = {
            **raw_ln,
            **summary,
            "name": name,
            "lane": name,
            "has_loop": name in configured_lanes,
            "tokens_per_sec": tokens_per_sec_by_lane.get(name, 0.0),
            "tokens_per_min": tokens_per_min_by_lane.get(name, 0.0),
            "needs_you": needs_you_by_lane.get(name, 0),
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
            "paused": bool(src_counts.get("paused")),
            "max_concurrent_runs": raw_ln_dict.get("max_concurrent_runs"),
            "max_concurrent_runs_set_by": raw_ln_dict.get("max_concurrent_runs_set_by"),
            "max_concurrent_runs_reason": raw_ln_dict.get("max_concurrent_runs_reason"),
            "max_concurrent_runs_expires_at": raw_ln_dict.get("max_concurrent_runs_expires_at"),
            **policy_fields,
            **guardian_fields,
            **rmix,
            "needs_you": needs_you_by_lane.get(lname, 0),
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

    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if not lname:
            continue
        entry["health"] = dict(_lane_health(lname))
        drift = entry.get("backlog_drift")
        if isinstance(drift, dict):
            entry["health"]["backlog_drift"] = drift
            if drift.get("status") == "warn":
                if entry["health"].get("status") != "error":
                    entry["health"]["status"] = "warn"
                system_health.setdefault("alerts", []).append({
                    "id": f"backlog-drift:{lname}", "source": "backlog_drift",
                    "lane": lname, "severity": "warn", "title": f"Backlog drift on {lname}",
                    "detail": drift["recommendation"]["summary"],
                })
                system_health["degraded_count"] = len(system_health["alerts"])

    for name, a_entry in aurora_lanes.items():
        if not name:
            continue
        a_entry["health"] = _lane_health(name)

    lanes_without_loop = [aurora_lanes[name] for name in sorted(aurora_lanes) if name not in configured_lanes]

    for pm in project_role_mixes:
        lname = str(pm.get("lane") or "").strip()
        if lname:
            pm["health"] = _lane_health(lname)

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
    }
    with _CACHE_LOCK:
        if _CACHE_GEN == start_gen:
            _LIST_CACHE[cache_key] = (time.monotonic(), result)
    return result
