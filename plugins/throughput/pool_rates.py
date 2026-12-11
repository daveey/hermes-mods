"""Read-only CP minute observations; no pool access or inferred fleet coverage.

The legacy module name is retained for import compatibility. Existing stored
minutes lack lane attribution and a complete-fleet coverage receipt, so they
cannot establish a fleet/lane rate, even when their observed subtotal is zero.
"""
import math
import time


def rates(body, now):
    result = {'source': 'cp_minutes', 'total': None, 'lanes': {},
              'minute': int(now // 60) * 60 - 60, 'observed_total': None,
              'coverage': 'unknown'}
    rows = body.get('rows') if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) > 4096:
        return result
    total, seen = 0, set()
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
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            return result
        total += value
    # A present numeric zero is an observed zero, never complete fleet coverage.
    if any(isinstance(r, list) and len(r) == 5 and r[1] == 'tokens_io'
           and r[4] > 0 and r[3] is not None for r in rows):
        result['observed_total'] = total
    return result


def fetch(cp, store):
    now = time.time()
    body = None
    try:
        minute = int(now // 60) * 60 - 60
        body = store._cp('GET', '/v1/stores/throughput/bucketed-sampled', params={
            'since': minute, 'until': minute + 60, 'bucket_s': 60})
        result = rates(body, now)
        # Lane inventory is not evidence of token reporting or known idle zero.
        inventory = cp('/v1/lanes')
        result['lanes'] = {r['name']: None for r in inventory['lanes']
                           if isinstance(r, dict) and isinstance(r.get('name'), str)}
        if int(time.time() // 60) != int(now // 60):
            raise ValueError('minute rolled during read')
    except Exception:
        result = rates(None, now)
    return dict(result, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)))
