"""Repoptimizer bridge: health.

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

_WATCH_MAIN_STALE_S = 600.0
_CRON_DEFAULT_INTERVAL_MIN = 120
_CRON_STALE_MULTIPLIER = 2.5
_GATEWAY_CRASH_UPTIME_S = 120.0
_GATEWAY_CRASH_RESTARTS = 5
_GATEWAY_DEGRADED_RESTARTS = 10
_SYSTEMD_WDAY_RE = re.compile(r"^[A-Za-z]{3}\s+")


def _parse_timestamp_epoch(val: Any) -> Optional[float]:
    """Parse an ISO8601 string, systemd timestamp string, or numeric epoch into UTC epoch seconds."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if fval > 0 else None
    raw = str(val).strip()
    if not raw:
        return None
    # Fast path: ISO8601
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    # Systemd timestamp e.g. "Sun 2026-12-06 16:10:00 UTC" or "2026-12-06 16:10:00 +0000"
    cleaned = _SYSTEMD_WDAY_RE.sub("", raw)
    for suffix, tz in ((" UTC", timezone.utc), (" GMT", timezone.utc)):
        if cleaned.endswith(suffix):
            try:
                dt = datetime.strptime(cleaned[: -len(suffix)].strip(), "%Y-%m-%d %H:%M:%S")
                return dt.replace(tzinfo=tz).timestamp()
            except ValueError:
                pass
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            if dt.tzinfo is None:
                return dt.timestamp()
            return dt.timestamp()
        except ValueError:
            pass
    # Strip trailing non-UTC tz abbreviation (e.g. PST/PDT) as local wall-clock fallback
    parts = cleaned.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isalpha() and 2 <= len(parts[1]) <= 5:
        try:
            return datetime.strptime(parts[0].strip(), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            pass
    return None


_BACKLOG_DRIFT_STALL_S = 2 * 3600
_BACKLOG_DRIFT_CARDS_24H = 10
_BACKLOG_DRIFT_TOKENS_PER_MIN = 100_000


def _backlog_drift_health(
    lane: dict[str, Any], cards: list[dict[str, Any]], *,
    closed_24h: Any = None, tokens_per_min: Any = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Read-only heuristic: busy discovery beside a neglected priority card.

    Lane closures are a churn proxy, not a claim that each closure was created
    by discover. Require an enabled discover dial; missing observations never
    imply a stall. Explicit progress time takes precedence over bookkeeping
    updates (e.g. renewing a stale wait). No heartbeat counts as progress.
    """
    import math

    def number(value):
        try:
            result = float(value) if not isinstance(value, bool) else 0.0
            return result if math.isfinite(result) and result >= 0 else 0.0
        except (TypeError, ValueError, OverflowError):
            return 0.0

    now_ts = time.time() if now is None else now
    policy = lane.get("effective_role_policy") or lane.get("role_policy") or {}
    dials = policy.get("dials", policy) if isinstance(policy, dict) else {}
    enabled = isinstance(dials, dict) and str(dials.get("discover")) in {"low", "med", "high"}
    closures = number(closed_24h)
    burn = number(tokens_per_min)
    busy = closures >= _BACKLOG_DRIFT_CARDS_24H or burn >= _BACKLOG_DRIFT_TOKENS_PER_MIN
    stalled = []
    for row in cards:
        if not isinstance(row, dict):
            continue
        if row.get("lane") and lane.get("name") and row["lane"] != lane["name"]:
            continue
        if str(row.get("status") or "").lower() not in {"ready", "running", "blocked", "scheduled", "review", "waiting"}:
            continue
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        important = (
            row.get("flagship") is True or meta.get("flagship") is True
            or number(row.get("priority")) >= 2
            or bool(re.search(r"\b(flagship|pilot|priority)\b", str(row.get("title") or ""), re.I))
        )
        if not important:
            continue
        progress = _parse_timestamp_epoch(row.get("last_progress_at") or meta.get("last_progress_at"))
        if progress is None:
            progress = _parse_timestamp_epoch(row.get("updated_at"))
        if progress is None or not math.isfinite(progress):
            continue
        age = now_ts - progress
        if age > _BACKLOG_DRIFT_STALL_S:
            stalled.append({"card_id": row.get("id"), "title": row.get("title"),
                            "status": row.get("status"), "stalled_s": round(age)})
    stalled.sort(key=lambda row: (-row["stalled_s"], str(row["card_id"])))
    active = enabled and busy and bool(stalled)
    return {
        "status": "warn" if active else "ok",
        "discover_enabled": enabled,
        "closed_24h": closures,
        "tokens_per_min": burn,
        "stalled_cards": stalled if active else [],
        "recommendation": ({
            "id": "backlog-drift",
            "summary": "Pause discover and address the stalled flagship/priority card before adding backlog.",
            "role_policy_patch": {"discover": "off"},
        } if active else None),
    }


def _fmt_age_short(age_s: Optional[float]) -> str:
    if age_s is None or age_s < 0:
        return ""
    if age_s < 60:
        return f"{int(age_s)}s"
    if age_s < 3600:
        return f"{int(age_s // 60)}m"
    if age_s < 86400:
        return f"{int(age_s // 3600)}h"
    return f"{int(age_s // 86400)}d"


def _collect_watch_main_health(hermes_home: Path, now_ts: float) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "present": False,
        "updated_at": None,
        "age_s": None,
        "stale": False,
        "error": None,
        "lanes": {},
    }
    status_path = hermes_home / "state" / "repopt-watch-main-status.json"
    try:
        if not status_path.is_file():
            return empty
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return empty
    except Exception:
        log.debug("repopt_bridge: failed reading %s", status_path, exc_info=True)
        return empty

    updated_at_raw = raw.get("updated_at") or raw.get("last_run_at") or raw.get("timestamp")
    top_ts = _parse_timestamp_epoch(updated_at_raw)
    if top_ts is None:
        try:
            top_ts = status_path.stat().st_mtime
        except OSError:
            top_ts = None
    updated_at_str = str(updated_at_raw).strip() if updated_at_raw is not None and str(updated_at_raw).strip() else None
    age_s = round(max(0.0, now_ts - top_ts), 1) if top_ts is not None else None
    top_stale = bool(age_s is not None and age_s > _WATCH_MAIN_STALE_S)
    top_error = str(raw["error"]).strip() if raw.get("error") else None

    raw_lanes = raw.get("repos")
    if raw_lanes is None:
        raw_lanes = raw.get("lanes")
    lane_items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw_lanes, dict):
        for lname, entry in raw_lanes.items():
            if isinstance(entry, dict) and str(lname or "").strip():
                lane_items.append((str(lname).strip(), entry))
    elif isinstance(raw_lanes, list):
        for entry in raw_lanes:
            if isinstance(entry, dict):
                lname = str(entry.get("lane") or "").strip()
                if lname:
                    lane_items.append((lname, entry))

    lanes_out: dict[str, dict[str, Any]] = {}
    for lname, entry in lane_items:
        err_raw = entry.get("error")
        err_str = str(err_raw).strip() if err_raw else None
        raw_ok = entry.get("ok")
        ok = bool(raw_ok) if raw_ok is not None else (not bool(err_str))
        last_run_raw = entry.get("last_run_at") or entry.get("updated_at") or updated_at_str
        last_run_at = str(last_run_raw).strip() if last_run_raw is not None and str(last_run_raw).strip() else None
        last_ok_raw = entry.get("last_ok_at") or entry.get("last_success_at")
        if last_ok_raw is not None and str(last_ok_raw).strip():
            last_ok_at: Optional[str] = str(last_ok_raw).strip()
        elif ok:
            last_ok_at = last_run_at
        else:
            last_ok_at = None
        lane_ts = _parse_timestamp_epoch(last_run_at)
        lane_age_s = round(max(0.0, now_ts - lane_ts), 1) if lane_ts is not None else age_s
        lane_stale = bool(top_stale or (lane_age_s is not None and lane_age_s > _WATCH_MAIN_STALE_S))
        try:
            consec = int(entry.get("consecutive_errors") or 0)
        except (TypeError, ValueError):
            consec = 0
        if (not ok or err_str) and consec == 0:
            consec = 1
        lanes_out[lname] = {
            "ok": ok,
            "action": str(entry["action"]).strip() if entry.get("action") else None,
            "main_state": str(entry["main_state"]).strip() if entry.get("main_state") else None,
            "sha": str(entry["sha"]).strip() if entry.get("sha") else None,
            "red_since": str(entry["red_since"]).strip() if entry.get("red_since") else None,
            "error": err_str,
            "consecutive_errors": max(0, consec),
            "last_run_at": last_run_at,
            "last_ok_at": last_ok_at,
            "age_s": lane_age_s,
            "stale": lane_stale,
        }

    return {
        "present": True,
        "updated_at": updated_at_str,
        "age_s": age_s,
        "stale": top_stale,
        "error": top_error,
        "lanes": lanes_out,
    }


def _is_cron_status_ok(status: Any) -> bool:
    return str(status or "").strip().lower() in ("ok", "success", "succeeded", "completed", "passed")


def _is_cron_delivery_warning(status: Any) -> bool:
    low = str(status or "").strip().lower()
    return (
        low == "delivery_failed"
        or low.startswith("ran, but")
        or low.startswith("finished; delivery")
    )


def _collect_cron_manager_health(hermes_home: Path, now_ts: float) -> dict[str, dict[str, Any]]:
    cron_dir = hermes_home / "cron"
    jobs_path = cron_dir / "jobs.json"
    if not jobs_path.is_file():
        return {}
    try:
        raw = json.loads(jobs_path.read_text(encoding="utf-8"))
    except Exception:
        log.debug("repopt_bridge: failed reading %s", jobs_path, exc_info=True)
        return {}

    if isinstance(raw, dict):
        jobs_list = raw.get("jobs") if isinstance(raw.get("jobs"), list) else []
    elif isinstance(raw, list):
        jobs_list = raw
    else:
        jobs_list = []

    out: dict[str, dict[str, Any]] = {}

    for job in jobs_list:
        if not isinstance(job, dict):
            continue
        job_name = str(job.get("name") or "").strip()
        job_id = str(job.get("id") or job.get("job_id") or job_name).strip()
        prefix = "repo-manager-"
        lane = ""
        if job_name.lower().startswith(prefix):
            lane = job_name[len(prefix):].strip()
        elif job_id.lower().startswith(prefix):
            lane = job_id[len(prefix):].strip()
        if not lane:
            continue

        enabled = bool(job.get("enabled", True))
        if "enabled" not in job and str(job.get("state") or "").strip().lower() in ("paused", "disabled", "completed"):
            enabled = False

        sched = job.get("schedule") if isinstance(job.get("schedule"), dict) else {}
        interval_min: float = float(_CRON_DEFAULT_INTERVAL_MIN)
        raw_min = sched.get("minutes") if sched.get("minutes") is not None else sched.get("interval_minutes")
        if raw_min is not None:
            try:
                parsed_min = float(raw_min)
                if parsed_min > 0:
                    interval_min = parsed_min
            except (TypeError, ValueError):
                pass
        elif sched.get("seconds") is not None:
            try:
                parsed_sec = float(sched["seconds"])
                if parsed_sec > 0:
                    interval_min = parsed_sec / 60.0
            except (TypeError, ValueError):
                pass

        last_status_raw = job.get("last_status")
        last_status = str(last_status_raw).strip().lower() if last_status_raw is not None and str(last_status_raw).strip() else None
        last_run_raw = job.get("last_run_at")
        last_run_at = str(last_run_raw).strip() if last_run_raw is not None and str(last_run_raw).strip() else None
        last_success_raw = job.get("last_success_at") or job.get("last_ok_at")
        last_success_at: Optional[str] = (
            str(last_success_raw).strip()
            if last_success_raw is not None and str(last_success_raw).strip()
            else None
        )
        last_error_raw = job.get("last_error")
        if not last_error_raw and isinstance(job.get("last_failure"), dict) and last_status not in ("ok", "success"):
            last_error_raw = job["last_failure"].get("detail") or job["last_failure"].get("error")
        last_error = str(last_error_raw).strip() if last_error_raw else None

        try:
            consec_failures = int(
                job.get("consecutive_failures")
                if job.get("consecutive_failures") is not None
                else (job.get("failure_streak") or 0)
            )
        except (TypeError, ValueError):
            consec_failures = 0
        consec_failures = max(0, consec_failures)

        delivery_warn = _is_cron_delivery_warning(last_status)
        if last_success_at is None and last_run_at and (_is_cron_status_ok(last_status) or delivery_warn):
            last_success_at = last_run_at

        if last_status is not None and not _is_cron_status_ok(last_status) and not delivery_warn and consec_failures == 0:
            consec_failures = 1
        if delivery_warn and consec_failures == 0:
            last_error = str(last_status_raw).strip() if last_status_raw else "delivery_failed"

        last_run_ts = _parse_timestamp_epoch(last_run_at)
        last_success_ts = _parse_timestamp_epoch(last_success_at)
        last_run_age_s = round(max(0.0, now_ts - last_run_ts), 1) if last_run_ts is not None else None
        if last_success_ts is not None:
            last_success_age_s: Optional[float] = round(max(0.0, now_ts - last_success_ts), 1)
        else:
            last_success_age_s = last_run_age_s

        stale_threshold_s = interval_min * 60.0 * _CRON_STALE_MULTIPLIER
        stale = bool(
            enabled
            and (
                consec_failures >= 1
                or (last_success_age_s is not None and last_success_age_s > stale_threshold_s)
            )
        )

        out[lane] = {
            "job_id": job_id,
            "job_name": job_name or f"repo-manager-{lane}",
            "enabled": enabled,
            "interval_minutes": int(interval_min) if float(interval_min).is_integer() else round(interval_min, 1),
            "last_status": last_status,
            "last_run_at": last_run_at,
            "last_success_at": last_success_at,
            "last_run_age_s": last_run_age_s,
            "last_success_age_s": last_success_age_s,
            "last_error": last_error,
            "consecutive_failures": consec_failures,
            "stale": stale,
            "delivery_warning": delivery_warn,
        }

    return out


def _collect_gateway_health(*, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """Lightweight 30s-cached systemd health probe for `hermes-gateway.service` (Linux only)."""
    global _GATEWAY_HEALTH_CACHE
    if not sys.platform.startswith("linux"):
        return None
    mono_now = time.monotonic()
    if now is None:
        with _CACHE_LOCK:
            if _GATEWAY_HEALTH_CACHE is not None and (mono_now - _GATEWAY_HEALTH_CACHE[0]) < _GATEWAY_HEALTH_TTL_S:
                return _GATEWAY_HEALTH_CACHE[1]

    now_ts = time.time() if now is None else float(now)
    result: Optional[dict[str, Any]] = None
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                "hermes-gateway.service",
                "-p",
                "ActiveState",
                "-p",
                "SubState",
                "-p",
                "NRestarts",
                "-p",
                "ActiveEnterTimestamp",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            props: dict[str, str] = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            active_state = props.get("ActiveState") or "unknown"
            sub_state = props.get("SubState") or "unknown"
            try:
                n_restarts = int(props.get("NRestarts") or 0)
            except (TypeError, ValueError):
                n_restarts = 0
            enter_raw = props.get("ActiveEnterTimestamp") or ""
            enter_ts = _parse_timestamp_epoch(enter_raw)
            uptime_s = round(max(0.0, now_ts - enter_ts), 1) if enter_ts is not None else None
            crash_looping = bool(
                (uptime_s is not None and uptime_s < _GATEWAY_CRASH_UPTIME_S and n_restarts >= _GATEWAY_CRASH_RESTARTS)
                or (sub_state == "auto-restart" and n_restarts >= _GATEWAY_CRASH_RESTARTS)
            )
            degraded = bool(
                active_state != "active"
                or crash_looping
                or n_restarts >= _GATEWAY_DEGRADED_RESTARTS
            )
            result = {
                "service": "hermes-gateway.service",
                "active_state": active_state,
                "sub_state": sub_state,
                "n_restarts": n_restarts,
                "active_enter_timestamp": enter_raw or None,
                "uptime_s": uptime_s,
                "crash_looping": crash_looping,
                "degraded": degraded,
            }
    except Exception:
        log.debug("repopt_bridge: systemctl gateway health probe failed", exc_info=True)
        result = None

    if now is None:
        with _CACHE_LOCK:
            _GATEWAY_HEALTH_CACHE = (mono_now, result)
    return result


def _collect_loop_heartbeats(
    hermes_home: Path,
    lanes: Any = (),
    *,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Collect watch-main heartbeat, repo-manager cron health, and gateway health (exception-isolated)."""
    try:
        home = Path(hermes_home).expanduser()
        now_ts = time.time() if now is None else float(now)

        watch_main = _collect_watch_main_health(home, now_ts)
        manager_by_lane = _collect_cron_manager_health(home, now_ts)
        gateway = _collect_gateway_health(now=now)

        wm_lanes = watch_main.get("lanes") if isinstance(watch_main.get("lanes"), dict) else {}
        all_lanes: set[str] = set()
        for ln in lanes or ():
            s = str(ln or "").strip()
            if s:
                all_lanes.add(s)
        all_lanes.update(wm_lanes.keys())
        all_lanes.update(manager_by_lane.keys())

        alerts: list[dict[str, Any]] = []
        if isinstance(gateway, dict) and gateway.get("degraded"):
            is_crash = bool(gateway.get("crash_looping"))
            sev = "error" if (is_crash or gateway.get("active_state") != "active") else "warn"
            uptime_part = f", uptime={int(gateway['uptime_s'])}s" if gateway.get("uptime_s") is not None else ""
            alerts.append({
                "id": "gateway",
                "severity": sev,
                "source": "gateway",
                "lane": None,
                "title": "hermes-gateway.service crash-looping" if is_crash else "hermes-gateway.service degraded",
                "detail": f"state={gateway.get('active_state')}/{gateway.get('sub_state')}, restarts={gateway.get('n_restarts', 0)}{uptime_part}",
            })

        if watch_main.get("present"):
            if watch_main.get("stale"):
                alerts.append({
                    "id": "watch-main:global",
                    "severity": "warn",
                    "source": "watch_main",
                    "lane": None,
                    "title": "watch-main heartbeat stale",
                    "detail": f"last updated {_fmt_age_short(watch_main.get('age_s'))} ago (>10m)",
                })
            if watch_main.get("error"):
                alerts.append({
                    "id": "watch-main:error",
                    "severity": "error",
                    "source": "watch_main",
                    "lane": None,
                    "title": "watch-main error",
                    "detail": str(watch_main["error"]),
                })

        per_lane: dict[str, dict[str, Any]] = {}
        for lname in sorted(all_lanes):
            mgr = manager_by_lane.get(lname)
            wm = wm_lanes.get(lname)

            mgr_err = bool(mgr and mgr.get("enabled") and (mgr.get("consecutive_failures") or 0) >= 1)
            mgr_stale = bool(mgr and mgr.get("enabled") and mgr.get("stale"))
            wm_err = bool(wm and (wm.get("ok") is False or wm.get("error") or (wm.get("consecutive_errors") or 0) >= 1))
            wm_stale = bool(wm and wm.get("stale"))

            stalled = mgr_err or mgr_stale or wm_err or wm_stale
            if mgr_err or wm_err:
                lane_status = "error"
            elif mgr_stale or wm_stale:
                lane_status = "warn"
            else:
                lane_status = "ok"

            per_lane[lname] = {
                "manager": mgr,
                "watch_main": wm,
                "stalled": stalled,
                "status": lane_status,
            }

            if mgr_err and mgr is not None:
                age_part = f" · {_fmt_age_short(mgr.get('last_success_age_s'))} stale" if mgr.get("last_success_age_s") is not None else ""
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "error",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} failing (x{mgr['consecutive_failures']}){age_part}",
                    "detail": mgr.get("last_error") or f"last_status={mgr.get('last_status') or 'error'}",
                })
            elif mgr_stale and mgr is not None:
                age_str = _fmt_age_short(mgr.get("last_success_age_s"))
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "warn",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} stale",
                    "detail": f"last success {age_str} ago (interval {mgr.get('interval_minutes')}m)",
                })
            elif mgr is not None and mgr.get("enabled") and mgr.get("delivery_warning"):
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "warn",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} delivery warning",
                    "detail": mgr.get("last_error") or "delivery not confirmed",
                })

            if wm_err and wm is not None:
                alerts.append({
                    "id": f"watch-main:{lname}",
                    "severity": "error",
                    "source": "watch_main",
                    "lane": lname,
                    "title": f"watch-main error on {lname}",
                    "detail": wm.get("error") or f"action={wm.get('action') or 'error'}",
                })
            elif wm_stale and wm is not None and not watch_main.get("stale"):
                alerts.append({
                    "id": f"watch-main:{lname}",
                    "severity": "warn",
                    "source": "watch_main",
                    "lane": lname,
                    "title": f"watch-main stale on {lname}",
                    "detail": f"last run {_fmt_age_short(wm.get('age_s'))} ago (>10m)",
                })

        system_health = {
            "gateway": gateway,
            "watch_main": watch_main,
            "degraded_count": len(alerts),
            "alerts": alerts,
        }
        return {"system_health": system_health, "per_lane": per_lane}
    except Exception:
        log.debug("repopt_bridge: _collect_loop_heartbeats failed", exc_info=True)
        return {
            "system_health": {
                "gateway": None,
                "watch_main": {"present": False, "updated_at": None, "age_s": None, "stale": False, "error": None, "lanes": {}},
                "degraded_count": 0,
                "alerts": [],
            },
            "per_lane": {},
        }
