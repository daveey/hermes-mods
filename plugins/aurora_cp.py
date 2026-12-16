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
3. ``<hermes_root>/.env``.

Aurora is considered enabled when at least one feature flag in ``enable_keys`` is
truthy, ``opt_out_env`` (if provided) is not falsy, and (when ``require_token=True``,
the default) a bearer token is present (``HERMES_AURORA_CP_TOKEN``,
``HERMES_CP_API_TOKEN``, or ``HERMES_CONTROL_PLANE_TOKEN``).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import urllib.request
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

_ETAG_PATHS = frozenset({"/v1/cards", "/v1/workers"})
_ETAG_CACHE_MAX = 128
_ETAG_LOCK = threading.Lock()
_ETAG_CACHE: OrderedDict[tuple[str, str], tuple[str, str]] = OrderedDict()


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
    "HERMES_AURORA_PRIMARY",
    "HERMES_AURORA_KANBAN",
    "HERMES_AURORA_THROUGHPUT",
    "HERMES_AURORA_SESSIONS",
)
THROUGHPUT_ENABLE_KEYS = (
    "HERMES_AURORA_PRIMARY",
    "HERMES_AURORA_KANBAN",
    "HERMES_AURORA_THROUGHPUT",
    "HERMES_AURORA_STORES",
)
TOKEN_KEYS = (
    "HERMES_AURORA_CP_TOKEN",
    "HERMES_CP_API_TOKEN",
    "HERMES_CONTROL_PLANE_TOKEN",
)
URL_KEYS = (
    "HERMES_AURORA_CP_URL",
    "HERMES_CONTROL_PLANE_URL",
)
# Host-only terminal observers retain this exact transport configuration, never
# worker lease credentials. Product command environments are scrubbed separately.
TERMINAL_OBSERVER_ENV_KEYS = (*URL_KEYS, *TOKEN_KEYS,
                             "HERMES_AURORA_PRIMARY", "HERMES_AURORA_SESSIONS")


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


_ENV_FILE_LOCK = threading.Lock()
_ENV_FILE_CACHE: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}


def read_env_file_cached(path: Path) -> dict[str, str]:
    """Return a cached (mtime, size)-keyed parse of *path* via ``read_env_file``."""
    p = Path(path)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return read_env_file(p)
    key = str(p)
    try:
        st = p.stat()
    except OSError:
        with _ENV_FILE_LOCK:
            _ENV_FILE_CACHE.pop(key, None)
        return {}
    stamp = (st.st_mtime_ns, st.st_size)
    with _ENV_FILE_LOCK:
        hit = _ENV_FILE_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return dict(hit[1])
    parsed = read_env_file(p)
    with _ENV_FILE_LOCK:
        _ENV_FILE_CACHE[key] = (stamp, parsed)
    return dict(parsed)


