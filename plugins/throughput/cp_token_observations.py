"""Bounded CP lane inventory, independent from token observation coverage."""
import math


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1e100 and math.isfinite(value))


def lane_rate(row):
    """Measured rate or explicit observed lower bound, never inferred from cost.

    Callers must retain token_coverage: a lower bound is not a complete rate.
    Missing coverage and malformed counters remain unknown, including zero.
    """
    coverage = row.get('token_coverage')
    value = row.get('tokens_per_min')
    if coverage == 'complete' and number(value):
        return value
    known = row.get('known_tokens_per_min')
    if coverage == 'incomplete' and number(known) and known > 0:
        return known
    return None


def read(cp):
    """Read bounded per-lane token rates from CP /v1/usage/spend lane rows.

    Absent fields (older CP), incomplete coverage, malformed values, or a
    duplicate lane row stay None (unknown); never inferred from cost, titles,
    lifetime counters or interpolation. No detail fanout or collector.
    """
    if not callable(cp):
        return {}
    try:
        body = cp('/v1/usage/spend')
        if not isinstance(body, dict):
            return {}
        rows = body.get('lanes')
        if (body.get('source') != 'cp_run_usage' or not isinstance(rows, list)
                or len(rows) > 4096):
            return {}
        result, dup = {}, set()
        for row in rows:
            if not (isinstance(row, dict) and isinstance(row.get('lane'), str) and row['lane']):
                continue
            lane = row['lane']
            if lane in result:
                dup.add(lane)
            result[lane] = lane_rate(row)
        for lane in dup:
            result[lane] = None
        return result
    except Exception:
        return {}
