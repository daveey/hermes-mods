"""Snapshot fingerprints and generation-scoped cold-read singleflight."""
from __future__ import annotations

from concurrent.futures import Future
import asyncio
import contextvars
import threading


async def bounded_read(pending, budget, fallback):
    # A reader timeout must not cancel the shared refresh.
    try:
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(pending)), budget)
    except asyncio.TimeoutError:
        return fallback()


def background_refresh(key, generation, inflight, refreshing, lock, gather, log):
    """Share background reads only within one mutation generation and request context."""
    with lock:
        current = inflight.get(key)
        if current is not None and current[0] == generation():
            return current[1]
        pending = Future()
        inflight[key] = (generation(), pending)
        refreshing.add(key)
    ctx = contextvars.copy_context()

    def worker():
        try:
            pending.set_result(ctx.run(gather))
        except Exception as exc:
            pending.set_exception(exc)
            log.debug('inbox: background items refresh failed', exc_info=True)
        finally:
            with lock:
                if inflight.get(key, (None, None))[1] is pending:
                    refreshing.discard(key)
                    inflight.pop(key, None)

    threading.Thread(target=worker, name='inbox-items-refresh', daemon=True).start()
    return pending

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
