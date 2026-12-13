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
from pathlib import Path
from typing import Any, Iterable, Optional

from . import cards as cards_mod
from .overhead import is_overhead_card, classify_card_category
from .series import RANGES, order_gateways
from .store import Store, minute_of
from .value_store import ValueStore, make_item_id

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


def _event_is_overhead(event: dict[str, Any], stored_categories: Optional[dict[str, str]] = None) -> bool:
    """True only for positive settlement events booked on a Hermes/meta overhead card.

    Never filters human overrides, rework/failure/clawback penalties, or negative deltas
    (e.g. non-converging replan ``-1.5`` rework penalties targeting product cards).
    """
    if str(event.get("event_kind") or "") != "settled":
        return False
    if float(event.get("delta") or 0.0) < 0.0:
        return False
    if str(event.get("item_kind") or "") != "card":
        return False
    if stored_categories is not None:
        cat = stored_categories.get(str(event.get("item_id") or ""))
        if cat in ("product", "platform"):
            return False
        if cat == "ceremony":
            return True
    return is_overhead_card(str(event.get("title") or ""))


def _merge_card_counts(
    value_store: ValueStore,
    window_events: list[dict[str, Any]],
    since: float,
    until: float,
) -> dict[str, Any]:
    """Three disjoint source categories; legacy overhead fields alias ceremony."""
    breakdown = value_store.card_breakdown(since, until)
    if breakdown["total_cards"]:
        return breakdown
    # Direct-event callers lack source lane metadata; classify titles and dedupe
    # per item, retaining the legacy penalty/override precedence over ceremony.
    categories: dict[str, str] = {}
    for event in window_events:
        if str(event.get("item_kind") or "") != "card":
            continue
        iid = str(event.get("item_id") or "")
        if not iid:
            continue
        category = "ceremony" if _event_is_overhead(event) else classify_card_category(str(event.get("title") or ""))[0]
        if not _event_is_overhead(event) and category == "ceremony":
            category = "product"
        if iid not in categories or category != "ceremony":
            categories[iid] = category
    counts = {f"{category}_cards": sum(c == category for c in categories.values())
              for category in ("product", "platform", "ceremony")}
    total = sum(counts.values())
    ratio = round(100.0 * counts["ceremony_cards"] / total, 1) if total else None
    return {**counts, "overhead_cards": counts["ceremony_cards"], "total_cards": total,
            "ceremony_ratio_pct": ratio, "overhead_ratio_pct": ratio}


EFFICIENCY_FIELDS = ("waste_token_share_pct", "merged_prs_per_mtok", "by_lane", "top_token_sinks")


