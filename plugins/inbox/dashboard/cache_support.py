"""Snapshot fingerprints and generation-scoped cold-read singleflight."""
from __future__ import annotations

from concurrent.futures import Future
import asyncio
import contextvars
import json
import threading
import time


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


_JSON_BYTES_LOCK = threading.Lock()
_JSON_BYTES_CACHE: dict[tuple, tuple[float, object, bytes]] = {}
_JSON_BYTES_CACHE_MAX = 64


def encode_json_bytes(slot_key: tuple, payload: object, fallback_encoder=None) -> bytes:
    """Serialize ``payload`` to compact UTF-8 JSON bytes off the event loop, memoized by identity.

    Large SWR snapshots (e.g. ``/loops`` ~3.3 MB and ``/loops/view``) otherwise trigger FastAPI's
    recursive ``jsonable_encoder`` + ``json.dumps`` synchronously on the single asyncio event loop
    thread (~240 ms per hit), stalling concurrent interactive routes such as ``/items``.
    Holding a strong reference to ``payload`` in ``_JSON_BYTES_CACHE`` prevents ``id()`` reuse
    aliasing while naturally dropping old snapshots as soon as a cache entry is replaced.
    """
    cacheable = isinstance(payload, dict)
    if cacheable:
        with _JSON_BYTES_LOCK:
            hit = _JSON_BYTES_CACHE.get(slot_key)
            if hit is not None and hit[1] is payload:
                return hit[2]
    try:
        raw = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            default=fallback_encoder,
        ).encode("utf-8")
    except TypeError:
        encoded = fallback_encoder(payload) if fallback_encoder is not None else payload
        raw = json.dumps(
            encoded,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    if cacheable:
        with _JSON_BYTES_LOCK:
            _JSON_BYTES_CACHE[slot_key] = (time.monotonic(), payload, raw)
            evict_oldest(_JSON_BYTES_CACHE, _JSON_BYTES_CACHE_MAX)
    return raw


def json_response(slot_key: tuple, payload: object):
    from fastapi import Response
    from fastapi.encoders import jsonable_encoder

    return Response(content=encode_json_bytes(slot_key, payload, jsonable_encoder), media_type="application/json")


class ProfileSnapshotCache:
    """Bounded SWR cache for sidecar/session profile payloads during card-only invalidation storms.

    Aurora Kanban ``cards`` SSE events only mutate Attention Inbox ``asks`` (never ``inbox.items``,
    ``inbox.discussions``, or ``pr`` ``social_sessions``). Caching ``_all_profile_payload(prof)``
    across ``cards``-only refreshes eliminates ~300 ms of redundant CP session/sidecar reads per
    forced ``/items?refresh=1`` while fencing immediately on any ``sessions``/resync/write event.
    """

    def __init__(self, *, ttl_s: float = 12.0, stale_ttl_s: float = 90.0, max_entries: int = 32) -> None:
        self.ttl_s = ttl_s
        self.stale_ttl_s = stale_ttl_s
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._gen = 0
        self._cache: dict[tuple[str, str], tuple[float, dict]] = {}
        self._refreshing: set[tuple[str, str]] = set()

    def invalidate(self) -> None:
        with self._lock:
            self._gen += 1
            self._cache.clear()

    def _compute_and_store(self, key: tuple[str, str], compute) -> dict:
        with self._lock:
            start_gen = self._gen
        data = compute()
        with self._lock:
            if self._gen == start_gen:
                self._cache[key] = (time.monotonic(), data)
                evict_oldest(self._cache, self.max_entries)
        return data

    def _schedule_bg(self, key: tuple[str, str], compute, log) -> None:
        with self._lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)
        ctx = contextvars.copy_context()

        def worker() -> None:
            try:
                ctx.run(self._compute_and_store, key, compute)
            except Exception:
                log.debug("inbox: background profile snapshot refresh failed", exc_info=True)
            finally:
                with self._lock:
                    self._refreshing.discard(key)

        threading.Thread(target=worker, name="inbox-profile-swr", daemon=True).start()

    def read(self, key: tuple[str, str], *, enabled: bool, cards_only: bool, compute, log) -> dict:
        if not enabled:
            return compute()
        if cards_only:
            now = time.monotonic()
            stale_hit = None
            with self._lock:
                hit = self._cache.get(key)
                if hit is not None:
                    age = now - hit[0]
                    if age < self.ttl_s:
                        return hit[1]
                    if age < self.stale_ttl_s:
                        stale_hit = hit[1]
            if stale_hit is not None:
                self._schedule_bg(key, compute, log)
                return stale_hit
        return self._compute_and_store(key, compute)


_PROFILE_CACHE = ProfileSnapshotCache()


def profile_cache() -> ProfileSnapshotCache:
    return _PROFILE_CACHE
