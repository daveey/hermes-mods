"""Slot gate: open only as many card slots on this gateway as its share of the token cap pays for.

The throttle (throttle.py) caps the fleet's tokens per second. Pacing model calls under that cap is not enough:
the dispatcher keeps starting cards while slots are free, so on 2026-11-20 41 cards ran on a 365 tokens/s budget
and 40 of them sat in "token throttle: waiting" for up to 70 minutes. This module turns the cap into a slot count.

* **Busy and held slot-seconds** (the sampler, once a minute, ``sample``): the gateway's running card count
  (core's ``machine_metrics.active_card_runs``) is stored as ``slot:busy`` for the minute, and the seconds its
  cards' model calls were held by the throttle (``Pacer.note_wait``, per card and minute, at most 60) as
  ``slot:wait``. Metric names with a colon stay out of the throughput charts.
* **Tokens per slot** (``raw_estimate``): fleet pool in+out tokens over the last ``WINDOW_S`` divided by
  workers/usage busy seconds minus sampled held seconds, only with complete pool/wait coverage.
  Held time is left out on purpose: a throttled slot burns few tokens, and
  counting it would make slots look cheap, which would let the gate open as many slots as are already running,
  so the count could never come down. Under ``MIN_ACTIVE_S`` of unheld slot time there is no new measurement.
* **Running estimate** (``update``): an exponential average of those measurements with a ``HALF_LIFE_S``
  half-life, stored in ``cache/throughput/pool-slot-estimate.json``. An estimate older than ``EXPIRE_S`` is dropped.
* **Allowed slots** (``allowance``): ``floor(share x cap / tokens per slot)``, at least 1 while the cap is above
  0. ``share`` is the same share of the cap this gateway's model calls are paced at (``throttle.local_share``),
  so the slots it opens are the ones its share pays for, and the shares of all gateways sum to the fleet cap.
  No cap: no limit. A cap of 0: no slots. A gateway that has never measured itself opens ``UNMEASURED_SLOTS``.
* **Fleet limit file** (``write_fleet_limit``, the sampler once a minute): the cap in force, the fleet token rate and
  whether the throttle is holding, written to ``cache/throughput/fleet-limit.json`` for the hub's worker autoscaler
  (private state repo, ``hermes_worker_scaler.py``). The autoscaler turns it into a fleet-wide slot allowance with
  the pool's running card counts, so it launches a machine only when the token budget can feed one.
* **The gate** (``Gate.start_gate`` in throttle.py) holds a card start while this gateway's running cards plus
  the starts it let through since its last read reach the allowed count. Running cards are never stopped: the
  count comes down as they finish. Chats never take a slot.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Optional

from . import throttle

ESTIMATE_FILE = "pool-slot-estimate.json"
FLEET_FILE = "fleet-limit.json"
BUSY_METRIC, WAIT_METRIC = "slot_busy", "slot_wait"
WINDOW_S = 15 * 60  # the measurement window (the throttle's share window)
MIN_ACTIVE_S = 300.0  # under five unheld slot-minutes in the window a measurement is noise
HALF_LIFE_S = 3600.0  # the running estimate's half-life
EXPIRE_S = 6 * 3600.0  # an estimate not refreshed for this long is dropped (the work mix has changed)
UNMEASURED_SLOTS = 2  # a gateway with no estimate of its own (new, or idle for hours) starts this many cards
WAIT_BACKFILL_MIN = 3  # each sample rewrites the held seconds of the last few complete minutes


def estimate_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / ESTIMATE_FILE


def active_runs() -> Optional[int]:
    """Deprecated SQLite dispatcher hook; returns None now that throughput runs standalone/Aurora."""
    return None


def window_totals(series_db: Path, me: str, now: float) -> Optional[tuple[float, float, float]]:
    """``(pool tokens, fleet busy slot-seconds, fleet held slot-seconds)`` over complete minutes.
    ``me`` is retained for callers, not token attribution; missing coverage returns None."""
    from . import store as _store_mod
    until = int(now) // 60 * 60
    since = until - WINDOW_S
    try:
        store = _store_mod.Store(Path(series_db))
        pool = store.pool_minutes(since, until)
        minutes = {m for (_, _, kind), rows in pool.items() if kind == "io" for m in rows}
        if not minutes:
            return None
        # Pool counters have no caller/gateway label. Estimate a fleet slot, never
        # divide fleet tokens by one gateway's occupancy or infer caller identity
        # from the scraper. Include only identically covered occupancy minutes.
        sums, cover = store.bucketed_sampled(since, until, 60)
        # Fix the fleet for the whole window, including CP workers with no
        # series rows at all. Unknown membership must not silently drop their
        # occupancy while retaining their pool tokens.
        cfg = _store_mod._aurora_throughput_config(Path(series_db))
        if cfg is None:
            return None
        url, token, _namespace = cfg
        body = _store_mod._cp_request(url, token, "GET", "/v1/workers/usage",
                                     params={"window_s": WINDOW_S})
        workers = body.get("workers") if isinstance(body, dict) else None
        if not isinstance(workers, list):
            return None
        gateways = {g for g, _metric in sums}
        for worker in workers:
            if not isinstance(worker, dict):
                return None
            name = worker.get("worker_id")
            if not isinstance(name, str) or not name.strip():
                return None
            gateways.add(name)
        if not gateways:
            return None
        # Occupancy belongs exclusively to workers/usage, never retired
        # slot_busy samples. Its window aggregate cannot be apportioned over
        # sparse token observations: require the complete pool window.
        if minutes != set(range(since, until, 60)):
            return None
        occupancy = {}
        for worker in workers:
            name, raw = worker["worker_id"], worker.get("busy_s_window")
            value = throttle._number(raw) if not isinstance(raw, bool) else None
            if name in occupancy or value is None or value < 0:
                return None
            occupancy[name] = value
        if not gateways <= occupancy.keys():
            return None
        busy, wait, tokens = sum(occupancy.values()), 0.0, 0.0
        for minute in sorted(minutes):
            i = (minute - since) // 60
            for g in gateways:
                arr, sampled = sums.get((g, WAIT_METRIC), []), cover.get((g, WAIT_METRIC), [])
                if (i >= len(arr) or i >= len(sampled) or not sampled[i]
                        or throttle._number(arr[i]) is None or arr[i] < 0):
                    return None
                wait += arr[i]
            tokens += sum(rows.get(minute, 0.0) for (_, _, kind), rows in pool.items() if kind == "io")
        return (float(tokens), float(busy), float(wait))
    except Exception:
        return None


def raw_estimate(tokens: float, busy_s: float, held_s: float) -> Optional[float]:
    """Tokens per second of one unheld card slot; None under ``MIN_ACTIVE_S`` of unheld slot time."""
    active = busy_s - min(held_s, busy_s)
    if active < MIN_ACTIVE_S or tokens <= 0:
        return None
    return tokens / active


def read_estimate(root: Path, now: float) -> Optional[dict]:
    """``{per_s, at, raw, active_s}`` when a fresh estimate is stored; None when none is, or it expired."""
    try:
        data = json.loads(estimate_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    per_s, at = throttle._number(data.get("per_s")), throttle._number(data.get("at"))
    if per_s is None or per_s <= 0 or at is None or not 0 <= now - at <= EXPIRE_S:
        return None
    return {**data, "per_s": per_s, "at": at}


def blend(old: Optional[float], old_at: Optional[float], new: float, now: float) -> float:
    """The running estimate after a measurement ``new`` at ``now``: an exponential average with half-life
    ``HALF_LIFE_S`` (the first measurement is taken as is)."""
    if old is None or old_at is None:
        return new
    weight = 1.0 - 0.5 ** (max(0.0, now - old_at) / HALF_LIFE_S)
    return old + (new - old) * weight


def update(root: Path, series_db: Path, me: str, now: float) -> Optional[dict]:
    """Fold this minute's fleet measurement into the stored estimate; returns the estimate in force (None if none)."""
    totals = window_totals(series_db, me, now)
    current = read_estimate(root, now)
    raw = None if totals is None else raw_estimate(*totals)
    if raw is None:
        return current
    per_s = blend(None if current is None else current["per_s"], None if current is None else current["at"],
                  raw, now)
    out = {"per_s": per_s, "at": now, "raw": raw, "active_s": totals[1] - min(totals[2], totals[1]),
           "tokens": totals[0], "busy_s": totals[1], "held_s": totals[2]}
    throttle._write_json(estimate_path(root), out)
    return out