def efficiency_summary(value_store: ValueStore, since: float, until: float) -> dict[str, Any]:
    """Join current CP whole-run attribution to windowed signed value events."""
    empty = dict(waste_token_share_pct=None, merged_prs_per_mtok=None, by_lane=[], top_token_sinks=[])
    ledger = value_store.efficiency_ledger(int(until - since))
    if ledger is None:
        return empty
    totals = ledger.get("totals") or {}
    lane_values = value_store.lane_net_deltas(since, until)
    lanes = []
    for row in ledger.get("by_lane") or []:
        tokens = int(row.get("total_tokens") or 0)
        net = lane_values.get(str(row.get("lane") or ""), 0.0)
        lanes.append(dict(lane=row.get("lane"), tokens=tokens,
                          waste_token_share_pct=row.get("waste_token_share_pct"),
                          merged_prs=int(row.get("merged_pr_count") or 0),
                          net_value=round(net, 3), val_per_mtok=round(net * 1e6 / tokens, 2) if tokens else None))
    # Rank the complete ledger population before truncation. CP's token-ranked
    # top_sinks only enriches descriptors; it is not the candidate boundary.
    candidates = {str(cid): {**facts, "card_id": str(cid)}
                  for cid, facts in (ledger.get("cards_by_id") or {}).items()
                  if int(facts.get("total_tokens") or 0) > 0}
    for row in ledger.get("top_sinks") or []:
        cid = str(row["card_id"])
        candidates[cid] = {**candidates.get(cid, {}), **row}
    sinks = list(candidates.values())
    net_values = defaultdict(float)
    for event in value_store.events_in(since, until):
        net_values[event["item_id"]] += float(event["delta"])
    for row in sinks:
        iid = make_item_id("card", row["card_id"])
        row["item_id"] = iid
        row["net_value"] = round(net_values[iid], 3)
    sinks.sort(key=lambda row: (row["net_value"] > 0, -int(row.get("total_tokens") or 0), row["card_id"]))
    sinks = sinks[:25]
    # Bounded descriptor lookup after global ranking. Unknown labels are explicit,
    # never a reason to drop a high-priority sink from complete ledger evidence.
    items = value_store.get_items(row["item_id"] for row in sinks)
    for row in sinks:
        row.setdefault("title", (items.get(row["item_id"]) or {}).get("title") or row["card_id"])
        row.setdefault("lane", None)
        row.setdefault("status", None)
    return dict(waste_token_share_pct=totals.get("waste_token_share_pct"),
                merged_prs_per_mtok=totals.get("merged_prs_per_mtok"),
                by_lane=lanes, top_token_sinks=sinks,
                efficiency_basis={"source": "cp_efficiency_ledger", "population": "whole counters of runs intersecting the window", "requested_duration_seconds": int(until - since), "source_since": ledger.get("since"), "source_until": ledger.get("until"), "freshness": "source timestamps unavailable" if ledger.get("until") is None else "source timestamp supplied", "value_event_since": since, "value_event_until": until, "tokens": totals.get("total_tokens"), "classification": "failed/cancelled, pre-winner, archived-unmerged, nonblocking, scout/critic/promoter/retro/judge/shepherd/accelerate/vetter; not avoidable waste"})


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
    raw_all_events = value_store.events_in(lookback_since, until)
    stored_cats = value_store.card_categories(
        str(e.get("item_id") or "") for e in raw_all_events if str(e.get("item_kind") or "") == "card"
    )
    all_events = [e for e in raw_all_events if not _event_is_overhead(e, stored_cats)]

    raw_window_events = [e for e in raw_all_events if since <= float(e["created_at"]) < until]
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
    card_counts = _merge_card_counts(value_store, raw_window_events, since, until)
    efficiency = efficiency_summary(value_store, since, until)

    return {
        **efficiency,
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
            "net_product_value": net_total,
            "rate_per_min": rate_per_min,
            "rate_per_hour": rate_per_hour,
            "window_min": roll_min,
            "tokens_io": None if tokens_io is None else round(tokens_io),
            "val_per_mtok": val_per_mtok,
            "value_per_token_basis": {
                "numerator": "signed product value events in window",
                "denominator": "hermes-llm sampled input + output in window",
                "source": "hermes_llm_sampled_io", "since": since, "until": until,
                "tokens": None if tokens_io is None else round(tokens_io),
                "comparable_to_run_ledger": False,
            },
            **card_counts,
            **stats,
            **efficiency,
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
    raw_events = value_store.events_in(since - CHIP_WINDOW_MIN * 60, until)
    stored_cats = value_store.card_categories(
        str(e.get("item_id") or "") for e in raw_events if str(e.get("item_kind") or "") == "card"
    )
    events = [e for e in raw_events if not _event_is_overhead(e, stored_cats)]
    has_data = len(events) > 0
    trailing_since = until - CHIP_WINDOW_MIN * 60
    raw_trailing = [e for e in raw_events if trailing_since <= float(e["created_at"]) < until]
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
    card_window_min = CHIP_WINDOW_MIN
    card_counts = _merge_card_counts(value_store, raw_trailing, trailing_since, until)
    if card_counts["total_cards"] == 0:
        # Look across the exact 6h sparkline span (excluding pre-window lookback) when trailing 60m had none.
        raw_span = [e for e in raw_events if since <= float(e["created_at"]) < until]
        card_counts = _merge_card_counts(value_store, raw_span, since, until)
        if card_counts["total_cards"] > 0:
            card_window_min = span_s // 60
    return {
        "has_data": has_data,
        "window_min": CHIP_WINDOW_MIN,
        "card_window_min": card_window_min,
        "gross": round(gross, 2),
        "lost": round(lost, 2),
        "net": round(net_1h, 2),
        "net_product_value": round(net_1h, 2),
        "rate_per_min": rate_per_min,
        "rate_per_hour": rate_per_hour,
        "val_per_mtok": val_per_mtok,
        **card_counts,
        "spark": spark,
    }


def _calibration_tokens(value_store: ValueStore) -> dict[str, int]:
    """One bounded CP read for recent card token totals; never read legacy replicas.

    Token metadata is advisory: an unavailable CP still permits human calibration,
    but unknown totals remain unknown (not fabricated zero-token measurements).
    """
    from . import value_scorer

    root = value_store.path.parent.parent.parent
    if value_store.path != root / "cache" / "throughput" / "value.sqlite":
        return {}
    try:
        cfg = value_scorer.aurora_config(root)
        if cfg is None:
            return {}
        payload = value_scorer.aurora_get(
            cfg[0], cfg[1], "/v1/cards",
            params={"include_terminal": "true", "order": "updated_desc", "view": "summary", "limit": 200},
            timeout=3.0,
        )
        return {
            make_item_id("card", card["id"]): int(card["spent_tokens"])
            for card in (payload or {}).get("cards", [])
            if isinstance(card, dict) and card.get("id")
            and isinstance(card.get("spent_tokens"), (int, float)) and card["spent_tokens"] >= 0
        }
    except Exception:
        return {}


def calibration_candidates(value_store: ValueStore, limit: int = 12) -> list[dict[str, Any]]:
    """Round-robin recent, unanchored card settlements across five score strata.

    Each stratum reads at most 200 recent items from the active ValueStore backend.
    Zero-score cards with known token totals are ranked by spend first. Remaining
    strata use recency; overlaps (notably regressions) appear only once. If a
    stratum is sparse, the others fill its slots. No scoring/model calls or writes.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    strata = [
        ("zero", "v.settled_value = 0"),
        ("regression", "v.is_self_regression = 1"),
        ("low", "v.settled_value BETWEEN 1 AND 2"),
        ("mid", "v.settled_value BETWEEN 5 AND 6"),
        ("high", "v.settled_value BETWEEN 7 AND 8"),
    ]
    pools = []
    with value_store._conn(read_only=True) as c:
        for stratum, predicate in strata:
            rows = c.execute(
                "SELECT v.item_id, v.kind, v.title, v.gateway, v.settled_value, "
                "v.rationale, v.is_self_regression, COALESCE(v.completed_at, v.updated_at) AS settled_at "
                "FROM value_items v WHERE v.kind='card' AND v.status='settled' AND " + predicate +
                " AND NOT EXISTS (SELECT 1 FROM calibration_examples a WHERE a.item_id=v.item_id) "
                "ORDER BY COALESCE(v.completed_at, v.updated_at) DESC, v.item_id LIMIT 200"
            ).fetchall()
            pools.append([dict(row, stratum=stratum) for row in rows])
    tokens = _calibration_tokens(value_store) if pools[0] else {}
    pools[0].sort(key=lambda row: (-(tokens.get(row["item_id"], -1)), -row["settled_at"], row["item_id"]))
    picked, seen = [], set()
    while len(picked) < limit and any(pools):
        for pool in pools:
            while pool and pool[0]["item_id"] in seen:
                pool.pop(0)
            if pool and len(picked) < limit:
                row = pool.pop(0)
                seen.add(row["item_id"])
                row["tokens"] = tokens.get(row["item_id"])
                picked.append(row)
    return picked


def _linked_cards_for_session(root: Optional[Path], session_id: str, replica_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    """Return Kanban cards created by ``session_id`` across Aurora Control Plane and SQLite replicas."""
    if replica_dir is not None:
        raise RuntimeError("Local card replicas are retired; Aurora is required")
    found: dict[str, dict[str, Any]] = {}
    if replica_dir is None and root is not None:
        try:
            from . import value_scorer
            cfg = value_scorer.aurora_config(root)
            if cfg is not None:
                resp = value_scorer.aurora_get(
                    cfg[0], cfg[1], "/v1/cards",
                    params={
                        "owning_session_id": session_id,
                        "include_terminal": "true",
                        "order": "updated_desc",
                        "view": "summary",
                        "limit": 200,
                    },
                    timeout=3.0,
                )
                for card in (resp or {}).get("cards") or []:
                    if not isinstance(card, dict) or not card.get("id"):
                        continue
                    t = str(card["id"])
                    meta = card.get("metadata") if isinstance(card.get("metadata"), dict) else {}
                    nb_raw = meta.get("non_blocking")
                    found[t] = {
                        "task_id": t,
                        "item_id": make_item_id("card", t),
                        "title": str(card.get("title") or t),
                        "lane": card.get("lane") or meta.get("lane"),
                        "tags": card.get("tags") or card.get("labels") or meta.get("tags") or meta.get("labels"),
                        "role": meta.get("role") or meta.get("repopt_role"),
                        "non_blocking": nb_raw if isinstance(nb_raw, bool) else None,
                        "task_status": str(card.get("status") or ""),
                        "created_at": value_scorer.parse_ts(card.get("created_at")) or 0.0,
                        "completed_at": value_scorer.parse_ts(card.get("completed_at")),
                    }
        except Exception:
            pass
    return sorted(found.values(), key=lambda x: x["created_at"], reverse=True)


def item_detail(
    value_store: ValueStore,
    raw_id: str,
    *,
    root: Optional[Path] = None,
    replica_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Current value state for one session or card (plus any Kanban cards spawned by that session)."""
    s = str(raw_id or "").strip()
    if not s:
        raise ValueError("id is required")
    kind = "card" if (s.startswith("card:") or s.startswith("t_")) else "session"
    item_id = make_item_id(kind, s)
    bare_id = item_id.split(":", 1)[1] if ":" in item_id else item_id

    item = value_store.get_item(item_id)
    events = value_store.item_events(item_id, limit=20)
    net_delta = round(sum(float(e["delta"]) for e in events), 2) if events else 0.0
    if kind == "card":
        net_delta = value_store.delivery_display_deltas([item_id]).get(item_id, net_delta)

    linked_cards: list[dict[str, Any]] = []
    linked_net = 0.0
    linked_est = 0.0
    linked_pending = 0
    linked_settled = 0
    linked_product = 0
    linked_overhead = 0
    if kind == "session":
        raw_cards = _linked_cards_for_session(root, bare_id, replica_dir=replica_dir)
        card_ids = [c["item_id"] for c in raw_cards]
        card_items = value_store.get_items(card_ids)
        card_deltas = value_store.items_net_deltas(card_ids)
        card_deltas.update(value_store.delivery_display_deltas(card_ids))
        for rc in raw_cards:
            iid = rc["item_id"]
            ci = card_items.get(iid)
            est = None if ci is None else ci.get("est_value")
            settled = None if ci is None else ci.get("settled_value")
            c_status = (ci or {}).get("status", "pending")
            t_status = str(rc.get("task_status") or "")
            if iid in card_deltas:
                c_net = round(float(card_deltas[iid]), 2)
            elif (
                ci is not None
                and c_status == "settled"
                and settled is not None
                and not int(ci.get("is_self_regression") or 0)
            ):
                # Preserve settled card credit after 14-day value_events retention pruning (items keep 90 days).
                df = 1.0 if ci.get("delivery_factor") is None else float(ci["delivery_factor"])
                c_net = round(float(settled) * df, 2)
            else:
                c_net = 0.0
            linked_net += c_net

            c_title = (ci or {}).get("title") or rc["title"]
            c_model = (ci or {}).get("scorer_model")
            c_is_ov = bool(
                (c_model == "deterministic" and (settled or 0.0) == 0.0 and c_status in ("settled", "skipped"))
                or is_overhead_card(
                    c_title,
                    lane=rc.get("lane"),
                    tags=rc.get("tags"),
                    role=rc.get("role"),
                    non_blocking=rc.get("non_blocking"),
                )
            )
            if c_is_ov:
                linked_overhead += 1
            else:
                linked_product += 1

            is_terminal_unsettled = (
                t_status in ("done", "archived")
                and c_status in ("pending", "estimated")
                and not c_is_ov
            )
            if c_status == "pending" or is_terminal_unsettled:
                linked_pending += 1
            elif c_status == "settled":
                linked_settled += 1
            if settled is None and est is not None and t_status not in ("done", "archived"):
                linked_est += float(est)
            linked_cards.append({
                "item_id": iid,
                "task_id": rc["task_id"],
                "title": c_title,
                "task_status": t_status,
                "status": c_status,
                "is_overhead": c_is_ov,
                "est_value": est,
                "settled_value": settled,
                "delivery_factor": None if ci is None else ci.get("delivery_factor"),
                "net_delta": c_net,
                "rationale": (ci or {}).get("rationale", ""),
                "scorer_model": c_model,
            })

    return {
        "item_id": item_id,
        "kind": kind,
        "found": item is not None,
        "item": item,
        "net_delta": net_delta,
        "events": [
            {
                "id": e["event_id"],
                "t": float(e["created_at"]),
                "delta": round(float(e["delta"]), 2),
                "raw_score": None if e.get("raw_score") is None else round(float(e["raw_score"]), 2),
                "kind": e["event_kind"],
                "rationale": e["rationale"],
            }
            for e in events
        ],
        "linked_cards": linked_cards,
        "linked_net_delta": round(linked_net, 2),
        "linked_est_total": round(linked_est, 1),
        "linked_pending_count": linked_pending,
        "linked_settled_count": linked_settled,
        "linked_product_count": linked_product,
        "linked_overhead_count": linked_overhead,
    }
