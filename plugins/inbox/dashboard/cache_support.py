"""Snapshot fingerprints and generation-scoped cold-read singleflight."""
from __future__ import annotations

from concurrent.futures import Future
import threading

_LOCK = threading.Lock()
_PENDING: dict[tuple, Future] = {}


def cold(key, gather):
    """Share only reads in the same invalidation generation; never cache failures."""
    with _LOCK:
        pending = _PENDING.get(key)
        owner = pending is None
        if owner:
            pending = _PENDING[key] = Future()
    if not owner:
        return pending.result()
    try:
        payload = gather()
        pending.set_result(payload)
        return payload
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _LOCK:
            _PENDING.pop(key, None)


def asks_fingerprint(asks):
    if not isinstance(asks, list):
        return ()
    return tuple(sorted((
        str(a.get("id") or a.get("ask_id") or ""),
        str(a.get("card_id") or ""),
        str(a.get("state") or a.get("status") or ""),
        str(a.get("updated_at") or ""),
    ) for a in asks if isinstance(a, dict)))


def items_fingerprint(payload):
    if not isinstance(payload, dict):
        return ((), ())
    items = tuple(sorted(
        (str(i.get("session_id") or i.get("id") or ""), str(i.get("updated_at") or i.get("state") or ""))
        for i in (payload.get("items") or []) if isinstance(i, dict)
    ))
    return (items, asks_fingerprint(payload.get("asks")))

def evict_oldest(cache, max_entries):
    while len(cache) > max_entries:
        oldest_key = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest_key, None)