def sample(root: Path, store, me: str, now: float, pacer: Optional["throttle.Pacer"] = None,
           running: Optional[int] = None) -> Optional[dict]:
    """The sampler's once-a-minute step: store this minute's busy slots and the last minutes' held seconds, then
    update the estimate. ``running`` None reads core's count; without a count nothing is stored."""
    minute = int(now) // 60 * 60
    busy = active_runs() if running is None else running
    if busy is None:
        return None  # no card count here (not a Hermes runtime, or core could not count): nothing to measure
    store.put(me, BUSY_METRIC, [(minute, float(busy))])
    pacer = throttle.Pacer(root) if pacer is None else pacer
    store.put(me, WAIT_METRIC, [(m, pacer.waited(m)) for m in
                                 (minute - 60 * k for k in range(1, WAIT_BACKFILL_MIN + 1))])
    return update(root, store.path, me, now)


def allowance(cap_per_s: Optional[float], share: float, per_slot: Optional[float]) -> Optional[int]:
    """Card slots this gateway may run: None = no limit (no cap); 0 at a cap/share of 0; ``UNMEASURED_SLOTS`` without an
    estimate; else ``floor(share x cap / per_slot)``, at least 1."""
    if cap_per_s is None:
        return None
    if cap_per_s <= 0 or not math.isfinite(share) or share <= 0:
        return 0
    if per_slot is None or per_slot <= 0:
        return UNMEASURED_SLOTS
    return max(1, math.floor(share * cap_per_s / per_slot))


