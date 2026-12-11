"""`hermes throttle` and `hermes value`: terminal CLI backed by `hermes-llm` pacing & Value Throughput."""
from __future__ import annotations

import re
import sys
import time
from typing import Optional

_AMOUNT = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKmM]?)\s*$")


def parse_per_min(text: str) -> Optional[float]:
    """Tokens per minute from `150` (thousands), `150k`, `1.5m`; None for `off`/`none`/`auto`/`budget`."""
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
    sub.add_parser("status", help="the hermes-llm pacing policy, fleet rate, and concurrency guidance (default)")
    put = sub.add_parser("set", help="set the fleet's token cap in thousands of tokens/min (150, 2m, 0, off)")
    put.add_argument("amount")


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
    from . import concurrency, store

    root = store.hermes_root()
    cur_now = time.time() if now is None else now
    st_body = store.get_router_status() or {}
    pacing = store.get_pacing() or (st_body.get("pacing") if isinstance(st_body.get("pacing"), dict) else {}) or {}
    rates = ((st_body.get("summary") or {}).get("rates") or {}) if isinstance(st_body, dict) else {}

    mode = str(pacing.get("mode") or "auto_budget")
    manual_tpm = int(pacing.get("manual_tok_per_min") or 0)
    if mode == "pause_background":
        cap_s: Optional[float] = 0.0
        user_cap_s: Optional[float] = 0.0
    elif mode == "manual_cap" and manual_tpm >= 0:
        cap_s = manual_tpm / 60.0
        user_cap_s = cap_s
    else:
        cap_s = None
        user_cap_s = None

    rate_tpm = rates.get("io_tok_per_min_1m")
    rate_s = (float(rate_tpm) / 60.0) if isinstance(rate_tpm, (int, float)) else None

    lines = [
        f"cap in force:   {fmt(cap_s)}" + (" (every call held)" if cap_s == 0 else ""),
        f"your cap:       {fmt(user_cap_s)}",
        f"pacing mode:    {mode}",
        f"fleet rate:     {fmt(rate_s)}",
    ]
    try:
        guidance = concurrency.evaluate(
            root,
            store.series_path(root),
            now=cur_now,
            throttle_status={"cap_per_s": cap_s, "holding": cap_s == 0 or bool(cap_s and rate_s and rate_s >= cap_s)},
            persist=False,
        )
        lines.append(_format_concurrency_line(guidance))
    except Exception:
        pass
    return lines


def set_cap(amount: str, now: Optional[float] = None) -> Optional[float]:
    """Update `hermes-llm` pacing policy via `PUT /admin/v1/pacing`; returns tokens/s (None = auto_budget)."""
    from . import store

    _ = now
    per_min = parse_per_min(amount)
    payload = store.pacing_for_cap(per_min, pacing_off=False)
    url = store.resolve_hermes_llm_url()
    store._hermes_llm_request(url, "PUT", "/admin/v1/pacing", payload=payload, timeout=3.0)
    return None if per_min is None else per_min / 60.0


def handler(args) -> int:
    try:
        if getattr(args, "throttle_cmd", None) == "set":
            value = set_cap(args.amount)
            print(f"token cap set to {fmt(value)} on hermes-llm")
        for line in status_lines():
            print(line)
        return 0
    except ValueError as exc:
        print(f"hermes throttle: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"hermes throttle: {exc}", file=sys.stderr)
        return 1


# --- `hermes value` CLI -----------------------------------------------------------------------------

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
    from . import concurrency, store, value_series, value_store

    root = store.hermes_root()
    vs = value_store.ValueStore(value_store.value_path(root))
    series_db = store.series_path(root)
    ts = store.Store(series_db)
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
        guidance = concurrency.evaluate(
            root,
            series_db,
            now=now,
            value_summary=s,
            persist=False,
        )
        lines.append(_format_concurrency_line(guidance))
    except Exception:
        pass
    return lines


def handler_value(args) -> int:
    from . import store, value_scorer, value_store

    root = store.hermes_root()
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
