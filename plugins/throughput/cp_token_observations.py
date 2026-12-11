"""Bounded CP lane inventory, independent from token observation coverage."""
import math


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1e100 and math.isfinite(value))


def read(cp):
    """Use the existing monetary projection only for lane names, never tokens.

    Normal workers do not publish lane_usage_samples in /v1/sessions.
    No available bounded lane response establishes measured token coverage;
    retain unknown instead of inferring rates from cost, lifetime counters,
    titles or rolling/interpolated estimates. No detail fanout or collector.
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
        return {row['lane']: None for row in rows
                if isinstance(row, dict) and isinstance(row.get('lane'), str) and row['lane']}
    except Exception:
        return {}
