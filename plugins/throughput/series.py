"""The ``/v1/series`` payload: pool token spend plus gateway session/card activity.

``{now, since, bucket_s, range, local, gateways, series, recent, recent_minutes}``:
* Token metrics are keyed by ``token_groups`` (fleet pool, or models), not by gateway. Session/card metrics
  keep gateway keys. ``series[metric][group]`` = counts per bucket over ``[since, now)`` (oldest first), or ``null`` when the
  gateway doesn't report that metric. Inside an array, ``null`` = no sample in that bucket (never 0).
* ``recent[metric][gateway]`` = the last ``recent_minutes`` per-minute counts, for the "rate now" numbers
  (the average over the last 5 min on 1h, 15 min otherwise) whatever the range's bucket size.
* ``sampled[metric][gateway]`` (sampled metrics only: tokens, sessions) = sampled minutes per bucket. A bucket
  sampled for 7 of its 60 minutes holds 7 minutes of counts; its rate is the sum over those 7 minutes.
Counts, not rates: the Desktop divides by the sampled seconds (cards: ``bucket_s``) and scales to /s, /m or /h.
"""
from __future__ import annotations

import time
from typing import Iterable, Mapping, Optional

from .cards import EPHEMERAL, UNATTRIBUTED, CardEvent, classify, normalize_gateway, per_minute
from .store import MODEL_KINDS, RESERVED_MODELS, Store, minute_of

RANGES = {"1h": (60, 60), "6h": (360, 300), "24h": (1440, 900), "7d": (10080, 3600)}  # minutes, bucket seconds
METRICS = ("tokens_io", "tokens_cache", "sess_in", "sess_out", "cards_in", "cards_out")
STORE_METRICS = METRICS[:4]
SESSION_METRICS = ("sess_in", "sess_out")
RECENT_MIN = 15
BYS = ("gateway", "model")
TOP_MODELS = 8
UNIT_S = {"s": 1, "m": 60, "h": 3600}


def bucket_counts(per_min: Mapping[int, Optional[float]], since: int, until: int, bucket_s: int,
                  missing_is_zero: bool) -> list[Optional[float]]:
    """Sum per-minute counts into buckets over ``[since, until)``. With ``missing_is_zero`` an absent minute is 0
    (cards: every event is in the replica); otherwise a bucket with no sampled minute is None."""
    n = (until - since) // bucket_s
    out: list[Optional[float]] = [0 if missing_is_zero else None] * n
    for m, v in per_min.items():
        if v is None or not since <= m < until:
            continue
        b = (m - since) // bucket_s
        out[b] = (out[b] or 0) + v
    return out


def rate(count: Optional[float], seconds: float, unit: str) -> Optional[float]:
    """A count over ``seconds`` as a rate per s/m/h (None stays None)."""
    if count is None:
        return None
    return count * UNIT_S[unit] / seconds


def order_gateways(names: Iterable[str]) -> list[str]:
    names = set(n for n in names if n)
    tail = [n for n in (EPHEMERAL, UNATTRIBUTED) if n in names]
    head = ["hub"] if "hub" in names else []
    rest = sorted(names - set(tail) - set(head))
    return head + rest + tail


