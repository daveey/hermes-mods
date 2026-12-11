"""Read-only CP observed token rates, independent of monetary burn.

Numeric values are observed subtotals, never assertions of complete fleet/lane
coverage. Missing observations are unknown; measured zero is zero. The legacy
module name and cp_minutes wire discriminator remain for UI compatibility.
"""
from .cp_token_observations import number, read
import time


def rates(body, now):
    result = {'source': 'cp_minutes', 'total': None, 'lanes': {},
              'minute': int(now // 60) * 60 - 60, 'observed_total': None,
              'coverage': 'unknown', 'lane_coverage': {}, 'basis': None}
    rows = body.get('rows') if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) > 4096:
        return result
    total, seen, observed = 0, set(), False
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            return result
        gateway, metric, bucket, value, sampled = row
        if not isinstance(gateway, str) or not isinstance(metric, str):
            return result
        if metric != 'tokens_io':
            continue
        if (bucket != 0 or isinstance(bucket, bool) or gateway in seen
                or not isinstance(sampled, int) or isinstance(sampled, bool)
                or sampled < 0):
            return result
        seen.add(gateway)
        if sampled == 0 or value is None:
            continue
        if not number(value):
            return result
        total += value
        observed = True
    # Partial observation is useful, but is not a complete-fleet receipt.
    if observed:
        result['observed_total'] = total
        result['total'] = total
        result['coverage'] = 'partial'
        result['basis'] = 'cp_minutes'
    return result


def fetch(cp, store):
    now = time.time()
    minute = int(now // 60) * 60 - 60
    result = rates(None, now)
    try:
        body = store._cp('GET', '/v1/stores/throughput/bucketed-sampled', params={
            'since': minute, 'until': minute + 60, 'bucket_s': 60})
        result = rates(body, now)
    except Exception:
        pass
    try:
        lanes, observations = read(cp, minute)
        for lane, value in observations.values():
            if lane:
                lanes[lane] = (lanes.get(lane) or 0) + value
        result['lanes'] = lanes
        result['lane_coverage'] = {name: 'unknown' if value is None else 'partial'
                                   for name, value in lanes.items()}
        # Two overlapping observation systems must never be added together.
        # The CP minute observation takes precedence, including numeric zero.
        if result['total'] is None and observations:
            result['total'] = result['observed_total'] = sum(v for _, v in observations.values())
            result['basis'] = 'cp_run_samples'
            result['coverage'] = 'partial'
    except Exception:
        pass
    if int(time.time() // 60) != int(now // 60):
        result = rates(None, now)
    return dict(result, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)))
