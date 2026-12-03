"""Control-plane reads for one lane's view: a bounded, fixed number of requests per recompute (no per-card reads).

``getter(path, params)`` returns the decoded JSON dict or raises. Reads: lane list, situational slug, ≤ MAX_PAGES
pages of ``/v1/cards?lane=``, one dependency-edge read, one lane-filtered asks read, one worker read. Optional reads
degrade (edges None -> flat Waiting list; asks/workers None -> unknown) instead of failing the view.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Mapping, Optional

from . import view as _view

Getter = Callable[[str, Optional[dict]], dict]
PAGE = 500
MAX_PAGES = 2
CACHE_TTL_S = 10.0


class LaneNotFound(LookupError):
    pass


def _optional(getter: Getter, path: str, params: Optional[dict], key: str) -> tuple[Optional[Any], Optional[dict]]:
    try:
        data = getter(path, params)
    except Exception as exc:  # noqa: BLE001 - optional read; report, don't fail
        return None, {"read": path, "error": type(exc).__name__}
    value = data.get(key) if isinstance(data, dict) else None
    return value, None if value is not None else {"read": path, "error": "missing " + key}


def collect(getter: Getter, lane_name: str) -> dict:
    lanes = (getter("/v1/lanes", None) or {}).get("lanes") or []
    lane = next((x for x in lanes if isinstance(x, dict) and x.get("name") == lane_name), None)
    if lane is None:
        raise LaneNotFound(lane_name)
    slug = getter(f"/v1/lanes/{lane_name}/situational-slug", None)
    cards: list = []
    truncated = False
    for page in range(MAX_PAGES):
        data = getter("/v1/cards", {"lane": lane_name, "limit": PAGE, "offset": page * PAGE})
        cards.extend(data.get("cards") or [])
        if not data.get("has_more"):
            break
    else:
        truncated = True
    errors = []
    dep_cursor = None
    try:
        dep_data = getter(f"/v1/lanes/{lane_name}/dependencies", {"limit": 5000})
        deps = dep_data.get("edges") if isinstance(dep_data, dict) else None
        if deps is None:
            errors.append({"read": "dependencies", "error": "missing edges"})
        else:
            dep_cursor = dep_data.get("cursor")
            if dep_data.get("truncated"):
                errors.append({"read": "dependencies", "error": "truncated"})
    except Exception as exc:  # noqa: BLE001 - optional read
        deps = None
        errors.append({"read": "dependencies", "error": type(exc).__name__})
    asks, err = _optional(getter, "/v1/asks", {"lane": lane_name, "limit": 500}, "asks")
    errors += [err] if err else []
    workers, err = _optional(getter, "/v1/workers", None, "workers")
    errors += [err] if err else []
    return {"lane": lane, "slug": slug, "cards": cards, "cards_truncated": truncated, "edges": deps,
            "asks": asks, "workers": workers, "errors": errors, "cursor": dep_cursor}


def build(getter: Getter, lane_name: str, *, loop: Optional[Mapping[str, Any]], now: Optional[float] = None) -> dict:
    raw = collect(getter, lane_name)
    out = _view.build_view(
        lane_name, lane=raw["lane"], slug=raw["slug"], cards=raw["cards"], cards_truncated=raw["cards_truncated"],
        edges=raw["edges"], asks=raw["asks"], workers=raw["workers"], loop=loop,
        now=time.time() if now is None else now, cursor=raw["cursor"])
    if raw["errors"]:
        out["source"]["degraded"] = raw["errors"]
    return out


class ViewCache:
    """Per-lane TTL cache with single-flight so concurrent page loads cost one recompute."""

    def __init__(self, ttl: float = CACHE_TTL_S, clock: Callable[[], float] = time.monotonic):
        self.ttl, self.clock = ttl, clock
        self._lock = threading.Lock()
        self._lane_locks: dict[str, threading.Lock] = {}
        self._entries: dict[str, tuple[float, dict]] = {}

    def get(self, lane: str, compute: Callable[[], dict]) -> dict:
        with self._lock:
            lk = self._lane_locks.setdefault(lane, threading.Lock())
        with lk:
            hit = self._entries.get(lane)
            if hit is not None and self.clock() - hit[0] < self.ttl:
                return hit[1]
            value = compute()
            self._entries[lane] = (self.clock(), value)
            return value
