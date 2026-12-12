"""Stdlib DB-API CP bridge for B5 stores, retained from the retired user-steps adapter.

Routing and live-Aurora test isolation are enforced by sqlite_cp.py.
"""
from __future__ import annotations
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional

class OperationalError(RuntimeError):
    """Aurora transport or storage refusal."""


class IntegrityError(OperationalError):
    """Aurora constraint violation."""


_TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504})
_TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (0.2, 0.5, 1.0)
_TRANSIENT_TRANSPORT_TYPES = (
    http.client.RemoteDisconnected,
    ConnectionResetError,
    BrokenPipeError,
    TimeoutError,
)


def _is_transient_transport_error(exc: BaseException) -> bool:
    if isinstance(exc, _TRANSIENT_TRANSPORT_TYPES):
        return True
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, _TRANSIENT_TRANSPORT_TYPES)
    return False

class PGRow:
    """PGRow-compatible sequence/mapping row."""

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


class _DeferredCursor:
    """Result of a buffered write: observing it (rowcount, rows) sends the pending batch."""

    def __init__(self, conn: Any):
        self._conn = conn
        self._real: Optional[PGCursor] = None

    def _fill(self, item: dict[str, Any], use_row_factory: bool) -> None:
        self._real = PGCursor(item.get("columns", []), item.get("rows", []), item.get("rowcount", -1), use_row_factory)
        self._conn = None

    def _resolve(self) -> PGCursor:
        if self._real is None and self._conn is not None:
            self._conn._flush()
        if self._real is None:
            raise OperationalError("statement was discarded before it was sent")
        return self._real

    @property
    def rowcount(self) -> int:
        return self._resolve().rowcount

    @property
    def description(self) -> Any:
        return self._resolve().description

    def fetchone(self) -> Any:
        return self._resolve().fetchone()

    def fetchall(self) -> list[Any]:
        return self._resolve().fetchall()

    def __iter__(self):
        return iter(self._resolve().fetchall())


_BEGIN_RE = re.compile(r"^\s*BEGIN(?:\s+(?:DEFERRED|IMMEDIATE|EXCLUSIVE))?\s*;?\s*$", re.I)
_COMMIT_RE = re.compile(r"^\s*COMMIT\s*;?\s*$", re.I)
_ROLLBACK_RE = re.compile(r"^\s*ROLLBACK\s*;?\s*$", re.I)
_PRAGMA_NOOP_RE = re.compile(
    r"^\s*PRAGMA\s+(?:"
    r"(?:synchronous|query_only|busy_timeout|foreign_keys|temp_store|cache_size)\s*=\s*[^;]+"
    r"|wal_checkpoint\s*\([^;)]*\)"
    r")\s*;?\s*$",
    re.I,
)
_PRAGMA_JOURNAL_RE = re.compile(
    r"""^\s*PRAGMA\s+journal_mode(?:\s*=\s*['"]?wal['"]?)?\s*;?\s*$""",
    re.I,
)
_PRAGMA_ENCODING_RE = re.compile(r"^\s*PRAGMA\s+encoding\s*;?\s*$", re.I)
_DDL_NOOP_RE = re.compile(
    r"^\s*CREATE\s+(?:"
    r"TABLE\s+IF\s+NOT\s+EXISTS\s+[A-Za-z_][A-Za-z0-9_]*\s*\([^;]+\)"
    r"|(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+[A-Za-z_][A-Za-z0-9_]*\s+ON\s+[A-Za-z_][A-Za-z0-9_]*\s*\([^;]+\)"
    r")\s*;?\s*$",
    re.I | re.S,
)
_CTAS_RE = re.compile(r"\bAS\s+(?:SELECT|WITH)\b", re.I)


