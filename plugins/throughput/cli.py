"""``hermes throttle``: read and set the fleet's token cap from a terminal (the same setting as the Runners panel).

    hermes throttle                 # the cap in force, the budget, the fleet rate and this gateway's slots
    hermes throttle set 150         # cap the fleet at 150,000 tokens/min (a plain number is thousands, like the
                                    # panel's field; 150k and 1.5m work too)
    hermes throttle set 0           # no model call of a card or cron starts, and no card starts
    hermes throttle set off         # no cap of your own: the subscription budget alone (or no throttle)

The setting is stored on this gateway as a ``manual`` level and reaches every gateway through the hermes-hub
link within about a minute; the budget-publish host then caps at the lower of it and the budget.
"""
from __future__ import annotations

import re
import sys
import time
from typing import Optional

_AMOUNT = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKmM]?)\s*$")


def parse_per_min(text: str) -> Optional[float]:
    """Tokens per minute from ``150`` (thousands, as in the Runners panel), ``150k``, ``1.5m``; None for
    ``off``/``none``/``auto``. ValueError else."""
    if str(text).strip().lower() in ("off", "none", "auto", "budget"):
        return None
    match = _AMOUNT.match(str(text))
    if not match:
        raise ValueError(f"not a token amount: {text!r} (thousands of tokens/min: try 150, 150k, 2m or off)")
    return float(match.group(1)) * {"": 1e3, "k": 1e3, "m": 1e6}[match.group(2).lower()]


def fmt(per_s: Optional[float]) -> str:
    if per_s is None:
        return "none"
    per_min = per_s * 60.0
    return f"{per_min / 1e6:.2f}M/min" if per_min >= 1e6 else f"{per_min / 1e3:.1f}k/min"


def setup(parser) -> None:
    sub = parser.add_subparsers(dest="throttle_cmd")
    sub.add_parser("status", help="the cap in force, the budget and this gateway's slots (the default)")
    put = sub.add_parser("set", help="set the fleet's token cap in thousands of tokens/min (150, 2m, 0, off)")
    put.add_argument("amount")


def _paths():
    from . import sampler, throttle
    root = sampler.hermes_root()
    return root, sampler.series_path(root), throttle.hub_db_path()


def _format_concurrency_line(guidance: dict) -> str:
    rec = guidance.get("recommended_max_in_progress")
    state = guidance.get("state") or "steady"
    hr = (guidance.get("pool_llm_headroom") or {}).get("headroom_pct")
    vpm = guidance.get("val_per_mtok")
    ov = guidance.get("overhead_ratio_pct")
    hr_s = "n/a" if hr is None else f"{hr:.0f}%"
    vpm_s = "n/a" if vpm is None else f"{vpm:+.2f} val/Mtok"
    ov_s = "n/a" if ov is None else f"{ov:.0f}%"
    return (
        f"concurrency:    target {rec} slots ({state}; pool-llm headroom {hr_s}, "
        f"{vpm_s}, meta {ov_s})"
    )


def status_lines(now: Optional[float] = None) -> list[str]:
    from . import concurrency, slotgate, throttle
    root, series, hub = _paths()
    now = time.time() if now is None else now
    st = throttle.status(root, series, now, hub)
    b = st.get("budget") or {}
    gate = slotgate.local(root, series, st["cap_per_s"], now)
    running = slotgate.active_runs()
    allowed = "no limit" if gate["allowed"] is None else str(gate["allowed"])
    per_slot = "unmeasured" if gate["per_slot_per_s"] is None else fmt(gate["per_slot_per_s"])
    lines = [
        f"cap in force:   {fmt(st['cap_per_s'])}" + (" (every call held)" if st["cap_per_s"] == 0 else ""),
        f"your cap:       {fmt(st.get('user_cap_per_s'))}",
        f"budget:         {fmt(b.get('budget_per_s'))}" + (f" ({b['state']})" if b.get("state") else ""),
        f"fleet rate:     {fmt(st['rate_per_s'])}",
        f"this gateway:   {'?' if running is None else running} running, {allowed} allowed "
        f"(share {gate['share']:.0%}, {per_slot} per slot)",
    ]
    try:
        guidance = concurrency.evaluate(
            root,
            series,
            hub_db=hub,
            now=now,
            throttle_status=st,
            slotgate_allowed=slotgate.fleet_allowance(root, st["cap_per_s"], now),
            persist=False,
        )
        lines.append(_format_concurrency_line(guidance))
    except Exception:
        pass
    return lines


def set_cap(amount: str, now: Optional[float] = None) -> Optional[float]:
    """Store a person's cap (tokens/min text) on this gateway; returns tokens/s (None = no cap of their own)."""
    from . import throttle
    per_min = parse_per_min(amount)
    root, _, hub = _paths()
    now = time.time() if now is None else now
    level = throttle.effective(root, hub, now)
    stamp = max(now, level["set_at"] + 0.002)  # outrank the level in force even when its setter's clock runs ahead
    value = throttle.write_cap(root, None if per_min is None else per_min / 60.0, stamp, level)
    throttle.note_seen(root, hub, stamp)
    return value


def handler(args) -> int:
    try:
        if getattr(args, "throttle_cmd", None) == "set":
            value = set_cap(args.amount)
            print(f"token cap set to {fmt(value)}; every gateway follows within about a minute")
        for line in status_lines():
            print(line)
        return 0
    except ValueError as exc:
        print(f"hermes throttle: {exc}", file=sys.stderr)
        return 2