def local(root: Path, series_db: Path, cap_per_s: Optional[float], now: Optional[float] = None) -> dict:
    """This gateway's slot limit: ``{allowed, share, per_slot_per_s, source, estimate_at}`` (``source`` is
    ``measured`` or ``unmeasured``)."""
    now = time.time() if now is None else now
    me = throttle.local_name(series_db)
    share = throttle.local_share(throttle.usage_by_gateway(series_db, now), me)
    est = read_estimate(root, now)
    per_slot = None if est is None else est["per_s"]
    return {"allowed": allowance(cap_per_s, share, per_slot), "share": round(share, 4),
            "per_slot_per_s": None if per_slot is None else round(per_slot, 3),
            "source": "measured" if per_slot is not None else "unmeasured",
            "estimate_at": None if est is None else est["at"], "cap_per_s": cap_per_s}


def fleet_limit_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / FLEET_FILE


def fleet_allowance(root: Path, cap_per_s: Optional[float], now: float) -> Optional[int]:
    """Fleet-wide slot cap implied by ``cap_per_s`` and the measured tokens-per-slot estimate (None when unmeasured or uncapped)."""
    if cap_per_s is None:
        return None
    if cap_per_s <= 0:
        return 0
    est = read_estimate(root, now)
    if est is None:
        return None
    return allowance(cap_per_s, 1.0, est["per_s"])


def write_fleet_limit(root: Path, series_db: Path, hub_db: Optional[Path], now: Optional[float] = None) -> dict:
    """Write the throttle + concurrency guidance facts the worker autoscaler reads:
    ``{version, at, cap_per_s, rate_per_s, holding, mode, pacing, recommended_max_in_progress,
    pool_llm_headroom_pct, val_per_mtok, overhead_ratio_pct, concurrency_state, concurrency_reason,
    concurrency}`` (``cap_per_s`` None = no cap; ``pacing`` is ``status()["pacing"]["state"]``).
    Returns what it wrote."""
    now = time.time() if now is None else now
    st = throttle.status(root, series_db, now, hub_db)
    out = {"version": 1, "at": now, "cap_per_s": st["cap_per_s"], "rate_per_s": st["rate_per_s"],
           "holding": bool(st["holding"]), "mode": st["mode"], "pacing": (st.get("pacing") or {}).get("state")}
    try:
        from . import concurrency

        guidance = concurrency.evaluate(
            root,
            series_db,
            hub_db=hub_db,
            now=now,
            throttle_status=st,
            slotgate_allowed=fleet_allowance(root, st["cap_per_s"], now),
            persist=True,
        )
        out.update(
            recommended_max_in_progress=guidance["recommended_max_in_progress"],
            pool_llm_headroom_pct=(guidance.get("pool_llm_headroom") or {}).get("headroom_pct"),
            val_per_mtok=guidance.get("val_per_mtok"),
            overhead_ratio_pct=guidance.get("overhead_ratio_pct"),
            concurrency_state=guidance.get("state"),
            concurrency_reason=guidance.get("reason"),
            concurrency=guidance,
        )
    except Exception:
        pass
    throttle._write_json(fleet_limit_path(root), out)
    return out