def _read_root_env_layers(
    root: Optional[Path | str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    allow_env_files: Optional[bool] = None,
    include_dot_env: bool = True,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(cp_env, dot_env)`` for *root* after enforcing pytest isolation guards."""
    if root is None:
        return {}, {}
    root_path = Path(root).expanduser()
    fnames = (".env", "aurora-cp.env") if include_dot_env else ("aurora-cp.env",)
    if allow_env_files is None:
        allow_env_files = (
            not pytest_live_aurora_blocked(env)
            or env_files_allowed_under_pytest(root_path, filenames=fnames)
        )
    if not allow_env_files:
        return {}, {}
    cp_env = read_env_file_cached(root_path / "aurora-cp.env")
    dot_env = read_env_file_cached(root_path / ".env") if include_dot_env else {}
    return cp_env, dot_env


def read_root_env(
    root: Optional[Path | str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    allow_env_files: Optional[bool] = None,
    include_dot_env: bool = True,
    cp_overrides_dotenv: bool = True,
) -> dict[str, str]:
    """Read ``<root>/aurora-cp.env`` and ``<root>/.env`` (``aurora-cp.env`` overrides ``.env`` by default)."""
    cp_env, dot_env = _read_root_env_layers(
        root, env=env, allow_env_files=allow_env_files, include_dot_env=include_dot_env
    )
    merged: dict[str, str] = {}
    order = (dot_env, cp_env) if cp_overrides_dotenv else (cp_env, dot_env)
    for src in order:
        for k, v in src.items():
            sv = str(v or "").strip()
            if sv:
                merged[k] = sv
    return merged


def env_value(
    key: str,
    root: Optional[Path | str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    allow_env_files: Optional[bool] = None,
    include_dot_env: bool = True,
) -> str:
    """Resolve one env key with precedence ``os.environ`` > ``aurora-cp.env`` > ``.env``."""
    src = os.environ if env is None else env
    raw = str(src.get(key) or "").strip()
    if raw:
        return raw
    file_env = read_root_env(root, env=env, allow_env_files=allow_env_files, include_dot_env=include_dot_env)
    return str(file_env.get(key) or "").strip()


def is_flag_enabled(
    root: Optional[Path | str] = None,
    flag_keys: tuple[str, ...] = ("HERMES_AURORA_PRIMARY",),
    *,
    opt_out_env: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    allow_env_files: Optional[bool] = None,
    include_dot_env: bool = True,
) -> bool:
    """Return True when any flag in *flag_keys* resolves truthy (``os.environ`` > ``aurora-cp.env`` > ``.env``)."""
    src = os.environ if env is None else env
    file_env: Optional[dict[str, str]] = None

    def _get(k: str) -> str:
        nonlocal file_env
        v = str(src.get(k) or "").strip()
        if v:
            return v
        if file_env is None:
            file_env = read_root_env(root, env=env, allow_env_files=allow_env_files, include_dot_env=include_dot_env)
        return str(file_env.get(k) or "").strip()

    if opt_out_env and _get(opt_out_env).lower() in FALSY:
        return False
    return any(_get(k).lower() in TRUTHY for k in flag_keys)


def config(
    root: Optional[Path | str] = None,
    *,
    enable_keys: tuple[str, ...] = DEFAULT_ENABLE_KEYS,
    opt_out_env: Optional[str] = None,
    default_url: str = DEFAULT_CP_URL,
    require_token: bool = True,
    env: Optional[Mapping[str, str]] = None,
    allow_env_files: Optional[bool] = None,
    include_dot_env: bool = True,
) -> Optional[tuple[str, str]]:
    """Return ``(base_url, token)`` when Aurora Control Plane reads are enabled, else ``None``."""
    src = os.environ if env is None else env
    cp_env, dot_env = _read_root_env_layers(
        root, env=env, allow_env_files=allow_env_files, include_dot_env=include_dot_env
    )
    layers: tuple[Mapping[str, str], ...] = (src, cp_env, dot_env)

    def _resolve_group(keys: tuple[str, ...]) -> str:
        for layer in layers:
            for k in keys:
                v = str(layer.get(k) or "").strip()
                if v:
                    return v
        return ""

    if opt_out_env and _resolve_group((opt_out_env,)).lower() in FALSY:
        return None
    if not any(_resolve_group((k,)).lower() in TRUTHY for k in enable_keys):
        return None
    token = _resolve_group(TOKEN_KEYS)
    if require_token and not token:
        return None
    base_url = (_resolve_group(URL_KEYS) or default_url).rstrip("/")
    return base_url, token


def is_ephemeral_worker_home(raw_home: Optional[Path | str]) -> bool:
    """Return True when *raw_home* points inside a stateless ephemeral worker run directory."""
    if not raw_home:
        return False
    norm = str(raw_home).replace("\\", "/")
    if not norm.endswith("/"):
        norm += "/"
    return "/hermes-work/" in norm or "/hermes-worker/work/" in norm


def is_live_throughput_path(
    path: Path | str,
    *,
    env: Optional[Mapping[str, str]] = None,
    default_home: Optional[Path] = None,
) -> tuple[bool, str]:
    """Return ``(is_live, namespace)`` for ``<hermes_root>/[profiles/<p>/]cache/throughput/series.sqlite``."""
    src = os.environ if env is None else env
    resolved = Path(path).expanduser().resolve()
    roots: list[Path] = []
    env_home = str(src.get("HERMES_HOME") or "").strip()
    if env_home and not is_ephemeral_worker_home(env_home):
        roots.append(Path(env_home).expanduser().resolve())
    base_default = (default_home if default_home is not None else (Path.home() / ".hermes")).expanduser().resolve()
    if base_default not in roots:
        roots.append(base_default)
    for root in roots:
        if resolved == root / "cache" / "throughput" / "series.sqlite":
            return True, "default"
        try:
            rel = resolved.relative_to(root / "profiles")
        except ValueError:
            continue
        if len(rel.parts) == 4 and rel.parts[1:] == ("cache", "throughput", "series.sqlite"):
            return True, f"profile:{rel.parts[0]}"
    return False, "default"


def throughput_store_config(
    path: Path | str,
    *,
    env: Optional[Mapping[str, str]] = None,
    default_home: Optional[Path] = None,
) -> Optional[tuple[str, str, str]]:
    """Return ``(cp_url, token, namespace)`` when throughput ``Store(path)`` should use Aurora CP."""
    src = os.environ if env is None else env
    explicit = str(src.get("HERMES_AURORA_THROUGHPUT") or "").strip().lower()
    if explicit in FALSY:
        return None
    force = (
        explicit in TRUTHY
        or str(src.get("HERMES_AURORA_STORES_FORCE") or "").strip().lower() in TRUTHY
    )
    is_live, namespace = is_live_throughput_path(path, env=src, default_home=default_home)
    if not force and not is_live:
        return None
    custom_ns = str(src.get("HERMES_AURORA_STORE_NAMESPACE") or "").strip()
    if custom_ns:
        namespace = custom_ns

    raw_home = str(src.get("HERMES_HOME") or "").strip()
    base_default = (default_home if default_home is not None else (Path.home() / ".hermes")).expanduser()
    resolved = Path(path).expanduser().resolve()
    base_resolved = base_default.resolve()
    hermes_root: Optional[Path]
    if is_live and (
        resolved == base_resolved / "cache" / "throughput" / "series.sqlite"
        or (base_resolved / "profiles") in resolved.parents
    ):
        hermes_root = base_default
    elif raw_home:
        hermes_root = Path(raw_home).expanduser()
    elif is_live:
        hermes_root = base_default
    else:
        hermes_root = None

    allow_env_files: Optional[bool] = None
    if hermes_root is not None and pytest_live_aurora_blocked(src):
        allow_env_files = env_files_allowed_under_pytest(hermes_root, default_home=default_home)

    enable_keys = (*THROUGHPUT_ENABLE_KEYS, "HERMES_AURORA_STORES_FORCE") if force else THROUGHPUT_ENABLE_KEYS
    cfg = config(
        hermes_root,
        enable_keys=enable_keys,
        opt_out_env="HERMES_AURORA_THROUGHPUT",
        require_token=False,
        env=src,
        allow_env_files=allow_env_files,
    )
    if cfg is None:
        return None
    return cfg[0], cfg[1], namespace


def request_json(
    base_url: str,
    token: str,
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    body: Any = None,
    timeout: float = 5.0,
    allow_list: bool = False,
    urlopen_fn: Any = None,
) -> Any:
    """Perform an authenticated JSON HTTP request against the Aurora Control Plane."""
    opener = urlopen_fn if urlopen_fn is not None else (urlopen if not is_real_urlopen(urlopen) else urllib.request.urlopen)
    if is_real_urlopen(opener):
        refusal = live_cp_refusal_message(base_url)
        if refusal:
            raise RuntimeError(refusal)
    url = base_url.rstrip("/") + path
    if params:
        qs = urlencode({k: v for k, v in params.items() if v is not None})
        if qs:
            url = f"{url}?{qs}"
    method_up = method.upper()
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    use_etag = method_up == "GET" and path in _ETAG_PATHS
    etag_key: Optional[tuple[str, str]] = None
    cached_data: Optional[str] = None
    if use_etag:
        tok_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        etag_key = (url, tok_hash)
        with _ETAG_LOCK:
            entry = _ETAG_CACHE.get(etag_key)
            if entry is not None:
                _ETAG_CACHE.move_to_end(etag_key)
                headers["If-None-Match"] = entry[0]
                cached_data = entry[1]
    payload_bytes = None
    if body is not None:
        payload_bytes = json.dumps(dict(body) if isinstance(body, Mapping) else body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=payload_bytes, headers=headers, method=method_up)
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            if not raw.strip():
                return {}
            data = json.loads(raw)
            if use_etag and etag_key is not None and isinstance(data, dict):
                resp_headers = getattr(resp, "headers", None)
                etag = resp_headers.get("ETag") if resp_headers is not None and hasattr(resp_headers, "get") else None
                if etag:
                    with _ETAG_LOCK:
                        # Retain immutable wire JSON: no Python recursive copy while
                        # holding the shared cache lock; 304 callers decode privately.
                        _ETAG_CACHE[etag_key] = (str(etag), raw)
                        _ETAG_CACHE.move_to_end(etag_key)
                        while len(_ETAG_CACHE) > _ETAG_CACHE_MAX:
                            _ETAG_CACHE.popitem(last=False)
            if allow_list and isinstance(data, list):
                return data
            return data if isinstance(data, dict) else {}
    except HTTPError as exc:
        if exc.code == 304 and cached_data is not None:
            return json.loads(cached_data)
        raise


def get(
    base_url: str,
    token: str,
    path: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform an authenticated JSON ``GET`` against the Aurora Control Plane."""
    return request_json(base_url, token, "GET", path, params=params, timeout=timeout)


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


def list_cards(
    base_url: str,
    token: str,
    *,
    status: Optional[str] = None,
    include_terminal: Optional[bool] = None,
    owning_session_id: Optional[str] = None,
    order: Optional[str] = None,
    view: Optional[str] = None,
    limit: int = 500,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    """Fetch a page of cards from ``GET /v1/cards``.

    Defaults ``order='updated_desc'`` when scanning terminal states (``done``, ``archived``,
    ``cancelled``, or ``include_terminal=True``) so historical high-priority cards cannot
    starve recent lower-priority completions behind Aurora CP's queue-order default.
    """
    params: dict[str, Any] = {"limit": int(limit)}
    if status is not None:
        params["status"] = status
    if include_terminal is not None:
        params["include_terminal"] = "true" if include_terminal else "false"
    if owning_session_id is not None:
        params["owning_session_id"] = owning_session_id
    eff_order = order
    if eff_order is None and (include_terminal or status in {"done", "archived", "cancelled"}):
        eff_order = "updated_desc"
    if eff_order is not None:
        params["order"] = eff_order
    if view is not None:
        params["view"] = view
    resp = get(base_url, token, "/v1/cards", params=params, timeout=timeout)
    return [c for c in (resp.get("cards") or []) if isinstance(c, dict)]


def get_card(
    base_url: str,
    token: str,
    card_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Fetch a single card detail payload (including ``runs`` and ``comments``) from ``GET /v1/cards/<id>``."""
    return get(base_url, token, f"/v1/cards/{card_id}", timeout=timeout)


def get_session(
    base_url: str,
    token: str,
    session_id: str,
    *,
    timeout: float = 5.0,
) -> Optional[dict[str, Any]]:
    """Fetch one session dict from ``GET /v1/sessions/<id>``, or ``None``."""
    resp = get(base_url, token, f"/v1/sessions/{session_id}", timeout=timeout)
    sess = resp.get("session")
    return sess if isinstance(sess, dict) else None


def session_messages(
    base_url: str,
    token: str,
    session_id: str,
    *,
    limit: int = 40,
    order: str = "latest",
    visible_only: bool = False,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    """Fetch session messages from ``GET /v1/sessions/<id>/messages``."""
    params: dict[str, Any] = {"limit": int(limit), "order": order}
    if visible_only:
        params["visible_only"] = "true"
    resp = get(
        base_url,
        token,
        f"/v1/sessions/{session_id}/messages",
        params=params,
        timeout=timeout,
    )
    return [m for m in (resp.get("messages") or []) if isinstance(m, dict)]


def create_card(
    base_url: str,
    token: str,
    payload: Mapping[str, Any],
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Create (or return idempotent existing) card via ``POST /v1/cards``."""
    return request_json(base_url, token, "POST", "/v1/cards", body=dict(payload), timeout=timeout)


def add_card_comment(
    base_url: str,
    token: str,
    card_id: str,
    body: str,
    *,
    author: str = "inbox",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Append a comment to a card via ``POST /v1/cards/<id>/comments``."""
    return request_json(
        base_url,
        token,
        "POST",
        f"/v1/cards/{card_id}/comments",
        body={"body": body, "author": author},
        timeout=timeout,
    )