def pool_token_series(store: Store, since: int, until: int, bucket_s: int, r_since: int,
                      *, by: str = "model") -> tuple[list, dict, dict, dict]:
    """Canonical pool token counts and union-minute coverage, with no session-counter fallback.

    Pool labels identify resolved providers/models, not callers. The gateway view therefore exposes one
    fleet-wide ``pool`` group, never an allocation to the scraper host. The model view ranks real models,
    preserving wire ``other``/``unreported`` only when present; it invents no scalar residual. Missing
    telemetry stays null; observed zero remains zero. Coverage is wall minutes, not replica-minutes.
    """
    start = min(since, r_since)
    try:
        rows = store.pool_minutes(start, until)
    except Exception:
        rows = {}  # token telemetry outage must not hide independent session/card telemetry
    mins = {kind: {} for kind in MODEL_KINDS}
    for (_provider, model, kind), per in rows.items():
        metric = {"io": "tokens_io", "cache": "tokens_cache"}.get(kind)
        if metric is None:
            continue
        target = mins[metric].setdefault(model if by == "model" else "pool", {})
        for minute, value in per.items():
            if start <= minute < until:
                target[minute] = target.get(minute, 0.0) + value
    # Empty counter rows are not a sample and must not create measured-zero models.
    mins = {kind: {name: per for name, per in models.items() if per}
            for kind, models in mins.items()}
    totals: dict[str, float] = {}
    for kind in MODEL_KINDS:
        for model, per in mins[kind].items():
            if model not in RESERVED_MODELS:
                totals[model] = totals.get(model, 0.0) + sum(v for m, v in per.items() if since <= m < until)
    ranked = sorted(totals, key=lambda m: (-totals[m], m))
    top, rest = ranked[:TOP_MODELS], ranked[TOP_MODELS:]
    have_data = any(mins[k] for k in MODEL_KINDS)
    has_other = any("other" in mins[k] for k in MODEL_KINDS)
    has_unreported = any("unreported" in mins[k] for k in MODEL_KINDS)
    models = top + (["other"] if rest or has_other else []) + (["unreported"] if has_unreported else [])
    if not have_data:
        models = []
    series: dict = {}
    sampled: dict = {}
    recent: dict = {}

    def bucket(per_model, covered, names, lo, hi, size):
        """Sum ``names`` per bucket; every covered minute counts (0 when no row), an uncovered bucket is None."""
        arr: list = [None] * ((hi - lo) // size)
        for minute in covered:
            if lo <= minute < hi:
                b = (minute - lo) // size
                arr[b] = (arr[b] or 0.0) + sum(per_model.get(x, {}).get(minute, 0.0) for x in names)
        return arr

    def coverage(per_model, names):
        return {m for name in names for m in per_model.get(name, {})}

    def counts(covered):
        return bucket_counts({m: 1 for m in covered}, since, until, bucket_s, True)

    for kind in MODEL_KINDS:
        per_model = mins[kind]
        series[kind], sampled[kind], recent[kind] = {}, {}, {}
        for model in models:
            names = ["other", *rest] if model == "other" else [model]
            # Another model's observation is not evidence of a zero here.
            covered = coverage(per_model, names)
            series[kind][model] = bucket(per_model, covered, names, since, until, bucket_s)
            sampled[kind][model] = counts(covered)
            recent[kind][model] = bucket(per_model, covered, names, r_since, until, 60)
    # The cache toggle needs each group's UNION of io/cache sampled minutes.
    sampled['tokens'] = {}
    for model in models:
        names = ["other", *rest] if model == "other" else [model]
        combined = set().union(*(coverage(mins[kind], names) for kind in MODEL_KINDS))
        sampled['tokens'][model] = counts(combined)
    # Stacked model contributions need one wall-minute denominator, not
    # independently normalized rates. Keep each model's own unknown coverage above.
    fleet_coverage = {kind: set().union(*mins[kind].values()) for kind in MODEL_KINDS}
    sampled['token_stack'] = {kind: counts(covered) for kind, covered in fleet_coverage.items()}
    sampled['token_stack']['tokens'] = counts(set().union(*fleet_coverage.values()))
    return models, series, sampled, recent


def model_token_series(store: Store, since: int, until: int, bucket_s: int, r_since: int):
    """Compatibility entry point for the canonical pool's model breakdown."""
    return pool_token_series(store, since, until, bucket_s, r_since)


def build(store: Store, card_events: dict, machines: Iterable[str], local: str, range_key: str,
          now: Optional[float] = None, by: str = "gateway",
          value_summary: Optional[Mapping] = None) -> dict:
    """``by="gateway"`` (default): the payload described above. ``by="model"``: same keys, plus ``by: "model"`` and
    ``models`` (ordered); ``series``/``sampled``/``recent`` of ``tokens_io``/``tokens_cache`` are then keyed by model
    (aggregated across providers, see ``model_token_series``) while sessions, cards and ``gateways`` are unchanged.
    Tokens otherwise use ``token_groups=["pool"]``, a fleet-wide group independent of gateway identity.
    Session/card data retains its gateway attribution. No pool scraper label is caller attribution.

    Also includes top-level ``product_cards_in`` / ``product_cards_out`` and ``overhead_cards_in`` /
    ``overhead_cards_out`` per-gateway bucketed series (plus ``recent_*`` counterparts) and ``product_summary``
    separating real product throughput from Hermes/meta overhead.
    """
    if range_key not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    if by not in BYS:
        raise ValueError(f"by must be one of {', '.join(BYS)}")
    minutes, bucket_s = RANGES[range_key]
    until = minute_of(time.time() if now is None else now)
    since = until - minutes * 60
    r_since = until - RECENT_MIN * 60

    reporting = {(g, m) for g, m in store.reporters(until) if m in SESSION_METRICS}
    stored, cover = store.bucketed_sampled(since, until, bucket_s)
    recent_stored = store.bucketed(r_since, until, 60)
    # Registry membership, not historical actor/store rows, establishes gateway identity. Without any registry
    # (both unreadable) the gateways that reported metrics stand in, still minus actors, probes and card ids.
    local = normalize_gateway(local)
    pool = machines if machines else [g for g, _ in reporting]
    known = {normalize_gateway(n) for n in [*pool, local]
             if classify(n) not in (EPHEMERAL, UNATTRIBUTED)}

    def remap(events):
        """Card events with their gateway reduced to a known one (aliases normalized, actors -> unattributed);
        CardEvent overhead/lane metadata is kept."""
        out = []
        for ev in events or ():
            gw = classify(ev[1], known)
            if gw == ev[1]:
                out.append(ev)
            elif isinstance(ev, CardEvent):
                out.append(CardEvent(ev[0], gw, is_overhead=ev.is_overhead, lane=ev.lane,
                                     overhead_reason=ev.overhead_reason, category=ev.category))
            else:
                out.append((ev[0], gw, *ev[2:]))
        return out

    card_events = {k: remap(v) if isinstance(v, list) else v for k, v in card_events.items()}
    win_start = min(since, r_since)
    raw_created = card_events.get("created", [])
    raw_done = card_events.get("done", [])
    created = per_minute(raw_created, win_start, until)
    done = per_minute(raw_done, win_start, until)

    def _split_pair(prod_key: str, over_key: str, raw: list):
        if prod_key in card_events or over_key in card_events:
            return per_minute(card_events.get(prod_key, []), win_start, until), per_minute(card_events.get(over_key, []), win_start, until)
        return per_minute(raw, win_start, until, category="product"), per_minute(raw, win_start, until, overhead=True)

    has_explicit_split = any(
        k in card_events for k in ("product_created", "overhead_created", "product_done", "overhead_done")
    )
    has_product_split = has_explicit_split or not (
        card_events.get("has_classification") is False and bool(raw_created or raw_done)
    )
    if has_product_split:
        prod_created, over_created = _split_pair("product_created", "overhead_created", raw_created)
        prod_done, over_done = _split_pair("product_done", "overhead_done", raw_done)
    else:
        prod_created = over_created = prod_done = over_done = {}

    platform_created = per_minute(card_events.get("platform_created", raw_created), win_start, until, category="platform")
    platform_done = per_minute(card_events.get("platform_done", raw_done), win_start, until, category="platform")

    def canonical_rows(rows):
        out = {}
        # Prefer canonical observations when the alias and canonical both exist.
        for (g, metric), values in sorted(rows.items(), key=lambda item: item[0][0].startswith('hub:gw:')):
            name = normalize_gateway(g)
            if name in known:
                out.setdefault((name, metric), values)
        return out
    reporting = {(normalize_gateway(g), m) for g, m in reporting if normalize_gateway(g) in known}
    stored, cover, recent_stored = map(canonical_rows, (stored, cover, recent_stored))
    gateways = order_gateways([*known, EPHEMERAL, UNATTRIBUTED])
    series: dict = {m: {} for m in METRICS}
    recent: dict = {m: {} for m in METRICS}
    sampled: dict = {m: {} for m in STORE_METRICS}
    split_sources = (
        ("product_cards_in", prod_created),
        ("product_cards_out", prod_done),
        ("overhead_cards_in", over_created),
        ("overhead_cards_out", over_done),
        ("platform_cards_in", platform_created),
        ("platform_cards_out", platform_done),
        ("ceremony_cards_in", over_created),
        ("ceremony_cards_out", over_done),
    )
    split_series: dict[str, dict] = {
        k: {} for name, _ in split_sources for k in (name, f"recent_{name}")
    } if has_product_split else {}
    nb = minutes * 60 // bucket_s
    for g in gateways:
        for m in SESSION_METRICS:
            if (g, m) in reporting:
                series[m][g] = stored.get((g, m), [None] * nb)
                sampled[m][g] = cover.get((g, m), [0] * nb)
                recent[m][g] = recent_stored.get((g, m), [None] * RECENT_MIN)
            else:
                series[m][g] = recent[m][g] = sampled[m][g] = None
        for m, src in (("cards_in", created), ("cards_out", done)):
            series[m][g] = bucket_counts(src.get(g, {}), since, until, bucket_s, True)
            recent[m][g] = bucket_counts(src.get(g, {}), r_since, until, 60, True)
        if has_product_split:
            for name, src in split_sources:
                split_series[name][g] = bucket_counts(src.get(g, {}), since, until, bucket_s, True)
                split_series[f"recent_{name}"][g] = bucket_counts(src.get(g, {}), r_since, until, 60, True)

    product_cards_out = split_series.get("product_cards_out", {})
    overhead_cards_out = split_series.get("overhead_cards_out", {})
    prod_total = int(sum(sum(v or 0 for v in arr) for arr in product_cards_out.values()))
    over_total = int(sum(sum(v or 0 for v in arr) for arr in overhead_cards_out.values()))
    platform_total = int(sum(sum(v or 0 for v in arr) for arr in split_series.get("platform_cards_out", {}).values()))
    total_cards = prod_total + platform_total + over_total
    overhead_ratio_pct = round(100.0 * over_total / total_cards, 1) if total_cards > 0 else None
    prod_per_min = round(prod_total / float(minutes), 4)
    over_per_min = round(over_total / float(minutes), 4)

    net_value = None
    val_per_mtok = None
    if isinstance(value_summary, Mapping):
        if value_summary.get("net_product_value") is not None:
            net_value = value_summary.get("net_product_value")
        elif value_summary.get("net") is not None:
            net_value = value_summary.get("net")
        if value_summary.get("val_per_mtok") is not None:
            val_per_mtok = value_summary.get("val_per_mtok")
        # Fallback to value_summary's overhead ratio when card events lacked per-card metadata.
        if card_events.get("has_classification") is False and over_total == 0:
            vs_ov = value_summary.get("overhead_cards")
            vs_pr = value_summary.get("product_cards")
            vs_pl = value_summary.get("platform_cards", 0)
            if isinstance(vs_ov, int) and isinstance(vs_pr, int) and isinstance(vs_pl, int) and (vs_ov + vs_pr + vs_pl) > 0:
                prod_total = vs_pr
                over_total = vs_ov
                platform_total = vs_pl
                total_cards = vs_pr + vs_pl + vs_ov
                overhead_ratio_pct = round(100.0 * vs_ov / total_cards, 1)
                win_m = float(value_summary.get("card_window_min") or value_summary.get("window_min") or minutes)
                prod_per_min = round(vs_pr / win_m, 4)
                over_per_min = round(vs_ov / win_m, 4)

    product_summary = {
        "product_cards": prod_total,
        "platform_cards": platform_total,
        "ceremony_cards": over_total,
        "ceremony_ratio_pct": overhead_ratio_pct,
        "overhead_cards": over_total,
        "total_cards": total_cards,
        "overhead_ratio_pct": overhead_ratio_pct,
        "product_cards_per_min": prod_per_min,
        "overhead_cards_per_min": over_per_min,
        "net_value": net_value,
        "val_per_mtok": val_per_mtok,
    }

    out = {"now": until, "since": since, "bucket_s": bucket_s, "range": range_key, "local": local,
           "gateways": gateways, "series": series, "sampled": sampled, "recent": recent,
           "recent_minutes": RECENT_MIN, **split_series, "product_summary": product_summary}
    groups, m_series, m_sampled, m_recent = pool_token_series(store, since, until, bucket_s, r_since, by=by)
    for kind in MODEL_KINDS:
        series[kind], sampled[kind], recent[kind] = m_series[kind], m_sampled[kind], m_recent[kind]
    sampled['tokens'] = m_sampled['tokens']
    sampled['token_stack'] = m_sampled['token_stack']
    out["token_source"] = "hermes_llm_pool_tokens_total"
    out["token_scope"] = "fleet"
    out["token_groups"] = groups
    if by == "model":
        out["by"] = "model"
        out["models"] = groups
    return out
