"""Token cost per slot and per-gateway slot allowance for control-plane workers."""
from __future__ import annotations

import math
import statistics
import time
from pathlib import Path
from typing import Iterable, Optional

from . import advisory

EVEN_SHARE = 0.25
SHARE_WINDOW_S = 15 * 60
MIN_BUSY_S = 300.0
CLAIM_SLACK_S = 5.0
CACHE_S = 90.0
PACING_WINDOW_S = 300.0


def local_share(usage: dict[str, float], me: Optional[str]) -> float:
    """Gateway share of a fleet cap in `0..1`: `EVEN_SHARE` split evenly, remainder proportional to usage."""
    names = set(usage) | ({me} if me else set())
    if not names:
        return 1.0
    even = 1.0 / len(names)
    total = sum(usage.values())
    mine = usage.get(me, 0.0) if me else 0.0
    return even if total <= 0 else EVEN_SHARE * even + (1 - EVEN_SHARE) * mine / total


def busy_seconds(replicas: Iterable[Path], since: float, until: float, boot_map: Optional[dict] = None,
                 known: Optional[set] = None, *, strict: bool = False) -> dict[str, float]:
    raise RuntimeError("Local replica slot measurements are retired; use Aurora worker usage")


def pacing_holds(replicas: Iterable[Path], since: float, until: float, *, strict: bool = False) -> int:
    raise RuntimeError("Local replica slot measurements are retired; use Aurora worker usage")


def plan(cap_per_s: Optional[float], usage: dict[str, float], busy: dict[str, float],
         window_s: float = SHARE_WINDOW_S) -> dict[str, dict]:
    """Per gateway: share, cost per slot and the slots a token cap pays for."""
    names = sorted(set(usage) | set(busy))
    cost = {g: usage.get(g, 0.0) / busy[g] for g in names if busy.get(g, 0.0) >= MIN_BUSY_S}
    measured = [v for v in cost.values() if v > 0]
    fallback = statistics.median(measured) if measured else None
    out = {}
    for g in names:
        own = cost.get(g)
        per_slot, source = (own, "measured") if own else (fallback, "fleet_median" if fallback else None)
        share = local_share(usage, g)
        avg_busy = busy.get(g, 0.0) / window_s
        if cap_per_s is None:
            by_throttle = None
        elif cap_per_s <= 0:
            by_throttle = 0
        else:
            by_throttle = math.floor(share * cap_per_s / per_slot) if per_slot else None
        out[g] = {
            "share": round(share, 4), "cap_per_s": None if cap_per_s is None else round(share * cap_per_s, 2),
            "rate_per_s": round(usage.get(g, 0.0) / window_s, 2), "avg_busy": round(avg_busy, 2),
            "tokens_per_slot_per_s": None if per_slot is None else round(per_slot, 2), "cost_source": source,
            "by_throttle": by_throttle, "allowed": by_throttle,
        }
    return out


def collect(request: dict) -> dict:
    raise RuntimeError("Local replica slot measurements are retired; use Aurora worker usage")


def payload(root: Path, series_db: Path, cap_per_s: Optional[float], cards=None,
            now: Optional[float] = None, replicas: Optional[Iterable[Path]] = None,
            interest: bool = True) -> Optional[dict]:
    explicit_now = now
    now = time.time() if now is None else now
    requested_at = time.monotonic()
    until = int(now) // 60 * 60

    def fresh(hit):
        return (hit is not None and 0 <= time.monotonic() - hit[0] < CACHE_S
                and 0 <= now - hit[1]["observed_at"] < CACHE_S and hit[1]["window_until"] in (until, until - 60))

    paths = None if replicas is None else [str(p) for p in replicas]

    def prepare(initial=False):
        attribution = cards.advisory_snapshot() if cards is not None else None
        return {"root": str(root), "series_db": str(series_db),
                "now": (time.time() if explicit_now is None else
                        now if initial else now + time.monotonic() - requested_at),
                "replicas": paths, "boot_map": (attribution or {}).get("boot_map", {}),
                "known": (attribution or {}).get("known")}

    hit = advisory.read(root, prepare(initial=True), fresh, prepare, interest)
    if not fresh(hit):
        return None
    data = hit[1]
    return {"window_s": SHARE_WINDOW_S, "gateways": plan(cap_per_s, data["usage"], data["busy"]),
            "observed_at": data["observed_at"], "window_since": data["window_since"],
            "window_until": data["window_until"], "valid": True, "stale": False,
            "pacing": {"held_starts": data["held"], "window_s": PACING_WINDOW_S,
                       "window_since": data["observed_at"] - PACING_WINDOW_S,
                       "window_until": data["observed_at"] + 1}}


def control_plane_payload(store, get, cap_per_s: Optional[float], now: Optional[float] = None) -> Optional[dict]:
    """Cost per slot for control-plane workers from Aurora `/v1/workers/usage` + `hermes-llm` token series."""
    now = time.time() if now is None else now
    until = int(now) // 60 * 60
    since = until - SHARE_WINDOW_S
    body = get("/v1/workers/usage", params={"window_s": SHARE_WINDOW_S})
    sums = store.bucketed(since, until, SHARE_WINDOW_S)
    usage = {g: float(v[0]) for (g, m), v in sums.items() if m == "tokens_io" and v and v[0] is not None}
    busy = {}
    for w in body.get("workers") or []:
        name, value = str((w or {}).get("worker_id") or ""), (w or {}).get("busy_s_window")
        if name in usage and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            busy[name] = float(value)
    if not busy:
        return None
    planned = plan(cap_per_s, usage, busy)
    return {"window_s": SHARE_WINDOW_S, "gateways": {g: planned[g] for g in busy},
            "observed_at": now, "window_since": since, "window_until": until, "valid": True, "stale": False,
            "source": "control_plane", "pacing": None}


def stop():
    advisory.stop()
