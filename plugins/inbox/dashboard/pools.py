"""Bounded, lazily-initialized ThreadPoolExecutors for the inbox dashboard API."""
from __future__ import annotations

import concurrent.futures
import threading

_LOCK = threading.Lock()
_POOLS: dict[str, concurrent.futures.ThreadPoolExecutor] = {}


def get(name: str, max_workers: int) -> concurrent.futures.ThreadPoolExecutor:
    """Return a named, bounded module-level ThreadPoolExecutor, creating it on first use."""
    if (pool := _POOLS.get(name)) is not None:
        return pool
    with _LOCK:
        if (pool := _POOLS.get(name)) is None:
            pool = _POOLS[name] = concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix=name
            )
        return pool
