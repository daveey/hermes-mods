"""Shared stdlib-only Aurora Control Plane read helper for ``hermes-mods`` plugins.

Plugin directories are symlinked independently into ``~/.hermes/plugins/<name>``.
Consumers load this file from ``Path(__file__).resolve().parents[1]`` (or
``parents[2]`` for ``dashboard/`` modules) via ``runpy.run_path`` without modifying
``sys.path`` or depending on a plugin package name::

    import runpy
    from pathlib import Path
    _aurora = runpy.run_path(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))

Configuration resolution order (first non-empty wins per key):
1. Process environment (``os.environ``).
2. ``<hermes_root>/aurora-cp.env`` (supports ``KEY=value``, ``export KEY=value``,
   and single/double-quoted values).

Aurora is considered enabled when at least one feature flag in ``enable_keys`` is
truthy, ``opt_out_env`` (if provided) is not falsy, and a bearer token is present
(``HERMES_AURORA_CP_TOKEN``, ``HERMES_CP_API_TOKEN``, or ``HERMES_CONTROL_PLANE_TOKEN``).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TRUTHY = frozenset({"1", "true", "yes", "on"})
FALSY = frozenset({"0", "false", "no", "off"})

DEFAULT_CP_URL = "http://127.0.0.1:8780"
DEFAULT_ENABLE_KEYS = (
    "HERMES_AURORA_KANBAN",
    "HERMES_AURORA_THROUGHPUT",
    "HERMES_AURORA_SESSIONS",
)
TOKEN_KEYS = (
    "HERMES_AURORA_CP_TOKEN",
    "HERMES_CP_API_TOKEN",
    "HERMES_CONTROL_PLANE_TOKEN",
)


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a simple ``KEY=VALUE`` env file into a dict (missing/unreadable -> ``{}``)."""
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def config(
    root: Optional[Path] = None,
    *,
    enable_keys: tuple[str, ...] = DEFAULT_ENABLE_KEYS,
    opt_out_env: Optional[str] = None,
    default_url: str = DEFAULT_CP_URL,
) -> Optional[tuple[str, str]]:
    """Return ``(base_url, token)`` when Aurora Control Plane reads are enabled, else ``None``."""
    if opt_out_env and os.environ.get(opt_out_env, "").strip().lower() in FALSY:
        return None
    env_file = read_env_file(Path(root) / "aurora-cp.env") if root is not None else {}

    def _get(key: str) -> str:
        return (os.environ.get(key) or env_file.get(key) or "").strip()

    if not any(_get(k).lower() in TRUTHY for k in enable_keys):
        return None
    token = next((_get(k) for k in TOKEN_KEYS if _get(k)), "")
    if not token:
        return None
    base_url = (_get("HERMES_AURORA_CP_URL") or default_url).rstrip("/")
    return base_url, token


def get(
    base_url: str,
    token: str,
    path: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform an authenticated JSON ``GET`` against the Aurora Control Plane."""
    url = base_url.rstrip("/") + path
    if params:
        qs = urlencode({k: v for k, v in params.items() if v is not None})
        if qs:
            url = f"{url}?{qs}"
    req = Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}


def post(
    base_url: str,
    token: str,
    path: str,
    body: Any,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform an authenticated JSON ``POST`` against the Aurora Control Plane."""
    req = Request(
        base_url.rstrip("/") + path,
        data=json.dumps(body, default=str).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"},
    )
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}


def parse_ts(value: Any) -> Optional[float]:
    """Parse epoch seconds or an ISO-8601 timestamp string into float UTC epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def normalize_gateway(name: Optional[str], default: str = "hub") -> str:
    """Normalize an Aurora worker/host label (stripping leading ``hermes-``)."""
    if not name:
        return default
    s = str(name).strip()
    if not s:
        return default
    if s.startswith("hermes-"):
        s = s[len("hermes-"):]
    return s or default


def _call_get(
    base_url: str,
    token: str,
    path: str,
    params: Optional[dict[str, Any]] = None,
    *,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    if getter is not None:
        return getter(path, params) or {}
    return get(base_url, token, path, params=params, timeout=timeout)


def list_cards(
    base_url: str,
    token: str,
    *,
    status: Optional[str] = None,
    include_terminal: Optional[bool] = None,
    owning_session_id: Optional[str] = None,
    limit: int = 500,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Fetch a page of cards from ``GET /v1/cards``."""
    params: dict[str, Any] = {"limit": int(limit)}
    if status is not None:
        params["status"] = status
    if include_terminal is not None:
        params["include_terminal"] = "true" if include_terminal else "false"
    if owning_session_id is not None:
        params["owning_session_id"] = owning_session_id
    resp = _call_get(base_url, token, "/v1/cards", params, timeout=timeout, getter=getter)
    return [c for c in (resp.get("cards") or []) if isinstance(c, dict)]


def get_card(
    base_url: str,
    token: str,
    card_id: str,
    *,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Fetch a single card detail payload (including ``runs`` and ``comments``) from ``GET /v1/cards/<id>``."""
    return _call_get(base_url, token, f"/v1/cards/{card_id}", None, timeout=timeout, getter=getter)


def list_sessions(
    base_url: str,
    token: str,
    *,
    sources: Optional[tuple[str, ...] | list[str] | set[str] | frozenset[str]] = None,
    order: str = "last_activity",
    limit: int = 80,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Fetch a page of sessions from ``GET /v1/sessions``."""
    params: dict[str, Any] = {"order": order, "limit": int(limit)}
    if sources:
        params["sources"] = ",".join(sorted(str(s) for s in sources))
    resp = _call_get(base_url, token, "/v1/sessions", params, timeout=timeout, getter=getter)
    return [s for s in (resp.get("sessions") or []) if isinstance(s, dict)]


def get_session(
    base_url: str,
    token: str,
    session_id: str,
    *,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> Optional[dict[str, Any]]:
    """Fetch one session dict from ``GET /v1/sessions/<id>``, or ``None``."""
    resp = _call_get(base_url, token, f"/v1/sessions/{session_id}", None, timeout=timeout, getter=getter)
    sess = resp.get("session")
    return sess if isinstance(sess, dict) else None


def session_messages(
    base_url: str,
    token: str,
    session_id: str,
    *,
    limit: int = 40,
    timeout: float = 5.0,
    getter: Optional[Callable[..., dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """Fetch session messages from ``GET /v1/sessions/<id>/messages``."""
    resp = _call_get(
        base_url,
        token,
        f"/v1/sessions/{session_id}/messages",
        {"limit": int(limit)},
        timeout=timeout,
        getter=getter,
    )
    return [m for m in (resp.get("messages") or []) if isinstance(m, dict)]
