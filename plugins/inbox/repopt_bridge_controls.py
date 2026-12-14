"""Repoptimizer bridge: controls.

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

def _lane_controls():
    path = Path(__file__).with_name("lane_controls.py")
    key = str(path)
    with _HELPER_LOCK:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is None or hit[0] != stamp:
            hit = (stamp, SimpleNamespace(**_load_helper_vars(path)))
            _HELPER_CACHE[key] = hit
        return hit[1]


def _find_lane_repo_path(home: Path, lane: str) -> str:
    repopt = _load_repoptimizer()
    if repopt is None:
        return ""
    for item in _discover_loops(home, repopt):
        if str(item.get("lane") or "").strip() == lane:
            return str(item.get("repo_path") or "").strip()
    return ""


def _controls_bridge():
    return SimpleNamespace(_cp_config=_cp_config, _cp_request=_cp_request,
                           _cp_put_or_create_lane=_cp_put_or_create_lane,
                           _find_lane_repo_path=_find_lane_repo_path,
                           lane_contract_status=lane_contract_status,
                           lane_contract_context=lane_contract_context,
                           invalidate_cache=invalidate_cache)


_LANE_CONTROL_LOCKS: dict[str, threading.Lock] = {}


def update_role_frequency(home, lane, payload):
    with _key_lock(_LANE_CONTROL_LOCKS, str(home) + ":" + lane):
        return _lane_controls().role_frequency(_controls_bridge(), home, lane, payload)


def update_throttle(home, lane, payload):
    return _lane_controls().throttle(_controls_bridge(), home, lane, payload)


def trigger_role(home, lane, payload):
    return _lane_controls().trigger_role(_controls_bridge(), home, lane, payload)


def get_role_logs(home, lane, role, session_id=None, limit=80):
    return _lane_controls().role_logs(_controls_bridge(), home, lane, role, session_id, limit)


def ensure_lane_session(home, lane, payload=None):
    with _key_lock(_LANE_CONTROL_LOCKS, str(home) + ":ensure-session:" + str(lane or "").strip()):
        return _lane_controls().ensure_lane_session(_controls_bridge(), home, lane, payload or {})


def update_lane_governor(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Update an Aurora CP lane governor (`max_concurrent_runs`, `paused`, `reason`)."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = {
        "actor": str(payload.get("actor") or "operator:desktop").strip() or "operator:desktop",
    }
    if "max_concurrent_runs" in payload and payload["max_concurrent_runs"] is not None:
        try:
            val = int(payload["max_concurrent_runs"])
        except (TypeError, ValueError) as exc:
            raise ValueError("max_concurrent_runs must be an integer") from exc
        if val < 0:
            raise ValueError("max_concurrent_runs must be >= 0")
        body["max_concurrent_runs"] = val
    if payload.get("clear_max_concurrent_runs") is True:
        body.pop("max_concurrent_runs", None)
        body["clear_max_concurrent_runs"] = True
    if "paused" in payload and payload["paused"] is not None:
        body["paused"] = bool(payload["paused"])
    if "reason" in payload and payload["reason"] is not None:
        body["reason"] = str(payload["reason"]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def update_lane_role_policy(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and forward a lane role policy update to Aurora CP `PUT /v1/lanes/{lane}`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"actor": actor}

    if bool(payload.get("clear")):
        body["clear_role_policy"] = True
    else:
        raw_preset = payload.get("preset")
        preset: Optional[str] = None
        if raw_preset is not None and str(raw_preset).strip():
            preset = str(raw_preset).strip().lower()
            if preset not in ROLE_POLICY_PRESETS:
                allowed = ", ".join(sorted(ROLE_POLICY_PRESETS))
                raise ValueError(f"invalid preset '{preset}'; expected one of: {allowed}")

        raw_dials = payload.get("dials")
        dials: Optional[dict[str, str]] = None
        if raw_dials is not None:
            if not isinstance(raw_dials, dict):
                raise ValueError("dials must be an object")
            validated_dials: dict[str, str] = {}
            valid_keys = set(ROLE_POLICY_DIAL_KEYS)
            for k, v in raw_dials.items():
                dk = str(k or "").strip().lower()
                if dk not in valid_keys:
                    raise ValueError(f"unknown dial '{k}'; expected one of: {', '.join(ROLE_POLICY_DIAL_KEYS)}")
                lv = str(v or "").strip().lower()
                if lv not in ROLE_POLICY_DIAL_LEVELS:
                    raise ValueError(f"invalid level '{v}' for dial '{dk}'; expected one of: off, low, med, high")
                validated_dials[dk] = lv
            if validated_dials:
                dials = validated_dials

        if preset is None and dials is None:
            raise ValueError("preset, dials, or clear is required")

        role_policy: dict[str, Any] = {}
        if preset is not None:
            role_policy["preset"] = preset
        if dials is not None:
            role_policy["dials"] = dials
        body["role_policy"] = role_policy

        raw_ttl = payload.get("ttl_seconds")
        if raw_ttl is not None and raw_ttl != "":
            if isinstance(raw_ttl, bool):
                raise ValueError("ttl_seconds must be a positive integer")
            try:
                ttl_val = int(raw_ttl)
            except (TypeError, ValueError) as exc:
                raise ValueError("ttl_seconds must be a positive integer") from exc
            if ttl_val <= 0:
                raise ValueError("ttl_seconds must be a positive integer")
            body["role_policy_ttl_seconds"] = ttl_val

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def update_lane_guardian(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and forward a lane guardian update to Aurora CP `PUT /v1/lanes/{lane}/guardian`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"actor": actor}

    if "guardian_mode" in payload and payload["guardian_mode"] is not None:
        mode = str(payload["guardian_mode"]).strip().lower()
        if mode not in GUARDIAN_MODES:
            allowed = ", ".join(sorted(GUARDIAN_MODES))
            raise ValueError(f"invalid guardian_mode '{mode}'; expected one of: {allowed}")
        body["guardian_mode"] = mode

    if "guardian_state" in payload and payload["guardian_state"] is not None:
        if not isinstance(payload["guardian_state"], dict):
            raise ValueError("guardian_state must be an object")
        body["guardian_state"] = payload["guardian_state"]

    for opt_key in ("reason", "note"):
        if opt_key in payload and payload[opt_key] is not None:
            body[opt_key] = str(payload[opt_key]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        subpath="/guardian",
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def trigger_lane_guardian(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Trigger an immediate guardian action (`accelerate` or `retro`) via `POST /v1/lanes/{lane}/guardian/trigger`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    raw_kind = payload.get("kind")
    kind = str(raw_kind or "").strip().lower()
    if kind not in GUARDIAN_TRIGGER_KINDS:
        allowed = ", ".join(sorted(GUARDIAN_TRIGGER_KINDS))
        raise ValueError(f"invalid kind '{raw_kind}'; expected one of: {allowed}")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"kind": kind, "actor": actor}
    for opt_key in ("reason", "note"):
        if opt_key in payload and payload[opt_key] is not None:
            body[opt_key] = str(payload[opt_key]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        method="POST",
        subpath="/guardian/trigger",
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def apply_lane_guardian_suggestion(
    hermes_home: Path,
    lane: str,
    suggestion_id: str,
    payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Apply a pending lane guardian suggestion via `POST /v1/lanes/{lane}/guardian/suggestions/{suggestion_id}/apply`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    sid = str(suggestion_id or "").strip()
    if not sid:
        raise ValueError("suggestion_id is required")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = dict(payload or {})
    body["actor"] = str(body.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"

    invalidate_cache(lane_name)
    res = _cp_request(
        base_url,
        token,
        "POST",
        f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/guardian/suggestions/{urllib.parse.quote(sid, safe='')}/apply",
        body=body,
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def dismiss_lane_guardian_suggestion(
    hermes_home: Path,
    lane: str,
    suggestion_id: str,
    payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Dismiss a pending lane guardian suggestion via `POST /v1/lanes/{lane}/guardian/suggestions/{suggestion_id}/dismiss`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    sid = str(suggestion_id or "").strip()
    if not sid:
        raise ValueError("suggestion_id is required")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = dict(payload or {})
    body["actor"] = str(body.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"

    invalidate_cache(lane_name)
    res = _cp_request(
        base_url,
        token,
        "POST",
        f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/guardian/suggestions/{urllib.parse.quote(sid, safe='')}/dismiss",
        body=body,
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}
