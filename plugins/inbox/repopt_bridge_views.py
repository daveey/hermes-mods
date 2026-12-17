"""Repoptimizer bridge: views.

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

_VIEW_COMPACT_CACHE: dict[tuple[str, str, Optional[str]], tuple[dict[str, Any], dict[str, Any]]] = {}


def _memoized_compact_loop_view(cache_key: tuple[str, str, Optional[str]], view: dict[str, Any]) -> dict[str, Any]:
    if getattr(compact_loop_view, "__code__", None) is not _ORIG_COMPACT_LOOP_VIEW_CODE or not isinstance(view, dict):
        return compact_loop_view(view)
    with _CACHE_LOCK:
        cached = _VIEW_COMPACT_CACHE.get(cache_key)
        if cached is not None and cached[0] is view:
            return cached[1]
    projected = compact_loop_view(view)
    with _CACHE_LOCK:
        _VIEW_COMPACT_CACHE[cache_key] = (view, projected)
    return projected


def read_loop_view(home, lane, campaign=None, *, compact=True, refresh=False):
    """HTTP reads default to the Deck projection; refresh requests use SWR.

    Internal force_refresh remains synchronous for post-mutation callers.
    Explorer callers opt into the full document with compact=False.
    """
    kwargs = {"revalidate": True} if refresh else {}
    view = get_loop_view(home, lane, campaign_id=campaign, **kwargs)
    if not compact:
        return view
    lane_name = str(lane or "").strip()
    camp = str(campaign).strip() if campaign is not None and str(campaign).strip() else None
    cache_key = (str(Path(home).expanduser()), lane_name, camp)
    return _memoized_compact_loop_view(cache_key, view)


def compact_loop_view(view: dict[str, Any]) -> dict[str, Any]:
    """Copy the Lane Deck projection without explorer-only event/run documents.

    Never mutate the full cached view: the Loops explorer shares that cache.
    """
    omitted = {"commandDocuments", "chronology", "chronologyEvents", "skillRoiRuns", "harnessRoiRuns"}

    keep = {"cards", "groups", "dagNodes", "dagEdges", "rootBlockers", "metrics",
            "burnSeries", "role_timeline", "working_soon", "backlogDrift"}
    source_telemetry = view.get("telemetry")
    terminal = {"done", "settled", "completed"}
    source_cards = source_telemetry.get("cards", []) if isinstance(source_telemetry, dict) else []
    # Summarize terminal cards before copying: their detail is discarded below.
    # Keep the originals only for DAG status lookup; never mutate the full view.
    by_id = {str(card.get("id") or card.get("card_id")): card
             for card in source_cards if isinstance(card, dict)}
    done_by_group: dict[str, int] = {}
    for card in source_cards:
        if isinstance(card, dict) and card.get("st", card.get("status")) in terminal:
            group = str(card.get("ms") or card.get("milestone") or card.get("group") or "")
            done_by_group[group] = done_by_group.get(group, 0) + 1
    card_fields = {"id", "card_id", "title", "st", "status", "ms", "milestone", "group",
                   "wait", "unmet", "cbTripped", "cb_tripped", "circuit_breaker", "pr",
                   "wk", "worker", "rs", "sa", "rc", "mr", "deps", "blockKind", "block_kind",
                   "blockReason", "block_reason", "cc", "mc", "comment_count", "max_comments",
                   "run_count", "max_runs", "up", "updated_at", "working_session_id", "worker_session_id"}

    def project(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: ([{field: project(data) for field, data in card.items() if field in card_fields}
                           for card in item if isinstance(card, dict)
                           and card.get("st", card.get("status")) not in terminal]
                          if value is source_telemetry and key == "cards" and isinstance(item, list)
                          else project(item))
                    for key, item in value.items()
                    if key not in omitted and (value is not source_telemetry or key in keep)}
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    result = project(view)
    telemetry = result.get("telemetry")
    if isinstance(telemetry, dict):
        # Lane Deck uses these summaries only; kaizen, calibration and role ROI
        # drilldowns belong to the full explorer response.
        result["telemetry"] = {key: value for key, value in telemetry.items() if key in keep}
        for node in result["telemetry"].get("dagNodes", []):
            if not isinstance(node, dict) or node.get("status") or node.get("st"):
                continue
            for cid in [*(node.get("cardIds") or []), node.get("card_id"), node.get("id"), node.get("key")]:
                card = by_id.get(str(cid))
                if card:
                    node["status"] = card.get("st") or card.get("status")
                    break
        result["telemetry"]["settledByGroup"] = done_by_group
    return {**result, "compact": True}


_ORIG_COMPACT_LOOP_VIEW_CODE = compact_loop_view.__code__


def _schedule_view_refresh(
    home: Path,
    repopt: Any,
    lane_name: str,
    camp: Optional[str],
    cache_key: tuple[str, str, Optional[str]],
    *,
    revalidate: bool = False,
) -> None:
    with _CACHE_LOCK:
        if cache_key in _VIEW_REFRESHING:
            return
        if revalidate:
            hit = _VIEW_CACHE.get(cache_key)
            if hit is not None and (time.monotonic() - hit[0]) < _REVALIDATE_MIN_AGE_S:
                return
        _VIEW_REFRESHING.add(cache_key)

    def _worker() -> None:
        try:
            with _key_lock(_VIEW_INFLIGHT_LOCKS, cache_key):
                _compute_loop_view(home, repopt, lane_name, camp, cache_key)
        except Exception as exc:
            with _CACHE_LOCK:
                _VIEW_LAST_ERROR[cache_key] = str(exc) or exc.__class__.__name__
            log.warning("repopt_bridge: background view refresh failed for %s: %s", lane_name, exc)
        finally:
            with _CACHE_LOCK:
                _VIEW_REFRESHING.discard(cache_key)

    threading.Thread(target=_worker, name=f"repopt-view-{lane_name}", daemon=True).start()


def get_loop_view(
    hermes_home: Path,
    lane: str,
    campaign_id: Optional[str] = None,
    *,
    force_refresh: bool = False,
    revalidate: bool = False,
    _discovered: Optional[list[dict[str, Any]]] = None,
    _raw_lane: Optional[dict[str, Any]] = None,
    _shared_responses: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build or return cached RepoLoopView v2 for a lane (supports `missing_lane` fallback)."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    camp = str(campaign_id).strip() if campaign_id is not None and str(campaign_id).strip() else None

    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    cache_key = (str(home), lane_name, camp)
    # Only serve stale-while-revalidate for direct view reads; portfolio enrichment
    # passes _discovered/_raw_lane/_shared_responses and computes fresh inside its bounded pool.
    allow_stale = not force_refresh and _discovered is None and _raw_lane is None and _shared_responses is None
    now = time.monotonic()
    stale_hit: Optional[dict[str, Any]] = None
    stale_err: Optional[str] = None
    with _CACHE_LOCK:
        hit = _VIEW_CACHE.get(cache_key)
        if hit is not None:
            age = now - hit[0]
            if not force_refresh and not revalidate and age < _TTL_S:
                return hit[1]
            if allow_stale and age < _STALE_TTL_S:
                stale_hit = hit[1]
                stale_err = _VIEW_LAST_ERROR.get(cache_key)

    if repopt is None:
        if stale_hit is not None:
            if stale_err:
                return {**stale_hit, "view_stale": True, "view_stale_error": stale_err}
            return stale_hit
        raise RuntimeError("repoptimizer is not available")

    if stale_hit is not None:
        _schedule_view_refresh(home, repopt, lane_name, camp, cache_key, revalidate=revalidate)
        if stale_err:
            return {**stale_hit, "view_stale": True, "view_stale_error": stale_err}
        return stale_hit

    with _key_lock(_VIEW_INFLIGHT_LOCKS, cache_key):
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _VIEW_CACHE.get(cache_key)
            if not force_refresh and hit is not None and (now - hit[0]) < _TTL_S:
                return hit[1]
        return _compute_loop_view(
            home,
            repopt,
            lane_name,
            camp,
            cache_key,
            _discovered=_discovered,
            _raw_lane=_raw_lane,
            _shared_responses=_shared_responses,
        )


def _prefetch_view_getter(getter, lane_name, pool):
    """Overlap fixed CP reads once the lane is known; leave dynamic paging alone.

    Request-local only: no cross-home/token cache, stale writes or cached failures.
    Match the complete query, so different windows/limits always reach CP.
    """
    futures = {}
    started = False

    def key(path, params):
        return path, json.dumps(params or {}, sort_keys=True)

    def get(path, params=None):
        nonlocal started
        future = futures.get(key(path, params))
        result = future.result() if future is not None else getter(path, params)
        if not started and path == "/v1/lanes" and not params:
            started = True
            lanes = result.get("lanes", []) if isinstance(result, dict) else []
            if any(isinstance(row, dict) and row.get("name") == lane_name for row in lanes):
                for target, query in (
                    (f"/v1/lanes/{lane_name}/situational-slug", None),
                    (f"/v1/lanes/{lane_name}/dependencies", {"limit": 5000}),
                    ("/v1/asks", {"lane": lane_name, "limit": 500}),
                    ("/v1/workers", None),
                    (f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/role-telemetry", None),
                    ("/v1/cards", {"lane": lane_name, "include_terminal": "true",
                                   "order": "updated_desc", "limit": 500, "offset": 0,
                                   "view": "summary"}),
                ):
                    futures[key(target, query)] = pool.submit(getter, target, query)
        return result

    return get


def _compute_loop_view(
    home: Path,
    repopt: Any,
    lane_name: str,
    camp: Optional[str],
    cache_key: tuple[str, str, Optional[str]],
    *,
    _discovered: Optional[list[dict[str, Any]]] = None,
    _raw_lane: Optional[dict[str, Any]] = None,
    _shared_responses: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    with _CACHE_LOCK:
        start_gen = _CACHE_GEN
    discovered = _discovered if _discovered is not None else _discover_loops(home, repopt)
    matched_loop = next((lp for lp in discovered if lp.get("lane") == lane_name), None)
    matched_path: Optional[Path] = None
    if matched_loop and matched_loop.get("repo_path"):
        cand = Path(str(matched_loop["repo_path"])).expanduser().resolve()
        if cand.is_dir():
            matched_path = cand

    cp_cfg = _cp_config(home)
    base_url = cp_cfg[0] if cp_cfg else None
    token = cp_cfg[1] if cp_cfg else None
    getter = _cp_getter(base_url, token) if base_url and token is not None else None
    rt_path = f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/role-telemetry"

    captured_lane: dict[str, Any] = {}
    captured_cards: dict[str, dict[str, Any]] = {}
    if isinstance(_raw_lane, dict):
        captured_lane["lane"] = _raw_lane
    if getter is not None:
        _orig_getter = getter

        def _capturing_getter(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
            if _shared_responses and path in _shared_responses:
                if not params:
                    res = _shared_responses[path]
                elif path == "/v1/asks" and isinstance(_shared_responses[path], dict):
                    shared_asks = _shared_responses[path]
                    raw_list = shared_asks.get("asks") if isinstance(shared_asks.get("asks"), list) else []
                    want_lane = str(params.get("lane") or "").strip()
                    filtered = (
                        [a for a in raw_list if isinstance(a, dict) and _ask_lane(a) == want_lane]
                        if want_lane
                        else list(raw_list)
                    )
                    lim = _opt_nonneg_int(params.get("limit"))
                    if lim is not None and lim > 0:
                        filtered = filtered[:lim]
                    res = {**shared_asks, "asks": filtered, **({"lane": want_lane} if want_lane else {})}
                else:
                    res = _orig_getter(path, params=params)
            else:
                res = _orig_getter(path, params=params)
            if path == "/v1/cards" and isinstance(res, dict):
                for row in res.get("cards") or []:
                    if isinstance(row, dict) and row.get("id"):
                        captured_cards[str(row["id"])] = row
            if path == "/v1/lanes" and isinstance(res, dict) and "lane" not in captured_lane:
                for item in res.get("lanes") or ():
                    if isinstance(item, dict) and str(item.get("name") or "").strip() == lane_name:
                        captured_lane["lane"] = item
                        break
            elif path == rt_path and isinstance(res, dict) and (not params or params.get("window_hours") in (None, 168)):
                captured_lane["role_telemetry"] = res
            return res

        getter = _capturing_getter

    loop_view = _repopt_submod(repopt, "loop_view")
    # The upstream collector consumes these independent reads sequentially.
    # Keep paging, fallback and optional-read error handling in that collector:
    # futures raise only when the original call site consumes their result.
    pool = _bridge_pool("_CP_PREFETCH_POOL", 4, "repopt-cp") if getter else None
    parallel_getter = _prefetch_view_getter(getter, lane_name, pool) if getter else None
    try:
        view = loop_view.build_unified_view(
            parallel_getter,
            lane_name,
            loop=matched_loop,
            repo_dir=matched_path,
            cp_url=base_url,
            cp_token=token,
            campaign_id=camp,
        )
    except loop_view.LaneNotFound as exc:
        raise KeyError(f"unknown lane: {lane_name}") from exc

    if base_url and token is not None and isinstance(view, dict) and view.get("lane_status") != "missing_lane":
        if "lane" not in captured_lane:
            try:
                lanes_resp = _aurora_cp().get(base_url, token, "/v1/lanes", timeout=6.0)
                if isinstance(lanes_resp, dict):
                    for item in lanes_resp.get("lanes") or ():
                        if isinstance(item, dict) and str(item.get("name") or "").strip() == lane_name:
                            captured_lane["lane"] = item
                            break
            except Exception:
                log.debug("repopt_bridge: GET /v1/lanes fallback failed for %s", lane_name, exc_info=True)

        tel = view.setdefault("telemetry", {})
        if isinstance(tel, dict):
            policy_fields = _extract_role_policy(captured_lane.get("lane"))
            rr_obj = tel.get("rolesAndRoi")
            if not isinstance(rr_obj, dict):
                rr_obj = {}
                tel["rolesAndRoi"] = rr_obj
            rr_obj.update(policy_fields)

            if "role_telemetry" in captured_lane:
                role_mix = _normalize_role_mix(captured_lane["role_telemetry"])
                if isinstance(role_mix, dict):
                    role_mix["window"] = "7d"
                    role_mix["window_hours"] = 168
            else:
                role_mix = _fetch_lane_role_mix(base_url, token, lane_name)
            if role_mix is not None:
                tel["roleMix"] = role_mix
                if isinstance(role_mix.get("role_roi"), dict):
                    rr_obj["role_roi"] = role_mix["role_roi"]
                else:
                    rr_obj.setdefault("role_roi", None)
                raw_list = rr_obj.get("byRole")
                if isinstance(raw_list, list):
                    by_name = {r["role"]: r for r in role_mix.get("by_role", [])}
                    seen_roles: set[str] = set()
                    for row in raw_list:
                        if isinstance(row, dict) and row.get("role") in by_name:
                            seen_roles.add(str(row["role"]))
                            src = by_name[row["role"]]
                            row.setdefault("tokens", src["tokens"])
                            row.setdefault("active_minutes", src["active_minutes"])
                            row.setdefault("completed", src["completed_runs"])
                            row.setdefault("time_pct", src["time_pct"])
                            row.setdefault("tokens_pct", src["tokens_pct"])
                            row.setdefault("cost_pct", src["cost_pct"])
                            row.setdefault("series", src["series"])
                    for rname, src in by_name.items():
                        if rname not in seen_roles:
                            raw_list.append({
                                "role": rname,
                                "runs": src["runs"],
                                "completed": src["completed_runs"],
                                "active_minutes": src["active_minutes"],
                                "tokens": src["tokens"],
                                "cost_usd": src["cost_usd"],
                                "time_pct": src["time_pct"],
                                "tokens_pct": src["tokens_pct"],
                                "cost_pct": src["cost_pct"],
                                "series": src["series"],
                            })
            else:
                rr_obj.setdefault("role_roi", None)

    if isinstance(view, dict):
        raw_ln_obj = captured_lane.get("lane") if isinstance(captured_lane.get("lane"), dict) else {}
        ln_summary = _lane_summary(raw_ln_obj if raw_ln_obj else None)
        wm_health = _collect_watch_main_health(home, time.time())
        wm_lanes = wm_health.get("lanes") if isinstance(wm_health.get("lanes"), dict) else {}
        wm_entry = wm_lanes.get(lane_name) if isinstance(wm_lanes.get(lane_name), dict) else None
        is_missing = str(view.get("lane_status") or "") == "missing_lane"
        header_obj = view.get("header") if isinstance(view.get("header"), dict) else {}
        conc_obj = header_obj.get("concurrency") if isinstance(header_obj.get("concurrency"), dict) else None
        tel_obj = view.get("telemetry") if isinstance(view.get("telemetry"), dict) else {}
        metrics_obj = tel_obj.get("metrics") if isinstance(tel_obj.get("metrics"), dict) else {}

        eff_running = (
            ln_summary["running"]
            if raw_ln_obj
            else int(
                (conc_obj or {}).get("running")
                or (conc_obj or {}).get("active")
                or metrics_obj.get("running")
                or 0
            )
        )
        eff_cap = _opt_nonneg_int(
            raw_ln_obj.get("max_concurrent_runs")
            if raw_ln_obj
            else (conc_obj or {}).get("max")
        )
        eff_set_by = raw_ln_obj.get("max_concurrent_runs_set_by") or (conc_obj or {}).get("set_by")
        eff_set_reason = raw_ln_obj.get("max_concurrent_runs_reason") or (conc_obj or {}).get("reason")
        eff_expires_at = raw_ln_obj.get("max_concurrent_runs_expires_at") or (conc_obj or {}).get("expires_at")

        if not isinstance(conc_obj, dict) and not is_missing and isinstance(view.get("header"), dict) and raw_ln_obj:
            conc_obj = {"running": eff_running, "max": eff_cap}
            view["header"]["concurrency"] = conc_obj
        if isinstance(conc_obj, dict):
            if eff_set_by is not None:
                conc_obj.setdefault("set_by", eff_set_by)
            if eff_set_reason is not None:
                conc_obj["reason"] = eff_set_reason
            if eff_expires_at is not None:
                conc_obj["expires_at"] = eff_expires_at

        raw_lane_obj = captured_lane.get("lane")
        guardian_fields = _extract_guardian(raw_lane_obj)
        view["guardian"] = dict(guardian_fields)
        if isinstance(view.get("lane_summary"), dict):
            view["lane_summary"].update(guardian_fields)
        else:
            view["lane_summary"] = _lane_summary(raw_lane_obj)

    if isinstance(view, dict):
        _enrich_pending_idea_approvals(view, matched_path)
        _lane_controls().enrich_view(view, captured_lane.get("lane") or {}, wm_entry=wm_entry)
        _project_backlog_drift(view, captured_lane.get("lane") or {}, list(captured_cards.values()))
    with _CACHE_LOCK:
        _VIEW_LAST_ERROR.pop(cache_key, None)
        if _CACHE_GEN == start_gen:
            _VIEW_CACHE[cache_key] = (time.monotonic(), view)
    return view


_FRONTMATTER_BLOCK_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", flags=re.S)
_FRONTMATTER_KV_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def _parse_idea_markdown_details(raw_text: str) -> dict[str, Any]:
    """Extract frontmatter scalar metadata, 1-line summary, and structured H2/H3 sections from an idea/spec doc."""
    meta: dict[str, str] = {}
    body = raw_text
    m = _FRONTMATTER_BLOCK_RE.match(raw_text)
    if m:
        for line in m.group(1).splitlines():
            km = _FRONTMATTER_KV_RE.match(line)
            if km:
                val = km.group(2).strip().strip('"').strip("'")
                if val and val.lower() not in ("null", "none", "~"):
                    meta[km.group(1)] = val
        body = raw_text[m.end():]

    # Strip leading `# Title` line so expanded body does not repeat the card header
    body_stripped = re.sub(r"\A\s*#\s+[^\r\n]+(?:\r?\n)+", "", body).strip()

    sections: list[dict[str, str]] = []
    preamble_lines: list[str] = []
    cur_heading: str | None = None
    cur_lines: list[str] = []
    for line in body_stripped.splitlines():
        hm = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if hm:
            if cur_heading is not None:
                sec_body = "\n".join(cur_lines).strip()
                if sec_body:
                    sections.append({"heading": cur_heading, "body": sec_body[:2400]})
            cur_heading = hm.group(2).strip()
            cur_lines = []
        else:
            if cur_heading is None:
                preamble_lines.append(line)
            else:
                cur_lines.append(line)
    if cur_heading is not None:
        sec_body = "\n".join(cur_lines).strip()
        if sec_body:
            sections.append({"heading": cur_heading, "body": sec_body[:2400]})

    preamble = "\n".join(preamble_lines).strip()
    if preamble and sections:
        sections.insert(0, {"heading": "Context", "body": preamble[:1200]})
    elif preamble and not sections:
        sections.append({"heading": "Details", "body": preamble[:3600]})

    summary_src = preamble or (sections[0]["body"] if sections else "")
    first_para = ""
    for para in re.split(r"\n\s*\n", summary_src):
        clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", para).strip()
        clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
        clean = re.sub(r"`([^`]+)`", r"\1", clean)
        clean = re.sub(r"(?:^|\n)\s*-\s+", " · ", clean).lstrip(" ·")
        clean = re.sub(r"\s+", " ", clean).strip()
        if clean:
            first_para = clean[:220]
            break

    out: dict[str, Any] = {
        "summary": first_para,
        "body_markdown": body_stripped[:6000],
        "sections": sections[:10],
    }
    for k in ("priority", "issue", "source", "created"):
        if k in meta:
            out[k] = meta[k]
    return out


def _enrich_pending_idea_approvals(view: dict[str, Any], repo_dir: Path | None) -> None:
    """Attach markdown sections, summary, and frontmatter metadata to pending_idea_approvals items."""
    if repo_dir is None or not repo_dir.is_dir():
        return
    items = view.get("pending_idea_approvals")
    if not isinstance(items, list) or not items:
        return
    try:
        resolved_root = repo_dir.resolve()
    except OSError:
        return
    allowed_parents = {
        (resolved_root / "docs" / "ideas").resolve(),
        (resolved_root / "docs" / "specs" / "proposed").resolve(),
    }
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("body_markdown") or item.get("sections"):
            continue
        rel = str(item.get("file") or item.get("path") or item.get("spec_file") or "").strip().replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/") or not rel.endswith(".md") or rel.rsplit("/", 1)[-1].lower() == "readme.md":
            continue
        cand = resolved_root / rel
        if "/" not in rel:
            for par in allowed_parents:
                alt = par / rel
                if not alt.is_symlink() and alt.is_file():
                    cand = alt
                    break
        try:
            if cand.is_symlink() or not cand.is_file() or cand.resolve().parent not in allowed_parents:
                continue
            raw_txt = cand.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        details = _parse_idea_markdown_details(raw_txt)
        for k, v in details.items():
            if v and not item.get(k):
                item[k] = v
