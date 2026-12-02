"""Shared stdlib-only Aurora Control Plane read helper for ``hermes-mods`` plugins.

Plugin directories are symlinked independently into ``~/.hermes/plugins/<name>``.
Consumers load this file from ``Path(__file__).resolve().parents[1]`` (or
``parents[2]`` for ``dashboard/`` modules) through an importlib ``spec_from_file_location`` /
``module_from_spec`` / ``exec_module`` loader returning ``vars(module)`` (each consumer carries
the identical ``_load_helper_vars``), without modifying ``sys.path`` or depending on a plugin
package name. Never use ``runpy.run_path`` here: it rewrites the process-global ``sys.argv[0]``
while the helper executes, corrupting concurrent readers in the gateway::

    from pathlib import Path
    _aurora = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")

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
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


def is_real_urlopen(fn: Any) -> bool:
    """Return True when *fn* is the unmocked stdlib ``urllib.request.urlopen``."""
    return (
        getattr(fn, "__module__", None) == "urllib.request"
        and getattr(fn, "__qualname__", None) == "urlopen"
        and not hasattr(fn, "__wrapped__")
    )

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


def pytest_live_aurora_blocked(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True inside pytest (or a pytest child process) unless ``HERMES_AURORA_ALLOW_IN_PYTEST=1``."""
    src = os.environ if env is None else env
    if str(src.get("HERMES_AURORA_ALLOW_IN_PYTEST") or "").strip().lower() in TRUTHY:
        return False
    if src.get("PYTEST_CURRENT_TEST") or src.get("PYTEST_VERSION") or src.get("HERMES_TEST_ISOLATION"):
        return True
    if env is not None:
        return False
    try:
        from hermes_state_guard import _has_pytest_ancestor
        return bool(_has_pytest_ancestor())
    except Exception:
        return False


def is_live_control_plane_url(base_url: str) -> bool:
    """Return True when *base_url* targets the live production CP (port 8780, non-loopback, or malformed)."""
    try:
        parsed = urlparse(base_url)
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
    except ValueError:
        return True
    if not host or host not in ("127.0.0.1", "localhost", "::1"):
        return True
    return port in (None, 8780)


def is_live_postgres_dsn(dsn: str) -> bool:
    """Return True when *dsn* targets a live/default Postgres DB (non-loopback, malformed, or live hermes_local)."""
    try:
        parsed = urlparse(dsn)
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
        dbname = (parsed.path or "").lstrip("/").lower()
    except ValueError:
        return True
    if not host or host not in ("127.0.0.1", "localhost", "::1"):
        return True
    if dbname in ("", "hermes", "hermes_local", "postgres") and port in (None, 5432):
        return True
    return False


def _account_hermes_root() -> Optional[Path]:
    if sys.platform == "win32":
        return None
    try:
        import pwd
        return (Path(pwd.getpwuid(os.getuid()).pw_dir) / ".hermes").resolve()
    except Exception:
        return None


def protected_default_hermes_roots(default_home: Optional[Path] = None) -> list[Path]:
    """Return default ~/.hermes roots that pytest must never fall back to for live CP env/tokens."""
    roots: list[Path] = []
    base = default_home if default_home is not None else (Path.home() / ".hermes")
    abs_p = Path(os.path.abspath(str(base)))
    roots.append(abs_p)
    try:
        res_p = abs_p.resolve()
        if res_p not in roots:
            roots.append(res_p)
    except OSError:
        pass
    acct = _account_hermes_root()
    if acct is not None and acct not in roots:
        roots.append(acct)
    return roots


def _is_protected_hermes_dir(path: Path, protected: list[Path]) -> bool:
    """Return True if *path* is a protected ~/.hermes root or a named profile under it."""
    if path in protected:
        return True
    return path.parent.name == "profiles" and path.parent.parent in protected


def env_files_allowed_under_pytest(
    raw_home: Optional[str | Path],
    default_home: Optional[Path] = None,
    filenames: tuple[str, ...] = (".env", "aurora-cp.env"),
) -> bool:
    """Return True when *raw_home* is an isolated non-default dir whose env files do not alias ~/.hermes."""
    if not raw_home:
        return False
    raw_str = str(raw_home).strip()
    if not raw_str:
        return False
    protected = protected_default_hermes_roots(default_home)
    raw_abs = Path(os.path.abspath(os.path.expanduser(raw_str)))
    if _is_protected_hermes_dir(raw_abs, protected):
        return False
    try:
        if _is_protected_hermes_dir(raw_abs.resolve(), protected):
            return False
        for fname in filenames:
            cand = raw_abs / fname
            if cand.exists() and _is_protected_hermes_dir(cand.resolve().parent, protected):
                return False
    except OSError:
        return False
    return True


def live_cp_refusal_message(target: str) -> Optional[str]:
    """Return a refusal error message if *target* is a live CP URL inside pytest, else None."""
    if not (pytest_live_aurora_blocked() and is_live_control_plane_url(target)):
        return None
    return (
        f"Refusing live Aurora Control Plane call ({target}) inside pytest. "
        "Mock the HTTP transport, bind a test server on an ephemeral loopback port, "
        "or set HERMES_AURORA_ALLOW_IN_PYTEST=1."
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
    allow_env = True
    if root is not None and pytest_live_aurora_blocked():
        allow_env = env_files_allowed_under_pytest(root, filenames=("aurora-cp.env",))
    env_file = read_env_file(Path(root) / "aurora-cp.env") if (root is not None and allow_env) else {}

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
    if is_real_urlopen(urlopen):
        refusal = live_cp_refusal_message(base_url)
        if refusal:
            raise RuntimeError(refusal)
    url = base_url.rstrip("/") + path
    if params:
        qs = urlencode({k: v for k, v in params.items() if v is not None})
        if qs:
            url = f"{url}?{qs}"
    req = Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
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
