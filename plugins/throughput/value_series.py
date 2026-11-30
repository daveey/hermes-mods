"""Value Throughput time-series aggregation for ``GET /v1/value`` and the titlebar chip.

Reads append-only events from ``value_store.ValueStore`` and computes:
* ``pos[gw]`` / ``neg[gw]``: per-bucket positive value captured and negative penalty magnitude per gateway.
* ``net``: per-bucket net value (``pos - neg`` across all gateways).
* ``net_rate_per_min``: rolling-window net velocity (value/min) with pre-window lookback so bucket 0 has
  no cold-start artifact.
* ``cum``: cumulative net value across ``[since, now)`` (the equity curve).
* ``ticks``: discrete events for the zero-axis tick line + hover rationales + click-to-override.
* ``summary``: server-computed totals, rolling rate, ``val_per_mtok`` efficiency, and ledger stats.
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Any, Iterable, Optional

from .series import RANGES, order_gateways
from .store import Store, minute_of
from .value_store import ValueStore

# Rolling smoothing window (minutes) per chart range so lumpy completions read as a clean velocity curve.
ROLLING_MIN = {
    "1h": 15,
    "6h": 60,
    "24h": 180,
    "7d": 720,
}
MAX_TICKS = 240
CHIP_WINDOW_MIN = 60  # trailing 60m rate for the compact titlebar chip


def _select_ticks(events: list[dict[str, Any]], limit: int = MAX_TICKS) -> list[dict[str, Any]]:
    if len(events) <= limit:
        picked = events
    else:
        # Keep the most recent half + highest-magnitude events from the rest, then restore time order.
        recent_n = limit // 2
        tail = events[-recent_n:]
        head = events[:-recent_n]
        top_head = sorted(head, key=lambda e: (-abs(float(e["delta"])), -float(e["created_at"])))[:limit - recent_n]
        picked = sorted(top_head + tail, key=lambda e: (float(e["created_at"]), str(e["event_id"])))
    return [
        {
            "id": e["event_id"],
            "t": float(e["created_at"]),
            "delta": round(float(e["delta"]), 2),
            "raw_score": None if e.get("raw_score") is None else round(float(e["raw_score"]), 2),
            "kind": e["event_kind"],
            "item_id": e["item_id"],
            "item_kind": e["item_kind"],
            "gw": e["gateway"],
            "title": e["title"],
            "rationale": e["rationale"],
        }
        for e in picked
    ]


def _total_tokens_io(token_store: Optional[Store], since: int, until: int) -> Optional[float]:
    if token_store is None or until <= since:
        return None
    try:
        buckets = token_store.bucketed(since, until, max(60, until - since))
    except Exception:
        return None
    total = 0.0
    any_row = False
    for (_gw, metric), vals in buckets.items():
        if metric != "tokens_io":
            continue
        for v in vals:
            if v is not None:
                total += float(v)
                any_row = True
    return total if any_row else None


def build(
    value_store: ValueStore,
    range_key: str,
    *,
    machines: Iterable[str] = (),
    local: str = "local",
    token_store: Optional[Store] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    if range_key not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    span_min, bucket_s = RANGES[range_key]
    roll_min = ROLLING_MIN[range_key]
    roll_s = roll_min * 60
    roll_buckets = max(1, roll_s // bucket_s)

    until = minute_of(time.time() if now is None else now) + 60
    since = until - span_min * 60
    n = (until - since) // bucket_s

    # Read extra lookback before `since` so rolling net velocity is warm at bucket 0.
    lookback_since = since - roll_s
    all_events = value_store.events_in(lookback_since, until)

    window_events = [e for e in all_events if since <= float(e["created_at"]) < until]
    event_gws = {str(e["gateway"]) for e in window_events if e.get("gateway")}
    gateways = order_gateways(set(machines) | {local} | event_gws)

    pos: dict[str, list[float]] = {gw: [0.0] * n for gw in gateways}
    neg: dict[str, list[float]] = {gw: [0.0] * n for gw in gateways}

    # Pre-window + window per-bucket net array of length (roll_buckets + n) for exact rolling sum.
    ext_net = [0.0] * (roll_buckets + n)
    gross = 0.0
    lost = 0.0

    for e in all_events:
        t = float(e["created_at"])
        delta = float(e["delta"])
        eb = int((t - lookback_since) // bucket_s)
        if 0 <= eb < len(ext_net):
            ext_net[eb] += delta
        if since <= t < until:
            b = int((t - since) // bucket_s)
            if 0 <= b < n:
                gw = str(e.get("gateway") or local)
                if gw not in pos:
                    pos[gw] = [0.0] * n
                    neg[gw] = [0.0] * n
                    gateways.append(gw)
                if delta >= 0:
                    pos[gw][b] = round(pos[gw][b] + delta, 3)
                    gross += delta
                else:
                    neg[gw][b] = round(neg[gw][b] + abs(delta), 3)
                    lost += abs(delta)

    net = [round(ext_net[roll_buckets + i], 3) for i in range(n)]

    # Rolling window sum -> net rate per minute.
    net_rate_per_min: list[float] = []
    running_sum = sum(ext_net[:roll_buckets])
    for i in range(n):
        running_sum += ext_net[roll_buckets + i] - ext_net[i]
        net_rate_per_min.append(round(running_sum / roll_min, 4))

    cum: list[float] = []
    acc = 0.0
    for v in net:
        acc += v
        cum.append(round(acc, 3))

    # Current trailing rate over `roll_min` minutes ending at `until`.
    trailing_since = until - roll_s
    trailing_net = sum(float(e["delta"]) for e in all_events if trailing_since <= float(e["created_at"]) < until)
    rate_per_min = round(trailing_net / roll_min, 4)
    rate_per_hour = round(rate_per_min * 60.0, 2)

    net_total = round(gross - lost, 2)
    tokens_io = _total_tokens_io(token_store, since, until)
    val_per_mtok = round(net_total / (tokens_io / 1e6), 2) if (tokens_io is not None and tokens_io > 0) else None
    stats = value_store.stats(since)

    return {
        "now": until,
        "since": since,
        "bucket_s": bucket_s,
        "range": range_key,
        "rolling_min": roll_min,
        "local": local,
        "gateways": gateways,
        "pos": pos,
        "neg": neg,
        "net": net,
        "net_rate_per_min": net_rate_per_min,
        "cum": cum,
        "ticks": _select_ticks(window_events),
        "summary": {
            "gross": round(gross, 2),
            "lost": round(lost, 2),
            "net": net_total,
            "rate_per_min": rate_per_min,
            "rate_per_hour": rate_per_hour,
            "window_min": roll_min,
            "tokens_io": None if tokens_io is None else round(tokens_io),
            "val_per_mtok": val_per_mtok,
            **stats,
        },
    }


def chip_summary(
    value_store: ValueStore,
    *,
    token_store: Optional[Store] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Compact summary + 15-point sparkline for the Desktop titlebar chip."""
    until = minute_of(time.time() if now is None else now) + 60
    # 6h span in 15 buckets (24 min each) for a smooth sparkline; trailing 60m for the live rate readout.
    span_s = 6 * 3600
    since = until - span_s
    events = value_store.events_in(since - CHIP_WINDOW_MIN * 60, until)
    has_data = len(events) > 0
    trailing_since = until - CHIP_WINDOW_MIN * 60
    gross = sum(float(e["delta"]) for e in events if trailing_since <= float(e["created_at"]) < until and float(e["delta"]) >= 0)
    lost = sum(abs(float(e["delta"])) for e in events if trailing_since <= float(e["created_at"]) < until and float(e["delta"]) < 0)
    net_1h = gross - lost
    rate_per_min = round(net_1h / CHIP_WINDOW_MIN, 4)
    rate_per_hour = round(net_1h, 2)

    # 15 rolling-1h rate points across the last 6h.
    n_pts = 15
    step_s = span_s / n_pts
    spark: list[float] = []
    for i in range(n_pts):
        pt_end = since + (i + 1) * step_s
        pt_start = pt_end - CHIP_WINDOW_MIN * 60
        s = sum(float(e["delta"]) for e in events if pt_start <= float(e["created_at"]) < pt_end)
        spark.append(round(s / CHIP_WINDOW_MIN, 4))

    tokens_io = _total_tokens_io(token_store, trailing_since, until)
    val_per_mtok = round(net_1h / (tokens_io / 1e6), 2) if (tokens_io is not None and tokens_io > 0) else None
    return {
        "has_data": has_data,
        "window_min": CHIP_WINDOW_MIN,
        "gross": round(gross, 2),
        "lost": round(lost, 2),
        "net": round(net_1h, 2),
        "rate_per_min": rate_per_min,
        "rate_per_hour": rate_per_hour,
        "val_per_mtok": val_per_mtok,
        "spark": spark,
    }
