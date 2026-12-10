"""Repoptimizer bridge: saturation.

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

_RESTORE_CAP_RE = re.compile(r"\[restore_cap=(\d+)\]")
_LANE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
_SATURATE_TIMEOUT_S = 45.0


def _opt_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(val)
        return iv if iv >= 0 else None
    except (TypeError, ValueError):
        return None


def _extract_restore_cap(reason: Any) -> Optional[int]:
    if not isinstance(reason, str) or not reason:
        return None
    m = _RESTORE_CAP_RE.search(reason)
    if m is None:
        return None
    return _opt_nonneg_int(m.group(1))


def _count_md_backlog_dir(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    try:
        return sum(1 for p in directory.glob("*.md") if p.is_file() and p.name.lower() != "readme.md")
    except OSError:
        return 0


_EMPTY_BACKLOG: dict[str, Optional[int]] = {
    "ideas_count": None,
    "proposed_count": None,
    "active_specs_count": None,
}


def _count_local_repo_backlog(repo_dir: Optional[Path]) -> dict[str, Optional[int]]:
    if repo_dir is None:
        return dict(_EMPTY_BACKLOG)
    try:
        docs_dir = repo_dir / "docs"
        if not docs_dir.is_dir():
            return dict(_EMPTY_BACKLOG)
        return {
            "ideas_count": _count_md_backlog_dir(docs_dir / "ideas"),
            "proposed_count": _count_md_backlog_dir(docs_dir / "specs" / "proposed"),
            "active_specs_count": _count_md_backlog_dir(docs_dir / "specs" / "active"),
        }
    except OSError:
        return dict(_EMPTY_BACKLOG)


def _parse_manifest_concurrency_yaml(path: Path) -> dict[str, int]:
    """Minimal indentation-aware parser for top-level `concurrency:` scalar fields (no PyYAML)."""
    out: dict[str, int] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    in_conc = False
    conc_indent: Optional[int] = None
    for raw_line in text.splitlines():
        stripped = raw_line.split("#", 1)[0].rstrip()
        if not stripped.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        s = stripped.strip()
        if not in_conc:
            if indent == 0 and s == "concurrency:":
                in_conc = True
                conc_indent = None
            continue
        if indent == 0:
            break
        if conc_indent is None:
            conc_indent = indent
        if indent < conc_indent:
            break
        if indent == conc_indent and ":" in s:
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k in ("min_active_runs", "research_cap") and v:
                parsed = _opt_nonneg_int(v)
                if parsed is not None:
                    out[k] = parsed
    return out


def _read_manifest_concurrency(loop_entry: Optional[dict[str, Any]], repopt: Any) -> dict[str, Any]:
    if not isinstance(loop_entry, dict):
        return {}
    if isinstance(loop_entry.get("concurrency"), dict):
        return loop_entry["concurrency"]
    manifest_inline = loop_entry.get("manifest")
    if isinstance(manifest_inline, dict) and isinstance(manifest_inline.get("concurrency"), dict):
        return manifest_inline["concurrency"]
    raw_rp = loop_entry.get("repo_path")
    if not raw_rp:
        return {}
    repo_dir = Path(str(raw_rp)).expanduser()
    if repopt is not None:
        try:
            lr = _repopt_submod(repopt, "loop_registry")
            read_fn = getattr(lr, "read_manifest", None)
            if callable(read_fn):
                manifest, _ = read_fn(str(repo_dir))
                if isinstance(manifest, dict) and isinstance(manifest.get("concurrency"), dict):
                    return manifest["concurrency"]
        except Exception:
            pass
    for rel in (".repopt/repo-loop.yaml", ".hermes/repo-loop.yaml"):
        candidate = repo_dir / rel
        if candidate.is_file():
            parsed = _parse_manifest_concurrency_yaml(candidate)
            if parsed:
                return parsed
    return {}


def _compute_lane_saturation(
    *,
    running: int,
    ready: int,
    cap: Optional[int],
    paused: bool,
    missing_lane: bool,
    set_by: Optional[str],
    set_reason: Optional[str] = None,
    wm_entry: Optional[dict[str, Any]],
    manifest_conc: Optional[dict[str, Any]],
    repo_dir: Optional[Path] = None,
    has_loop: bool = True,
) -> dict[str, Any]:
    wm = wm_entry if isinstance(wm_entry, dict) else {}
    wm_sat = wm.get("saturation") if isinstance(wm.get("saturation"), dict) else {}
    m_conc = manifest_conc if isinstance(manifest_conc, dict) else {}

    min_active_runs = _opt_nonneg_int(wm_sat.get("min_active_runs"))
    if min_active_runs is None:
        min_active_runs = _opt_nonneg_int(m_conc.get("min_active_runs"))
    if min_active_runs is None:
        min_active_runs = 2

    research_cap = _opt_nonneg_int(wm_sat.get("research_cap"))
    if research_cap is None:
        research_cap = _opt_nonneg_int(m_conc.get("research_cap"))
    if research_cap is None:
        research_cap = 2

    starved = bool(not paused and not missing_lane and (running + ready) < min_active_runs)
    floor_met = bool(not paused and not missing_lane and (running + ready) >= min_active_runs)

    raw_main_state = str(wm.get("main_state") or "").strip().lower()
    reason_str = str(set_reason or "").strip()
    if raw_main_state:
        main_state: Optional[str] = raw_main_state
    elif "red_main_cap" in reason_str.lower():
        main_state = "red"
    else:
        main_state = None

    raw_tier = wm_sat.get("tier")
    if raw_tier is not None and str(raw_tier).strip():
        tier = str(raw_tier).strip()
    elif main_state == "red":
        tier = "fix_main"
    elif paused:
        tier = "paused"
    elif starved:
        tier = "ideate"
    else:
        tier = "build"

    set_by_str = str(set_by or "").strip()
    restore_cap = _extract_restore_cap(reason_str)
    burst_by_actor = set_by_str == "repopt:saturate" and (
        restore_cap is None or (cap is not None and cap > restore_cap)
    )
    wm_burst_fallback = (
        bool(wm_sat.get("burst_active"))
        and not set_by_str
        and "red_main_cap" not in reason_str.lower()
        and (restore_cap is None or cap is None or cap > restore_cap)
    )
    burst_active = burst_by_actor or wm_burst_fallback

    ideas_count = _opt_nonneg_int(wm_sat.get("ideas_count"))
    proposed_count = _opt_nonneg_int(wm_sat.get("proposed_count"))
    active_specs_count = _opt_nonneg_int(wm_sat.get("active_specs_count"))
    if (
        has_loop
        and repo_dir is not None
        and ideas_count is None
        and proposed_count is None
        and active_specs_count is None
    ):
        local_backlog = _count_local_repo_backlog(repo_dir)
        ideas_count = local_backlog["ideas_count"]
        proposed_count = local_backlog["proposed_count"]
        active_specs_count = local_backlog["active_specs_count"]

    utilization_pct = round((running / cap) * 100.0, 1) if (cap is not None and cap > 0) else None
    red_main_research_active = bool(has_loop and (main_state == "red" or tier == "fix_main") and research_cap > 0)

    return {
        "has_loop": bool(has_loop),
        "running": running,
        "ready": ready,
        "cap": cap,
        "utilization_pct": utilization_pct,
        "min_active_runs": min_active_runs,
        "research_cap": research_cap,
        "starved": starved,
        "floor_met": floor_met,
        "tier": tier,
        "main_state": main_state,
        "red_main_research_active": red_main_research_active,
        "burst_active": burst_active,
        "restore_cap": restore_cap,
        "set_by": set_by_str or None,
        "set_reason": reason_str or None,
        "ideas_count": ideas_count,
        "proposed_count": proposed_count,
        "active_specs_count": active_specs_count,
    }


def _count_newly_posted_lane_cards(rinfo: dict[str, Any]) -> int:
    added = 0
    for act in rinfo.get("actions") or ():
        if not isinstance(act, dict) or not act.get("executed"):
            continue
        kind = act.get("kind")
        if kind == "spawn_card":
            added += 1
        elif kind == "in_process_decompose":
            raw_posted = act.get("posted_count")
            if isinstance(raw_posted, int) and not isinstance(raw_posted, bool) and raw_posted > 0:
                added += raw_posted
    return added


def _format_saturate_error_detail(
    parsed: Optional[dict[str, Any]],
    stderr_str: str,
    stdout_str: str,
    rc: Any,
) -> str:
    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip():
            return err_val.strip()[:500]
    raw = (stderr_str or stdout_str or f"exit {rc}").strip()
    if len(raw) <= 500:
        return raw
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if lines:
        tail = " | ".join(lines[-4:])
        if tail:
            return tail[-500:]
    return raw[-500:]


def _merge_saturation_into_watch_status(
    hermes_home: Path,
    repos_map: dict[str, Any],
    *,
    fleet: Optional[dict[str, Any]] = None,
) -> None:
    """Best-effort atomic update of per-lane `saturation` in an existing `repopt-watch-main-status.json`."""
    if not isinstance(repos_map, dict) or not repos_map:
        return
    status_path = Path(hermes_home).expanduser() / "state" / "repopt-watch-main-status.json"
    try:
        if not status_path.is_file():
            return
        existing = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            return
        container_key = "repos" if isinstance(existing.get("repos"), dict) else ("lanes" if isinstance(existing.get("lanes"), dict) else None)
        if container_key is None:
            return
        container = dict(existing[container_key])
        changed = False
        unstarved_lanes: set[str] = set()
        now_iso = datetime.now(timezone.utc).isoformat()
        for lname, rinfo in repos_map.items():
            if not isinstance(rinfo, dict):
                continue
            prev_entry = container.get(lname)
            if isinstance(prev_entry, dict):
                next_entry = dict(prev_entry)
            else:
                next_entry = {
                    "lane": lname,
                    "repo": str(rinfo.get("repo") or ""),
                    "ok": True,
                    "action": "saturate",
                    "main_state": rinfo.get("main_state"),
                    "last_run_at": now_iso,
                }
            prev_sat = dict(next_entry["saturation"]) if isinstance(next_entry.get("saturation"), dict) else {}
            for k in (
                "min_active_runs",
                "research_cap",
                "starved",
                "tier",
                "burst_active",
                "ideas_count",
                "proposed_count",
                "active_specs_count",
            ):
                if k in rinfo and rinfo[k] is not None:
                    prev_sat[k] = rinfo[k]
            newly_added = _count_newly_posted_lane_cards(rinfo)
            if newly_added > 0 and prev_sat.get("starved"):
                run_n = int(rinfo.get("running") or 0)
                ready_n = int(rinfo.get("ready") or 0)
                floor_n = int(rinfo.get("min_active_runs") or prev_sat.get("min_active_runs") or 2)
                if (run_n + ready_n + newly_added) >= floor_n:
                    prev_sat["starved"] = False
                    unstarved_lanes.add(lname)
            elif prev_sat.get("starved") is False:
                unstarved_lanes.add(lname)
            next_entry["saturation"] = prev_sat
            container[lname] = next_entry
            changed = True
        if not changed:
            return
        updated_payload: dict[str, Any] = {**existing, container_key: container}
        if isinstance(fleet, dict):
            next_fleet = dict(fleet)
            if isinstance(next_fleet.get("starved_lanes"), list) and unstarved_lanes:
                next_fleet["starved_lanes"] = [
                    x for x in next_fleet["starved_lanes"] if str(x) not in unstarved_lanes
                ]
            updated_payload["fleet"] = next_fleet
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(status_path.parent),
                prefix=f".{status_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = tf.name
                tf.write(json.dumps(updated_payload, indent=2) + "\n")
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_path, status_path)
        except Exception:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        log.debug("repopt_bridge: failed merging saturation into %s", status_path, exc_info=True)


def run_loops_saturate(
    hermes_home: Path,
    payload: Optional[dict[str, Any]] = None,
    *,
    runner: Optional[Callable[[list[str], dict[str, str], float], Any]] = None,
) -> dict[str, Any]:
    """Run `repopt saturate <repo_paths...> --execute --json` for one lane or all watched repos."""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    raw_lane = payload.get("lane")
    lane_filter: Optional[str] = None
    if raw_lane is not None:
        if isinstance(raw_lane, bool) or not isinstance(raw_lane, str):
            raise ValueError("lane must be a string")
        cleaned_lane = raw_lane.strip()
        if cleaned_lane:
            if not _LANE_NAME_RE.fullmatch(cleaned_lane):
                raise ValueError(f"invalid lane '{cleaned_lane}'")
            lane_filter = cleaned_lane

    if "repo_path" in payload and payload["repo_path"] is not None:
        if not isinstance(payload["repo_path"], str):
            raise ValueError("repo_path must be a string")
    if "repo_paths" in payload and payload["repo_paths"] is not None:
        if not isinstance(payload["repo_paths"], list) or any(not isinstance(x, str) for x in payload["repo_paths"]):
            raise ValueError("repo_paths must be a list of strings")

    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")

    discovered = _discover_loops(home, repopt)
    watched_by_lane: dict[str, Path] = {}
    watched_lane_by_path: dict[Path, str] = {}
    watched_ordered: list[tuple[str, Path]] = []
    for lp in discovered:
        if not isinstance(lp, dict):
            continue
        lname = str(lp.get("lane") or "").strip()
        raw_rp = str(lp.get("repo_path") or "").strip()
        if not lname or not raw_rp:
            continue
        try:
            valid_dir = _validate_repopt_repo_dir(raw_rp)
        except ValueError:
            log.warning("repopt_bridge: skipping invalid discovered loop repo_path=%r for lane=%r", raw_rp, lname)
            continue
        if valid_dir not in watched_lane_by_path:
            watched_by_lane[lname] = valid_dir
            watched_lane_by_path[valid_dir] = lname
            watched_ordered.append((lname, valid_dir))

    repo_dirs: list[Path] = []
    target_lanes: list[str] = []

    raw_single_path = str(payload.get("repo_path") or "").strip() if isinstance(payload.get("repo_path"), str) else ""
    raw_multi_paths = payload.get("repo_paths") if isinstance(payload.get("repo_paths"), list) else None

    if raw_single_path or raw_multi_paths is not None:
        explicit_inputs = ([raw_single_path] if raw_single_path else []) + [
            str(x).strip() for x in (raw_multi_paths or []) if str(x).strip()
        ]
        if not explicit_inputs:
            raise ValueError("repo_paths must not be empty")
        for candidate in explicit_inputs:
            validated = _validate_repopt_repo_dir(candidate)
            matched_lname = watched_lane_by_path.get(validated)
            if matched_lname is None:
                raise ValueError(f"repository is not a registered watched loop: {validated}")
            if lane_filter and matched_lname != lane_filter:
                raise ValueError(f"repo_path {validated} belongs to lane '{matched_lname}', expected '{lane_filter}'")
            if validated not in repo_dirs:
                repo_dirs.append(validated)
                target_lanes.append(matched_lname)
    elif lane_filter is not None:
        matched_dir = watched_by_lane.get(lane_filter)
        if matched_dir is None:
            raise KeyError(f"unknown lane: {lane_filter}")
        repo_dirs.append(matched_dir)
        target_lanes.append(lane_filter)
    else:
        for lname, vdir in watched_ordered:
            repo_dirs.append(vdir)
            target_lanes.append(lname)

    if not repo_dirs:
        raise ValueError("no configured repopt repositories found")

    cmd: list[str] = [
        _find_repopt_bin(),
        "saturate",
        *[str(p) for p in repo_dirs],
        "--execute",
        "--json",
    ]

    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    cp_cfg = _cp_config(home)
    if cp_cfg is not None:
        cp_url, cp_token = cp_cfg
        cp_mod = _aurora_cp()
        if cp_url:
            env[cp_mod.URL_KEYS[0]] = cp_url
        if cp_token:
            env[cp_mod.TOKEN_KEYS[0]] = cp_token

    try:
        if runner is not None:
            proc = runner(cmd, env, _SATURATE_TIMEOUT_S)
        else:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=_SATURATE_TIMEOUT_S,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"repopt saturate timed out after {int(_SATURATE_TIMEOUT_S)}s") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("repopt CLI binary not found") from exc

    rc = getattr(proc, "returncode", 0)
    stdout_str = str(getattr(proc, "stdout", "") or "").strip()
    stderr_str = str(getattr(proc, "stderr", "") or "").strip()

    parsed: Optional[dict[str, Any]] = None
    if stdout_str:
        try:
            loaded = json.loads(stdout_str)
            if isinstance(loaded, dict):
                parsed = loaded
        except ValueError:
            parsed = None

    repos_map = parsed.get("repos") if isinstance(parsed, dict) and isinstance(parsed.get("repos"), dict) else {}
    fleet_obj = parsed.get("fleet") if isinstance(parsed, dict) and isinstance(parsed.get("fleet"), dict) else None
    if repos_map:
        _merge_saturation_into_watch_status(home, repos_map, fleet=fleet_obj)
        invalidate_cache()

    if isinstance(rc, int) and rc != 0:
        detail = _format_saturate_error_detail(parsed, stderr_str, stdout_str, rc)
        raise RuntimeError(f"repopt saturate failed: {detail}")

    if parsed is None:
        raise RuntimeError("repopt saturate returned invalid JSON output")

    if parsed.get("ok") is False:
        detail = _format_saturate_error_detail(parsed, stderr_str, stdout_str, rc)
        raise RuntimeError(f"repopt saturate failed: {detail}")

    if not repos_map:
        invalidate_cache()

    actions: list[dict[str, Any]] = []
    spawned_cards: list[dict[str, Any]] = []
    decomposed_specs: list[dict[str, Any]] = []
    decomposed_count = 0
    burst_actions: list[dict[str, Any]] = []
    for lname, rinfo in repos_map.items():
        if not isinstance(rinfo, dict):
            continue
        for act in rinfo.get("actions") or ():
            if not isinstance(act, dict):
                continue
            act_rec = {"lane": lname, **act}
            actions.append(act_rec)
            kind = act.get("kind")
            if kind == "spawn_card":
                spawned_cards.append(act_rec)
            elif kind == "in_process_decompose":
                decomposed_specs.append(act_rec)
                raw_posted = act.get("posted_count")
                if isinstance(raw_posted, int) and not isinstance(raw_posted, bool) and raw_posted > 0:
                    decomposed_count += raw_posted
            elif kind == "cap_burst":
                burst_actions.append(act_rec)

    return {
        "ok": True,
        "lane": lane_filter,
        "lanes": target_lanes,
        "repo_paths": [str(p) for p in repo_dirs],
        "spawned_cards": spawned_cards,
        "spawned_count": len(spawned_cards),
        "decomposed_specs": decomposed_specs,
        "decomposed_count": decomposed_count,
        "burst_actions": burst_actions,
        "actions": actions,
        "fleet": parsed.get("fleet"),
        "repos": repos_map,
        "plan": parsed,
    }


