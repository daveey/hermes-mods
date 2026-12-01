"""Stdlib-only Aurora Control Plane HTTP client for the runners store family.

Used by store.py, collector.py, service.py, repairs.py, jobs.py, and scripts/reconcile_scopes.py
so every runner process (including `-I` isolated Python 3.14 systemd units) talks to Postgres via
`hermes-control-plane` without opening or creating `runners/state.sqlite`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})
_DEFAULT_CP_URL = "http://127.0.0.1:8780"
_ENV_FILE_CACHE: dict[str, tuple[int, dict[str, str]]] = {}


class CPHTTPError(RuntimeError):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(detail or f"HTTP {status}")


def _read_env_file(path: Path) -> dict[str, str]:
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        return {}
    cached = _ENV_FILE_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns:
        return cached[1]
    parsed: dict[str, str] = {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    parsed[k] = v
    except OSError:
        return {}
    _ENV_FILE_CACHE[key] = (st.st_mtime_ns, parsed)
    return parsed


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
    """Return (base_url, token, namespace) when runners should use Postgres via control plane."""
    explicit = os.environ.get("HERMES_AURORA_RUNNERS", "").strip().lower()
    if explicit in _FALSY:
        return None
    force = (
        explicit in _TRUTHY
        or os.environ.get("HERMES_AURORA_STORES_FORCE", "").strip().lower() in _TRUTHY
    )
    is_live, namespace = is_live_runners_path(Path(path))
    if not force and not is_live:
        return None
    custom_ns = os.environ.get("HERMES_AURORA_STORE_NAMESPACE", "").strip()
    if custom_ns:
        namespace = custom_ns

    hermes_root = Path(os.environ.get("HERMES_HOME", "").strip() or (Path.home() / ".hermes")).expanduser()
    dot_env = _read_env_file(hermes_root / ".env") if is_live else {}
    primary_raw = (
        os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or os.environ.get("HERMES_AURORA_STORES", "").strip().lower()
        or dot_env.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or dot_env.get("HERMES_AURORA_STORES", "").strip().lower()
    )
    if not force and primary_raw not in _TRUTHY:
        return None

    cp_url = (
        os.environ.get("HERMES_AURORA_CP_URL", "").strip()
        or dot_env.get("HERMES_AURORA_CP_URL", "").strip()
        or _DEFAULT_CP_URL
    ).rstrip("/")
    token = (
        os.environ.get("HERMES_AURORA_CP_TOKEN", "").strip()
        or os.environ.get("HERMES_CP_API_TOKEN", "").strip()
        or os.environ.get("HERMES_CONTROL_PLANE_TOKEN", "").strip()
    )
    if not token:
        cp_env = _read_env_file(hermes_root / "aurora-cp.env")
        token = (
            cp_env.get("HERMES_AURORA_CP_TOKEN", "")
            or cp_env.get("HERMES_CP_API_TOKEN", "")
            or cp_env.get("HERMES_CONTROL_PLANE_TOKEN", "")
            or dot_env.get("HERMES_AURORA_CP_TOKEN", "")
            or dot_env.get("HERMES_CP_API_TOKEN", "")
        )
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
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("detail", "")
            except Exception:
                detail = str(exc)
            raise CPHTTPError(exc.code, detail) from exc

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
