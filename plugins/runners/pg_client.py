"""Stdlib-only Aurora Control Plane HTTP client for the runners store family.

Used by store.py, collector.py, service.py, repairs.py, jobs.py, and scripts/reconcile_scopes.py
so every runner process (including `-I` isolated Python 3.14 systemd units) talks to Postgres via
`hermes-control-plane` without opening or creating `runners/state.sqlite`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request


_TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504})
_RETRY_DELAYS = (0.5, 1.5, 3.0)


class CPHTTPError(RuntimeError):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(detail or f"HTTP {status}")


_SHARED: Optional[dict[str, Any]] = None


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _shared() -> dict[str, Any]:
    """Load the sibling ``plugins/aurora_cp.py`` helper (env-file parsing, token keys, flags).

    Same importlib-based loading the other Aurora consumers use, so no ``sys.path`` change and it
    works in ``-I`` isolated interpreters. Not duplicated here: one definition of what counts
    as a truthy flag, which token variables exist and how ``aurora-cp.env`` is parsed.
    """
    global _SHARED
    if _SHARED is None:
        _SHARED = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _SHARED


def is_live_runners_path(path: Path) -> tuple[bool, str]:
    """Return (is_live_home_path, namespace) for a runners state.sqlite path."""
    resolved = path.expanduser().resolve()
    roots: list[Path] = []
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        roots.append(Path(env_home).expanduser().resolve())
    default_home = (Path.home() / ".hermes").resolve()
    if default_home not in roots:
        roots.append(default_home)
    for root in roots:
        if resolved == root / "runners" / "state.sqlite":
            return True, "default"
        try:
            rel = resolved.relative_to(root / "profiles")
        except ValueError:
            continue
        if len(rel.parts) == 3 and rel.parts[1:] == ("runners", "state.sqlite"):
            return True, f"profile:{rel.parts[0]}"
    return False, "default"


def aurora_runners_config(path: Path | str) -> Optional[tuple[str, str, str]]:
    """Return (base_url, token, namespace) when runners should use Postgres via control plane.

    Like ``aurora_cp.config`` this is enabled only with a bearer token: without one it
    returns ``None`` (runners keep their local store) instead of building a client whose
    every request would be refused by the control plane.
    """
    shared = _shared()
    truthy, falsy = shared["TRUTHY"], shared["FALSY"]
    read_env_file = shared["read_env_file"]
    explicit = os.environ.get("HERMES_AURORA_RUNNERS", "").strip().lower()
    if explicit in falsy:
        return None
    force = (
        explicit in truthy
        or os.environ.get("HERMES_AURORA_STORES_FORCE", "").strip().lower() in truthy
    )
    is_live, namespace = is_live_runners_path(Path(path))
    if not force and not is_live:
        return None
    custom_ns = os.environ.get("HERMES_AURORA_STORE_NAMESPACE", "").strip()
    if custom_ns:
        namespace = custom_ns

    raw_home = os.environ.get("HERMES_HOME", "").strip()
    hermes_root = Path(raw_home or (Path.home() / ".hermes")).expanduser()
    allow_env_files = True
    if shared["pytest_live_aurora_blocked"]():
        allow_env_files = shared["env_files_allowed_under_pytest"](raw_home)
    dot_env = read_env_file(hermes_root / ".env") if (is_live and allow_env_files) else {}
    primary_raw = (
        os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or os.environ.get("HERMES_AURORA_STORES", "").strip().lower()
        or dot_env.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or dot_env.get("HERMES_AURORA_STORES", "").strip().lower()
    )
    if not force and primary_raw not in truthy:
        return None

    cp_env = read_env_file(hermes_root / "aurora-cp.env") if allow_env_files else {}

    def _first(source: Any, keys: tuple[str, ...]) -> str:
        return next((v for v in ((source.get(k) or "").strip() for k in keys) if v), "")

    token_keys = tuple(shared["TOKEN_KEYS"])
    token = _first(os.environ, token_keys) or _first(cp_env, token_keys) or _first(dot_env, token_keys)
    if not token:
        return None
    cp_url = (
        os.environ.get("HERMES_AURORA_CP_URL", "").strip()
        or dot_env.get("HERMES_AURORA_CP_URL", "").strip()
        or cp_env.get("HERMES_AURORA_CP_URL", "").strip()
        or shared["DEFAULT_CP_URL"]
    ).rstrip("/")
    return cp_url, token, namespace


class RunnersCPClient:
    """Thin stdlib HTTP wrapper for `/v1/stores/runners/*` endpoints."""

    def __init__(self, base_url: str, token: str, namespace: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.namespace = namespace
        self.timeout = timeout

    def request(
        self,
        method: str,
        endpoint: str,
        *,
        payload: Any = None,
        params: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        shared = _shared()
        if shared["is_real_urlopen"](urllib.request.urlopen):
            refusal = shared["live_cp_refusal_message"](self.base_url)
            if refusal:
                raise CPHTTPError(0, refusal)
        url = f"{self.base_url}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = None
        if payload is not None:
            data = json.dumps(payload, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        for attempt in range(len(_RETRY_DELAYS) + 1):
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in _TRANSIENT_HTTP_STATUSES and attempt < len(_RETRY_DELAYS):
                    time.sleep(_RETRY_DELAYS[attempt])
                    continue
                detail = ""
                try:
                    body = json.loads(exc.read().decode("utf-8"))
                    detail = body.get("detail", "")
                except Exception:
                    detail = str(exc)
                raise CPHTTPError(exc.code, detail) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt < len(_RETRY_DELAYS):
                    time.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise

    # --- cache & refresh ---
    def get_cache(
        self,
        key: str,
        *,
        if_none_match: Optional[str] = None,
        include_maintenance: bool = False,
    ) -> dict[str, Any]:
        return self.request(
            "GET",
            f"/v1/stores/runners/cache/{urllib.parse.quote(key, safe='')}",
            params={
                "namespace": self.namespace,
                "if_none_match": if_none_match,
                "include_maintenance": "true" if include_maintenance else None,
            },
        )

    def put_cache(self, key: str, payload: str) -> str:
        res = self.request(
            "PUT",
            f"/v1/stores/runners/cache/{urllib.parse.quote(key, safe='')}",
            payload={"namespace": self.namespace, "payload": payload},
        )
        return res.get("etag", "")

    def refresh_request(self, idempotency_key: str, targets: str, collection_id: str, now: float) -> dict[str, Any]:
        return self.request(
            "POST",
            "/v1/stores/runners/refresh/request",
            payload={
                "namespace": self.namespace,
                "idempotency_key": idempotency_key,
                "targets": targets,
                "collection_id": collection_id,
                "now": float(now),
            },
        )

    def refresh_claim(self) -> list[dict[str, Any]]:
        res = self.request(
            "POST",
            "/v1/stores/runners/refresh/claim",
            payload={"namespace": self.namespace},
        )
        return res.get("claimed", [])

    def refresh_finish(
        self,
        results: dict[str, str],
        snapshot_payload: Optional[str],
        now: float,
    ) -> None:
        self.request(
            "POST",
            "/v1/stores/runners/refresh/finish",
            payload={
                "namespace": self.namespace,
                "results": results,
                "snapshot_payload": snapshot_payload,
                "now": float(now),
            },
        )
