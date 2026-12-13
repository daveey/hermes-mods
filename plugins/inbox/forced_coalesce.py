"""Trailing coalescer for forced (?refresh=1) reads: callers arriving during a gather share the next one.

SSE-driven refreshes from every open client used to run one full gather each, GIL-serialised
(8 parallel ~1.8s vs 0.2s alone).
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Hashable, Optional


class _State:
    __slots__ = ("arrived", "covered", "running", "result")

    def __init__(self) -> None:
        self.arrived = self.covered = 0
        self.running = False
        self.result: Optional[Dict[str, Any]] = None


_COND = threading.Condition()
_STATES: dict[Hashable, _State] = {}


def forced(key: Hashable, fence: Callable[[], None], refresh: Callable[[Hashable], Dict[str, Any]]) -> Dict[str, Any]:
    """Return a canonical read that started after this call; fence() runs before each shared gather."""
    with _COND:
        st = _STATES.setdefault(key, _State())
        st.arrived += 1
        mine = st.arrived
        while True:
            if st.covered >= mine and st.result is not None:
                return st.result
            if not st.running:
                break
            _COND.wait()
        st.running = True
        cover = st.arrived
    try:
        fence()
        payload = refresh(key)
    except BaseException:
        with _COND:
            st.running = False
            _COND.notify_all()
        raise
    with _COND:
        st.covered, st.result, st.running = cover, payload, False
        _COND.notify_all()
    return payload
