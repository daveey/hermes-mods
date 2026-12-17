"""Bounded, lazily-initialized ThreadPoolExecutors for the inbox dashboard API."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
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


async def run(name: str, max_workers: int, fn, *args):
    """Run ``fn(*args)`` in the named bounded pool while preserving contextvars."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(get(name, max_workers), contextvars.copy_context().run, fn, *args)