class CPPostgresConnection:
    """DB-API connection drop-in backed by `hermes-control-plane` `/v1/stores/pg-schema/<schema>/*`."""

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
        self.row_factory: Any = PGRow
        self.isolation_level: Any = None
        self._pending: Optional[list[dict[str, Any]]] = None
        self._slots: list[_DeferredCursor] = []
        self._closed = False
        self.touched_sessions: set[str] = set()

    @property
    def in_transaction(self) -> bool:
        return self._pending is not None

    def _post(self, path: str, payload: dict[str, Any], *, retry_transient: bool = False) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        delays = _TRANSIENT_RETRY_DELAYS if retry_transient else ()
        attempt = 0
        while True:
            req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in _TRANSIENT_HTTP_STATUSES and attempt < len(delays):
                    time.sleep(delays[attempt])
                    attempt += 1
                    continue
                body_text = exc.read().decode("utf-8", errors="replace")
                try:
                    err = json.loads(body_text)
                except Exception:
                    err = {"detail": body_text}
                ecls = err.get("error_class")
                detail = err.get("detail") or body_text
                if ecls == "IntegrityError" or exc.code == 409:
                    raise IntegrityError(detail) from None
                raise OperationalError(detail) from None
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                if _is_transient_transport_error(exc) and attempt < len(delays):
                    time.sleep(delays[attempt])
                    attempt += 1
                    continue
                raise OperationalError(str(exc)) from None

    def _use_row_factory(self) -> bool:
        return self.row_factory is PGRow

    def begin(self, *, read_only: Optional[bool] = None) -> None:
        """Buffer writes until commit(); the CP keeps no transaction between requests."""
        ro = self.read_only if read_only is None else read_only
        if self._pending is None and not ro:
            self._pending = []

    def _flush(self) -> None:
        """Send all buffered writes as ONE atomic CP /exec batch."""
        pending, slots = self._pending, self._slots
        if not pending:
            return
        self._pending, self._slots = [], []
        res = self._post(f"/v1/stores/pg-schema/{self.schema}/exec", {"read_only": False, "statements": pending})
        for slot, item in zip(slots, res.get("results") or []):
            slot._fill(item, self._use_row_factory())

    def _buffer(self, statement: dict[str, Any]) -> Any:
        slot = _DeferredCursor(self)
        self._pending.append(statement)
        self._slots.append(slot)
        return slot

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

    def execute(self, sql: str, parameters: Iterable[Any] = (), *, idempotent: bool = False) -> PGCursor:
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
        if _PRAGMA_NOOP_RE.match(sql) or (_DDL_NOOP_RE.match(sql) and not _CTAS_RE.search(sql)):
            return PGCursor([], [], 0, self._use_row_factory())
        if _PRAGMA_JOURNAL_RE.match(sql):
            return PGCursor(["journal_mode"], [["wal"]], 1, self._use_row_factory())
        if _PRAGMA_ENCODING_RE.match(sql):
            return PGCursor(["encoding"], [["UTF-8"]], 1, self._use_row_factory())

        params = list(parameters) if parameters is not None else []
        self._track_touched(sql, params)
        if self._pending is not None:
            first_word = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
            if first_word not in ("SELECT", "WITH", "PRAGMA"):
                return self._buffer({"sql": sql, "params": params})
            if self._pending:
                # A read after buffered writes goes out in the same atomic batch.
                slot = self._buffer({"sql": sql, "params": params})
                self._flush()
                return slot._resolve()
        # Single-shot request (the CP keeps no transaction)
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": self.read_only, "statements": [{"sql": sql, "params": params}]},
            retry_transient=self.read_only or idempotent,
        )
        first = (res.get("results") or [{}])[0]
        return PGCursor(first.get("columns", []), first.get("rows", []), first.get("rowcount", -1), self._use_row_factory())

    def executemany(self, sql: str, seq_of_parameters: Iterable[Iterable[Any]]) -> PGCursor:
        plist = [list(p) for p in seq_of_parameters]
        if not plist:
            return PGCursor([], [], 0, self._use_row_factory())
        if self._pending is not None:
            return self._buffer({"sql": sql, "params_list": plist})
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
        try:
            self._flush()
        finally:
            self._pending, self._slots = None, []

    def rollback(self) -> None:
        for slot in self._slots:
            slot._conn = None
        self._pending, self._slots = None, []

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


# ── Live-path Aurora CP store admission & transaction lock helpers ─────────────

from functools import lru_cache  # noqa: E402
import importlib.util  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402


@lru_cache(maxsize=None)
def _load_aurora_guard():
    path = Path(__file__).resolve().parents[1] / "aurora_cp.py"
    spec = importlib.util.spec_from_file_location("_pg_bridge_aurora_" + uuid.uuid4().hex, path)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load aurora_cp.py: " + str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        if sys.modules.get(spec.name) is mod:
            sys.modules.pop(spec.name, None)
        raise
    return mod


def namespace(path, relative) -> str:
    """Stable archive partition for the default home or a named profile."""
    home = Path(path).expanduser().resolve()
    for _ in Path(relative).parts:
        home = home.parent
    return "profile:" + home.name if home.parent.name == "profiles" else "default"


def config(path, relative, feature, *, require_token: bool = True) -> tuple[str, str]:
    """Select only exact default/profile live paths; force flags cannot enroll fixtures."""
    _ = feature
    path = Path(path).expanduser().resolve()
    roots = [
        Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve(),
        (Path.home() / ".hermes").resolve(),
    ]
    root = None
    base = None
    for candidate in roots:
        if path == candidate / relative:
            root = candidate
            base = candidate.parent.parent if candidate.parent.name == "profiles" else candidate
            break
        try:
            rel = path.relative_to(candidate / "profiles")
        except ValueError:
            continue
        if len(rel.parts) >= 2 and Path(*rel.parts[1:]) == Path(relative):
            base, root = candidate, candidate / "profiles" / rel.parts[0]
            break
    if root is None or base is None:
        raise OperationalError("Aurora store requires an exact default/profile path")
    guard = _load_aurora_guard()
    layers = [os.environ]
    for home in dict.fromkeys((root, base)):
        layers.extend(guard._read_root_env_layers(home))

    def resolve(keys, default=""):
        return next(
            (str(layer[k]).strip() for layer in layers for k in keys if str(layer.get(k) or "").strip()),
            default,
        )

    url = resolve(guard.URL_KEYS, guard.DEFAULT_CP_URL).rstrip("/")
    token = resolve(guard.TOKEN_KEYS)
    if require_token and not token:
        raise OperationalError("Aurora primary selected but CP token is missing")
    return url, token


@lru_cache(maxsize=1)
def connection_type():
    class Connection(CPPostgresConnection):
        def _post(self, path, payload, **kwargs):
            guard = _load_aurora_guard()
            refusal = guard.live_cp_refusal_message(self.base_url)
            if refusal:
                raise OperationalError(refusal)
            return super()._post(path, payload, **kwargs)

        def begin(self, *, read_only=None):
            if self.in_transaction:
                return
            super().begin(read_only=read_only)
            if not self.read_only and read_only is not True:
                try:
                    self.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
                        ("hermes-store:" + self.schema,),
                    )
                except BaseException:
                    self.rollback()
                    raise

        def __enter__(self):
            self.begin()
            return self

    return Connection


def open_store(path, relative, feature, schema, *, read_only: bool = False, timeout: float = 10):
    cfg = config(path, relative, feature)
    return connection_type()(*cfg, schema=schema, read_only=read_only, timeout=timeout)

