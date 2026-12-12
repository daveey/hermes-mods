"""Bounded CP lane inventory, independent from token observation coverage."""
import math


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1e100 and math.isfinite(value))


def lane_rate(row):
    """Measured lane tok/min, or None unless CP proved complete token coverage.

    CP publishes tokens_per_min only when every run in its 5-minute window has
    adjacent measured samples; anything else is null/incomplete. Cost, coverage
    of dollars and known_tokens_per_min (a lower bound) never produce a rate.
    """
    value = row.get('tokens_per_min')
    if row.get('token_coverage') == 'complete' and number(value):
        return value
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
