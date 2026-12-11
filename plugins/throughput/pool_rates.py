"""Read-only view of the existing pool minute export; no collector or ledger."""
import json
import math
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen


def rates(body, now):
    """Use only the last complete minute of this process, never extrapolate."""
    unknown = {'source': 'pool_llm', 'total': None, 'lanes': {}, 'minute': None}
    if not isinstance(body, dict) or body.get('version') != 1:
        return unknown
    started = body.get('process_started_at')
    minute = int(now // 60) * 60 - 60
    if (not isinstance(started, int) or isinstance(started, bool)
            or started <= 0 or started / 1e9 > minute):
        return unknown
    rows = body.get('rows')
    if not isinstance(rows, list) or len(rows) > 4096:
        return unknown
    total, lanes, seen = 0, {}, set()
    for row in rows:
        if not isinstance(row, dict):
            return unknown
        stamp, value = row.get('minute'), row.get('tokens')
        if (not isinstance(stamp, int) or isinstance(stamp, bool)
                or not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            return unknown
        key = tuple(row.get(k) for k in ('minute', 'provider', 'model', 'kind', 'source_class', 'host', 'lane'))
        if (any(not isinstance(x, str) for x in key[1:]) or key in seen
                or row['kind'] not in ('io', 'cache') or stamp % 60
                or stamp not in (minute, minute + 60)):
            return unknown
        seen.add(key)
        if stamp != minute or row.get('kind') != 'io':
            continue
        total += value
        lane = row['lane']
        lanes[lane] = lanes.get(lane, 0) + value
    return {'source': 'pool_llm', 'total': total, 'lanes': lanes, 'minute': minute}


def fetch(root):
    now = time.time()
    try:
        base = os.environ.get('HERMES_POOL_LLM_URL', '').strip().rstrip('/')
        if not base:
            base = 'http://127.0.0.1:' + (os.environ.get('HERMES_POOL_LLM_PORT', '8765').strip() or '8765')
        token = os.environ.get('HERMES_POOL_LLM_TOKEN', '').strip()
        if not token:
            token = (Path(root) / 'pool-llm' / 'serve.token').read_text().strip()
        request = Request(base + '/v1/usage/minutes', headers={'Authorization': 'Bearer ' + token})
        with urlopen(request, timeout=2) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError('oversized pool export')
        if int(time.time() // 60) != int(now // 60):
            raise ValueError('minute rolled during read')
        result = rates(json.loads(raw), now)
    except Exception:
        result = {'source': 'pool_llm', 'total': None, 'lanes': {}, 'minute': None}
    return dict(result, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)))
