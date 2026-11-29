"""Per-rule off switch for coach.

`COACH_OFF=rule1,rule2` (env, wins) or config `plugins.entries.coach.settings.off: [rule, ...]` (a list or a
comma string) names coach rules that never fire. It is read at every place a rule fires: agent hints and blocks,
reply-check rules, Desktop panels (the gate, including `tip:<id>` and `tips`) and the turn-start hints. The
existing per-rule switches (COACH_REPLY_RULES, COACH_LESSONS, COACH_TIPS, ...) keep working beside it.

The first time a listed rule would have fired in a session, `{"event": "off", "rule", "session_id"}` is logged
once, so coach stats show the rule as off, not merely quiet. An empty list (the default) changes nothing.

Stdlib only: every coach module loads it by path (module_cache.load_sibling), and the config read is cached for
CACHE_S seconds so a hot path (every tool call) does not reload config.yaml.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Iterable, Optional

CACHE_S = 15.0
_FALSE = ("", "none", "0", "off", "false", "no")

_lock = threading.Lock()
_cached: tuple[float, frozenset] = (0.0, frozenset())
_logged: set = set()


def _config_off() -> Any:
    # Older/no-core installs may not have this typed SystemExit subclass.
    # Only config unavailability is advisory; process interrupts still propagate.
    try:
        from hermes_cli.config_backend import ConfigBackendUnavailable
        unavailable = (ConfigBackendUnavailable,)
    except ImportError:
        unavailable = ()
    try:
        from hermes_cli.config import load_config_readonly  # type: ignore
        cfg = load_config_readonly() or {}
    except unavailable:
        return None
    except Exception:
        try:
            from hermes_cli.config import load_config  # type: ignore
            cfg = load_config() or {}
        except (Exception, *unavailable):
            return None
    try:
        return ((((cfg.get("plugins") or {}).get("entries") or {}).get("coach") or {}).get("settings") or {}).get("off")
    except Exception:
        return None


def parse(raw: Any) -> frozenset:
    """A rule set from a comma string or a list; "", "none", "off", "0" mean the empty set."""
    if raw is None:
        return frozenset()
    items: Iterable[Any] = raw if isinstance(raw, (list, tuple, set, frozenset)) else str(raw).split(",")
    out = {str(x).strip() for x in items if str(x).strip()}
    if len(out) == 1 and next(iter(out)).lower() in _FALSE:
        return frozenset()
    return frozenset(out)


def rules() -> frozenset:
    """The current off-list. The env is read on every call (tests and per-process overrides); config is cached."""
    env = os.environ.get("COACH_OFF")
    if env is not None:
        return parse(env)
    global _cached
    now = time.monotonic()
    with _lock:
        at, val = _cached
        if at and now - at < CACHE_S:
            return val
    val = parse(_config_off())
    with _lock:
        _cached = (now, val)
    return val


def reset_cache() -> None:
    global _cached
    with _lock:
        _cached = (0.0, frozenset())
        _logged.clear()


def is_off(*names: str, sid: str = "", log: Optional[Callable[[dict], Any]] = None) -> bool:
    """True when any of `names` (a rule and its aliases) is on the off-list. With `log`, the first hit per
    (session, rule) in this process logs {"event": "off"}."""
    try:
        off = rules()
    except Exception:
        return False
    if not off:
        return False
    hit = next((n for n in names if n and n in off), None)
    if hit is None:
        return False
    if log is not None:
        key = (sid or "", hit)
        with _lock:
            first = key not in _logged
            _logged.add(key)
        if first:
            try:
                log({"event": "off", "rule": hit, "session_id": sid or ""})
            except Exception:
                pass
    return True
