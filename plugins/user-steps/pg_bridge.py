"""Stdlib-only DB-API 2.0 Postgres Control-Plane bridge for `user-steps` (`actions.sqlite3`).

Maps `sqlite3.Connection` / `sqlite3.Cursor` / `sqlite3.Row` semantics onto
`hermes-control-plane`'s `/v1/stores/pg-schema/user_steps/*` endpoints so
`ActionStore`, `kanban_mirror`, `stale_watch`, `session-panel`, `session-outcome`,
`session-repair`, and `runners/receipts` work 100% on Postgres without creating or
opening `user-steps/actions.sqlite3`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})
_DEFAULT_CP_URL = "http://127.0.0.1:8780"
_ENV_FILE_CACHE: dict[str, tuple[int, dict[str, str]]] = {}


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


def is_live_user_steps_path(path: Path) -> bool:
    resolved = path.expanduser().resolve()
    roots: list[Path] = []
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        roots.append(Path(env_home).expanduser().resolve())
    default_home = (Path.home() / ".hermes").resolve()
    if default_home not in roots:
        roots.append(default_home)
    for root in roots:
        if resolved == root / "user-steps" / "actions.sqlite3":
            return True
    return False


def aurora_user_steps_config(path: Path | str) -> Optional[tuple[str, str]]:
    """Return (base_url, token) when user-steps should run on Postgres CP."""
    explicit = os.environ.get("HERMES_AURORA_USER_STEPS", "").strip().lower()
    if explicit in _FALSY:
        return None
    force = (
        explicit in _TRUTHY
        or os.environ.get("HERMES_AURORA_STORES_FORCE", "").strip().lower() in _TRUTHY
    )
    is_live = is_live_user_steps_path(Path(path))
    if not force and not is_live:
        return None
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
    return cp_url, token


class PGRow:
    """sqlite3.Row-compatible sequence/mapping row."""

    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, columns: list[str], values: list[Any]):
        self._cols = tuple(columns)
        self._vals = tuple(values)
        self._map = {c: i for i, c in enumerate(columns)}

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            idx = self._map.get(key)
            if idx is None:
                raise IndexError(f"No item with that key: {key}")
            return self._vals[idx]
        return self._vals[key]

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def keys(self) -> list[str]:
        return list(self._cols)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, PGRow):
            return self._vals == other._vals
        if isinstance(other, tuple):
            return self._vals == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"PGRow({dict(zip(self._cols, self._vals))!r})"


class PGCursor:
    def __init__(self, columns: list[str], rows: list[list[Any]], rowcount: int, use_row_factory: bool):
        self._columns = columns
        self._rows = [PGRow(columns, r) if use_row_factory else tuple(r) for r in rows]
        self._pos = 0
        self.rowcount = rowcount
        self.description = [(c, None, None, None, None, None, None) for c in columns] if columns else None

    def fetchone(self) -> Any:
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list[Any]:
        rem = self._rows[self._pos :]
        self._pos = len(self._rows)
        return rem

    def __iter__(self):
        return iter(self.fetchall())


_BEGIN_RE = re.compile(r"^\s*BEGIN(?:\s+(?:DEFERRED|IMMEDIATE|EXCLUSIVE))?\s*;?\s*$", re.I)
_COMMIT_RE = re.compile(r"^\s*COMMIT\s*;?\s*$", re.I)
_ROLLBACK_RE = re.compile(r"^\s*ROLLBACK\s*;?\s*$", re.I)
_PRAGMA_NOOP_RE = re.compile(
    r"^\s*PRAGMA\s+(?:synchronous|query_only|busy_timeout|foreign_keys|temp_store|cache_size|wal_checkpoint|user_version)\b",
    re.I,
)
_PRAGMA_JOURNAL_RE = re.compile(r"^\s*PRAGMA\s+journal_mode\b", re.I)
_PRAGMA_ENCODING_RE = re.compile(r"^\s*PRAGMA\s+encoding\b", re.I)
_PRAGMA_DATA_VERSION_RE = re.compile(r"^\s*PRAGMA\s+data_version\b", re.I)
_DDL_NOOP_RE = re.compile(
    r"^\s*(?:CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)\s+IF\s+NOT\s+EXISTS\b|ALTER\s+TABLE\s+[a-zA-Z_][a-zA-Z0-9_]*\s+ADD\s+COLUMN\b)",
    re.I,
)
_STATIC_READ_RE = re.compile(
    r"^\s*(?:PRAGMA\s+table_info\s*\(|SELECT\s+(?:name|1)\s+FROM\s+sqlite_master\b)",
    re.I,
)
_SELECT_HEAD_RE = re.compile(r"^\s*(?:SELECT|WITH)\b", re.I)
_WRITE_VERB_RE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|VACUUM)\b", re.I)

_SHARED_READ_STATE = sys.__dict__.setdefault("_hermes_pg_bridge_read_cache", (threading.Lock(), {}))
_READ_CACHE_LOCK: threading.Lock = _SHARED_READ_STATE[0]
_READ_CACHE: dict[tuple, tuple[float, tuple[list[str], list[list[Any]], int]]] = _SHARED_READ_STATE[1]
_READ_CACHE_MAX = 1024
_READ_TTL_S = float(os.environ.get("HERMES_USER_STEPS_PG_READ_TTL_S", "12.0"))
_STATIC_READ_TTL_S = 300.0


def _read_cache_ttl(sql: str) -> float:
    if _STATIC_READ_RE.match(sql):
        return _STATIC_READ_TTL_S
    if _READ_TTL_S > 0 and (_PRAGMA_DATA_VERSION_RE.match(sql) or (_SELECT_HEAD_RE.match(sql) and not _WRITE_VERB_RE.search(sql))):
        return _READ_TTL_S
    return 0.0


def _freeze_params(params: list[Any]) -> tuple:
    out = []
    for p in params:
        if isinstance(p, (str, int, float, bool, type(None), bytes)):
            out.append(p)
        else:
            out.append(("__json__", json.dumps(p, sort_keys=True, default=str)))
    return tuple(out)


def invalidate_pg_read_cache(base_url: Optional[str] = None, schema: Optional[str] = None) -> None:
    with _READ_CACHE_LOCK:
        if base_url is None and schema is None:
            _READ_CACHE.clear()
            return
        to_del = [
            k for k in _READ_CACHE
            if (base_url is None or k[0] == base_url) and (schema is None or k[1] == schema)
        ]
        for k in to_del:
            _READ_CACHE.pop(k, None)


class CPPostgresConnection:
    """sqlite3.Connection drop-in backed by `hermes-control-plane` `/v1/stores/pg-schema/<schema>/*`."""

    def __init__(
        self,
        base_url: str,
        token: str,
        schema: str = "user_steps",
        *,
        read_only: bool = False,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.schema = schema
        self.read_only = read_only
        self.timeout = timeout
        self.row_factory: Any = sqlite3.Row
        self.isolation_level: Any = None
        self._tx_id: Optional[str] = None
        self._tx_read_only: bool = read_only
        self._closed = False
        self.touched_sessions: set[str] = set()

    @property
    def in_transaction(self) -> bool:
        return self._tx_id is not None

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            try:
                err = json.loads(body_text)
            except Exception:
                err = {"detail": body_text}
            ecls = err.get("error_class")
            detail = err.get("detail") or body_text
            if ecls == "IntegrityError" or exc.code == 409:
                raise sqlite3.IntegrityError(detail) from None
            raise sqlite3.OperationalError(detail) from None
        except urllib.error.URLError as exc:
            raise sqlite3.OperationalError(str(exc)) from None

    def _use_row_factory(self) -> bool:
        return self.row_factory is sqlite3.Row

    def begin(self, *, read_only: Optional[bool] = None) -> None:
        if self._tx_id is not None:
            return
        ro = self.read_only if read_only is None else read_only
        if not ro:
            invalidate_pg_read_cache(self.base_url, self.schema)
        res = self._post(f"/v1/stores/pg-schema/{self.schema}/tx/begin", {"read_only": ro})
        self._tx_id = res["tx_id"]
        self._tx_read_only = ro

    def _track_touched(self, sql: str, params: list[Any]) -> None:
        if self.read_only or self.schema != "user_steps":
            return
        low = sql.lstrip().lower()
        if not low.startswith(("insert", "update", "delete")):
            return
        # Track sessions touched on requests/operations writes for controls refresh
        if "into requests" in low and len(params) >= 3 and isinstance(params[2], str):
            self.touched_sessions.add(params[2])
        elif "into operations" in low and len(params) >= 3 and isinstance(params[2], str):
            self.touched_sessions.add(params[2])

    def execute(self, sql: str, parameters: Iterable[Any] = ()) -> PGCursor:
        if _BEGIN_RE.match(sql):
            if not self.read_only:
                self.begin(read_only=False)
            return PGCursor([], [], 0, self._use_row_factory())
        if _COMMIT_RE.match(sql):
            self.commit()
            return PGCursor([], [], 0, self._use_row_factory())
        if _ROLLBACK_RE.match(sql):
            self.rollback()
            return PGCursor([], [], 0, self._use_row_factory())
        if _PRAGMA_NOOP_RE.match(sql) or _DDL_NOOP_RE.match(sql):
            return PGCursor([], [], 0, self._use_row_factory())
        if _PRAGMA_JOURNAL_RE.match(sql):
            return PGCursor(["journal_mode"], [["wal"]], 1, self._use_row_factory())
        if _PRAGMA_ENCODING_RE.match(sql):
            return PGCursor(["encoding"], [["UTF-8"]], 1, self._use_row_factory())

        params = list(parameters) if parameters is not None else []
        self._track_touched(sql, params)
        if self._tx_id is not None:
            if not self._tx_read_only:
                invalidate_pg_read_cache(self.base_url, self.schema)
            res = self._post(
                f"/v1/stores/pg-schema/{self.schema}/tx/{self._tx_id}/exec",
                {"sql": sql, "params": params},
            )
            return PGCursor(res.get("columns", []), res.get("rows", []), res.get("rowcount", -1), self._use_row_factory())

        # Single-shot fast path (no lingering server tx!) with short-TTL read cache
        ttl = _read_cache_ttl(sql)
        ckey = None
        if ttl > 0:
            ckey = (self.base_url, self.schema, sql, _freeze_params(params))
            now = time.monotonic()
            with _READ_CACHE_LOCK:
                hit = _READ_CACHE.get(ckey)
                if hit is not None and hit[0] > now:
                    cols, rows, rc = hit[1]
                    return PGCursor(cols, rows, rc, self._use_row_factory())
        else:
            invalidate_pg_read_cache(self.base_url, self.schema)

        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": self.read_only, "statements": [{"sql": sql, "params": params}]},
        )
        first = (res.get("results") or [{}])[0]
        cols = first.get("columns", [])
        rows = first.get("rows", [])
        rc = first.get("rowcount", -1)
        if ckey is not None:
            exp = time.monotonic() + ttl
            with _READ_CACHE_LOCK:
                if ckey not in _READ_CACHE and len(_READ_CACHE) >= _READ_CACHE_MAX:
                    oldest = min(_READ_CACHE, key=lambda k: _READ_CACHE[k][0])
                    _READ_CACHE.pop(oldest, None)
                _READ_CACHE[ckey] = (exp, (cols, rows, rc))
        else:
            invalidate_pg_read_cache(self.base_url, self.schema)
        return PGCursor(cols, rows, rc, self._use_row_factory())

    def executemany(self, sql: str, seq_of_parameters: Iterable[Iterable[Any]]) -> PGCursor:
        plist = [list(p) for p in seq_of_parameters]
        if not plist:
            return PGCursor([], [], 0, self._use_row_factory())
        invalidate_pg_read_cache(self.base_url, self.schema)
        if self._tx_id is not None:
            res = self._post(
                f"/v1/stores/pg-schema/{self.schema}/tx/{self._tx_id}/exec",
                {"sql": sql, "params_list": plist},
            )
            return PGCursor([], [], res.get("rowcount", len(plist)), self._use_row_factory())
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": self.read_only, "statements": [{"sql": sql, "params_list": plist}]},
        )
        first = (res.get("results") or [{}])[0]
        return PGCursor([], [], first.get("rowcount", len(plist)), self._use_row_factory())

    def executescript(self, script: str) -> PGCursor:
        # Used for DDL setup or SQLite temp-trigger scripts; tables live in Postgres migration 007.
        return PGCursor([], [], 0, self._use_row_factory())

    def commit(self) -> None:
        if self._tx_id is not None:
            tx_id = self._tx_id
            was_ro = self._tx_read_only
            self._tx_id = None
            self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{tx_id}/commit", {})
            if not was_ro:
                invalidate_pg_read_cache(self.base_url, self.schema)

    def rollback(self) -> None:
        if self._tx_id is not None:
            tx_id = self._tx_id
            self._tx_id = None
            try:
                self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{tx_id}/rollback", {})
            except Exception:
                pass

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.rollback()

    def __enter__(self) -> "CPPostgresConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


def open_user_steps_pg(path: Path | str, *, read_only: bool = False, timeout: float = 30.0) -> Optional[CPPostgresConnection]:
    cfg = aurora_user_steps_config(path)
    if cfg is None:
        return None
    return CPPostgresConnection(cfg[0], cfg[1], schema="user_steps", read_only=read_only, timeout=timeout)
