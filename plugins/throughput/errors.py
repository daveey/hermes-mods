"""Rate-limit fallbacks: count every model call a provider refused with 429 / a rate or quota limit, per minute.

Core fires ``api_request_error`` once per failed API call (``agent/api_request_hooks.py``, in every Hermes process:
chats, Kanban card runs, cron). ``on_api_error`` counts the rate-limit ones in
``<root>/cache/throughput/api-errors.json`` under a file lock, so all processes on a root add to one count. The
sampler stores the last ``BACKFILL_MIN`` complete minutes as metric ``err:429`` (``sample``); with
``HERMES_AURORA_THROUGHPUT`` the store mirrors it into Aurora's ``aux_throughput_minutes``, where the control plane's
``GET /v1/churn`` adds it to ``rate_limits``. A colon metric stays out of the throughput charts (series.py).

Only the counts leave the process: no message, model or account. A host whose processes run no sampler (a pool
worker without a long-lived gateway) keeps its counts local; its rate-limited card runs still reach churn as
``quota_exhausted`` run outcomes.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

METRIC = "err:429"
KEEP_S = 3 * 3600
BACKFILL_MIN = 5
RATE_REASONS = frozenset({"rate_limit", "upstream_rate_limit"})


def errors_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / "api-errors.json"


def is_rate_limit(status_code: Any = None, reason: Any = None, error: Any = None) -> bool:
    if isinstance(status_code, int) and not isinstance(status_code, bool) and status_code == 429:
        return True
    r = str(getattr(reason, "value", reason) or "").lower()
    if r in RATE_REASONS:
        return True
    msg = str((error or {}).get("message") if isinstance(error, dict) else error or "").lower()
    return "429" in msg and ("rate" in msg or "too many" in msg)


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def note(root: Path, now: Optional[float] = None) -> None:
    """Count one rate-limited call in the minute of ``now``; forget minutes older than ``KEEP_S``."""
    import fcntl
    now = time.time() if now is None else now
    path = errors_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        floor = int(now - KEEP_S) // 60
        counts = {k: int(v) for k, v in (_read(path).get("rate_limits") or {}).items()
                  if str(k).lstrip("-").isdigit() and int(k) >= floor and isinstance(v, (int, float))}
        key = str(int(now) // 60)
        counts[key] = counts.get(key, 0) + 1
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"rate_limits": counts}))
        os.replace(tmp, path)
    finally:
        os.close(fd)


def count(root: Path, minute_start: int) -> float:
    cell = (_read(errors_path(root)).get("rate_limits") or {}).get(str(int(minute_start) // 60))
    return float(cell) if isinstance(cell, (int, float)) and not isinstance(cell, bool) else 0.0


def sample(root: Path, store, me: str, now: float) -> None:
    """Store the last ``BACKFILL_MIN`` complete minutes (rewritten each minute: a late count still lands)."""
    minute = int(now) // 60 * 60
    store.put(me, METRIC, [(m, count(root, m)) for m in (minute - 60 * k for k in range(1, BACKFILL_MIN + 1))])


def hook(root: Path):
    """The ``api_request_error`` callback for ``root``. Never raises: a count must not break a turn's recovery."""
    def on_api_error(status_code=None, reason=None, error=None, **_):
        try:
            if is_rate_limit(status_code, reason, error):
                note(root)
        except Exception:
            pass
    return on_api_error