# --- ``hermes value`` CLI ---------------------------------------------------------------------------

def setup_value(parser) -> None:
    sub = parser.add_subparsers(dest="value_cmd")
    st = sub.add_parser("status", help="net value throughput, efficiency and recent events (the default)")
    st.add_argument("--range", dest="range_key", default="24h", choices=("1h", "6h", "24h", "7d"))
    bf = sub.add_parser("backfill", help="score unscored recent cards/sessions now and print results")
    bf.add_argument("--hours", type=float, default=24.0)
    bf.add_argument("--limit", type=int, default=30)
    bf.add_argument("--sessions-only", action="store_true", help="only score interactive sessions (skip cards)")
    ov = sub.add_parser("override", help="override a card/session score (0..10) and save a calibration anchor")
    ov.add_argument("item_id", help="item id (e.g. card:t_... or session:... or raw t_...)")
    ov.add_argument("score", type=float, help="calibrated score from 0 to 10")
    ov.add_argument("reason", nargs="*", help="optional explanation saved for future scoring prompts")
    hi = sub.add_parser("history", help="list recent value ledger events with rationales")
    hi.add_argument("--limit", type=int, default=20)


def value_status_lines(range_key: str = "24h", now: Optional[float] = None) -> list[str]:
    from . import concurrency, sampler, slotgate, store, throttle, value_series, value_store
    root = sampler.hermes_root()
    vs = value_store.ValueStore(value_store.value_path(root))
    series_db = sampler.series_path(root)
    has_ts = store._aurora_throughput_config(series_db) is not None or series_db.is_file()
    ts = store.Store(series_db) if has_ts else None
    data = value_series.build(vs, range_key, token_store=ts, now=now)
    s = data["summary"]
    eff = "n/a" if s["val_per_mtok"] is None else f"{s['val_per_mtok']:+.2f} val/Mtok"
    avg = "n/a" if s["avg_score"] is None else f"{s['avg_score']:.1f}/10"
    ov_pct = s.get("overhead_ratio_pct")
    ov_str = "n/a" if ov_pct is None else f"{ov_pct:.1f}% meta"
    lines = [
        f"range ({range_key}):    net {s['net']:+.1f}  (gross +{s['gross']:.1f}, lost -{s['lost']:.1f})",
        f"rate ({s['window_min']}m):     {s['rate_per_min']:+.3f} val/m  ({s['rate_per_hour']:+.1f} val/h)",
        f"efficiency:     {eff}  (avg score {avg}, {s['scored_items']} scored, {s['pending_scores']} pending)",
        f"product split:  {s.get('product_cards', 0)} product, {s.get('overhead_cards', 0)} meta/overhead ({ov_str})",
        f"in-flight:      {s['inflight_items']} items (~{s['inflight_value']:.1f} est val), {s['calibration_count']} calibrations",
    ]
    try:
        hub = throttle.hub_db_path()
        st = throttle.status(root, series_db, time.time() if now is None else now, hub)
        guidance = concurrency.evaluate(
            root,
            series_db,
            hub_db=hub,
            now=now,
            throttle_status=st,
            value_summary=s,
            slotgate_allowed=slotgate.fleet_allowance(root, st["cap_per_s"], time.time() if now is None else now),
            persist=False,
        )
        lines.append(_format_concurrency_line(guidance))
    except Exception:
        pass
    return lines


def handler_value(args) -> int:
    from . import sampler, value_scorer, value_store
    root = sampler.hermes_root()
    vs = value_store.ValueStore(value_store.value_path(root))
    cmd = getattr(args, "value_cmd", None) or "status"
    try:
        if cmd == "backfill":
            hours = max(0.5, float(getattr(args, "hours", 24.0)))
            limit = max(0, int(getattr(args, "limit", 30)))
            sessions_only = bool(getattr(args, "sessions_only", False))
            scorer = value_scorer.ValueScorer(root, store=vs, max_llm_per_pass=limit)
            res = scorer.tick(
                lookback_s=hours * 3600.0,
                max_llm=limit,
                ignore_backoff=True,
                sessions_only=sessions_only,
            )
            print(
                f"backfill ({hours:.1f}h): settled={res['settled']} estimated={res['estimated']} "
                f"overhead={res['overhead']} penalties={res['penalties']} pending={res['pending_settle']}"
            )
            for line in value_status_lines("24h"):
                print(line)
            return 0
        if cmd == "override":
            raw_id = str(args.item_id).strip()
            item_id = value_store.make_item_id("card" if raw_id.startswith("t_") else "session", raw_id)
            reason = " ".join(args.reason or []).strip()
            out = vs.apply_override(item_id, args.score, reason)
            print(f"overrode {item_id}: {out['old_score']} -> {out['new_score']} (delta {out['delta']:+.2f})")
            return 0
        if cmd == "history":
            events = vs.recent_events(getattr(args, "limit", 20))
            if not events:
                print("(no value events yet; run `hermes value backfill` to score recent work)")
                return 0
            for e in events:
                ts_s = time.strftime("%m-%d %H:%M", time.localtime(e["created_at"]))
                print(f"{ts_s}  {e['delta']:+5.1f}  [{e['event_kind']:<19}]  {e['item_id']}  {e['title'][:52]}  — {e['rationale'][:80]}")
            return 0
        for line in value_status_lines(getattr(args, "range_key", "24h")):
            print(line)
        return 0
    except ValueError as exc:
        print(f"hermes value: {exc}", file=sys.stderr)
        return 2
