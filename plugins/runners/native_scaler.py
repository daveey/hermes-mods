"""Native Aurora CP scaler adapter for the runners dashboard API."""
import os
import re
import threading
import urllib.error
from pathlib import Path

SCALER_MAX_WORKERS = 10
_SLOT_RE = re.compile(r'worker-a[1-9][0-9]*')
_lock = threading.Lock()


def _cp_cfg(cp):
    hermes_root = Path(os.environ.get('HERMES_HOME') or (Path.home() / '.hermes')).expanduser()
    cfg = cp['config'](hermes_root, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
    return (cfg[0], cfg[1]) if cfg is not None else None


def fetch_status(cp, http_error):
    cfg = _cp_cfg(cp)
    if cfg is None:
        return None
    base_url, token = cfg
    try:
        status = cp['get'](base_url, token, '/v1/workers/scaler/status', timeout=3.0)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise http_error(503, 'scaler_unavailable') from None
    except Exception:
        raise http_error(503, 'scaler_unavailable') from None
    if not isinstance(status, dict) or not isinstance(status.get('config'), dict):
        raise http_error(503, 'invalid_scaler_response')
    if status['config'].get('mode') == 'off':
        return None
    return base_url, token, status


def limits_body(status):
    cfg = status['config']
    slots = status.get('slots') if isinstance(status.get('slots'), list) else []
    active = sum(1 for s in slots if isinstance(s, dict) and s.get('step') == 'ACTIVE')
    asg_max = min(len(slots), SCALER_MAX_WORKERS) if slots else SCALER_MAX_WORKERS
    return dict(ok=True, min=cfg.get('min_workers'), max=cfg.get('max_workers'), active=active, asg_max=asg_max)


def caps_body(status, *, mutation=False):
    cfg = status['config']
    default = cfg.get('slots_per_worker')
    raw_slots = status.get('slots') if isinstance(status.get('slots'), list) else []
    slots = []
    for row in raw_slots:
        if not isinstance(row, dict) or not isinstance(row.get('slot'), str) or not _SLOT_RE.fullmatch(row['slot']):
            continue
        step = row.get('step')
        delivery, adopted = (('delivered', True) if step == 'ACTIVE'
                             else ('not_live', None) if step in ('FREE', 'OFF')
                             else ('pending', False))
        entry = dict(slot=row['slot'], cap=default, override=False, delivery=delivery, adopted=adopted, error=None)
        if mutation:
            entry['applied'] = True
        slots.append(entry)
    return (dict(contract_version=1, ok=True, default=default, overrides={}, slots=slots)
            if mutation else dict(cap_default=default, slots=slots))


def _put_config(cp, base_url, token, current_cfg, updates, http_error):
    body = {k: v for k, v in current_cfg.items() if k != 'updated_at'}
    body.update(updates)
    try:
        resp = cp['request_json'](base_url, token, 'PUT', '/v1/workers/scaler/config', body=body, timeout=5.0)
    except Exception:
        raise http_error(503, 'scaler_unavailable') from None
    cfg = resp.get('config') if isinstance(resp, dict) else None
    if not isinstance(cfg, dict):
        raise http_error(503, 'invalid_scaler_response')
    return cfg


def get_limits(cp, http_error):
    native = fetch_status(cp, http_error)
    return None if native is None else limits_body(native[2])


def set_limits(cp, min_workers, max_workers, http_error):
    with _lock:
        native = fetch_status(cp, http_error)
        if native is None:
            return None
        base_url, token, status = native
        updated = _put_config(cp, base_url, token, status['config'],
                              {'min_workers': min_workers, 'max_workers': max_workers}, http_error)
        return limits_body({**status, 'config': updated})


def get_caps(cp, http_error):
    native = fetch_status(cp, http_error)
    return None if native is None else caps_body(native[2])


def set_caps(cp, keys, payload, http_error):
    with _lock:
        native = fetch_status(cp, http_error)
        if native is None:
            return None
        if keys != {'all'}:
            raise http_error(400, 'per-slot overrides unsupported by native scaler')
        base_url, token, status = native
        updated = _put_config(cp, base_url, token, status['config'],
                              {'slots_per_worker': payload['all']}, http_error)
        return caps_body({**status, 'config': updated}, mutation=True)


def limits_response(body, http_error):
    values = {key: body.get(key) for key in ('min', 'max', 'active')}
    asg = body.get('asg')
    asg_max = body.get('asg_max') if 'asg_max' in body else (asg.get('max') if isinstance(asg, dict) else None)
    if (not all(type(v) is int for v in values.values())
            or not 0 <= values['min'] <= values['max'] <= SCALER_MAX_WORKERS
            or not 0 <= values['active'] <= SCALER_MAX_WORKERS
            or type(asg_max) is not int or not 0 <= asg_max <= SCALER_MAX_WORKERS):
        raise http_error(503, 'invalid_scaler_response')
    return dict(contract_version=1, ok=True, **values, asg_max=asg_max)
