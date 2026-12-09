"""Shared stdlib DB-API bridge for restricted Control Plane Postgres schemas.

Load by resolved sibling path, not by another enabled plugin. Routing, namespace
injection, and live-Aurora test isolation remain the responsibility of adapters.
Only tx/begin and read-only single-shot execute retry transient restart errors;
transaction exec, commit, savepoints, and writes are never replayed.
"""
from __future__ import annotations
import http.client
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional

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
        self._closed = False
        self.touched_sessions: set[str] = set()

    @property
    def in_transaction(self) -> bool:
        return self._tx_id is not None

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
                if detail == "transaction_not_found":
                    self._tx_id = None
                if ecls == "IntegrityError" or exc.code == 409:
                    raise sqlite3.IntegrityError(detail) from None
                raise sqlite3.OperationalError(detail) from None
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                if _is_transient_transport_error(exc) and attempt < len(delays):
                    time.sleep(delays[attempt])
                    attempt += 1
                    continue
                raise sqlite3.OperationalError(str(exc)) from None

    def _use_row_factory(self) -> bool:
        return self.row_factory is sqlite3.Row

    def begin(self, *, read_only: Optional[bool] = None) -> None:
        if self._tx_id is not None:
            return
        ro = self.read_only if read_only is None else read_only
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/tx/begin",
            {"read_only": ro},
            retry_transient=True,
        )
        self._tx_id = res["tx_id"]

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
        savepoint = re.fullmatch(r"\s*(SAVEPOINT|ROLLBACK TO(?: SAVEPOINT)?|RELEASE(?: SAVEPOINT)?)\s+([a-z][a-z0-9_]{0,47})\s*;?\s*", sql, re.I)
        if savepoint:
            if self._tx_id is None:
                self.begin()
            verb, name = savepoint.groups()
            action = 'rollback' if verb.upper().startswith('ROLLBACK') else ('release' if verb.upper().startswith('RELEASE') else 'savepoint')
            self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{self._tx_id}/savepoint", {'action': action, 'name': name.lower()})
            return PGCursor([], [], 0, self._use_row_factory())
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
        if self._tx_id is not None:
            res = self._post(
                f"/v1/stores/pg-schema/{self.schema}/tx/{self._tx_id}/exec",
                {"sql": sql, "params": params},
            )
            return PGCursor(res.get("columns", []), res.get("rows", []), res.get("rowcount", -1), self._use_row_factory())

        # Single-shot fast path (no lingering server tx!)
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": self.read_only, "statements": [{"sql": sql, "params": params}]},
            retry_transient=self.read_only,
        )
        first = (res.get("results") or [{}])[0]
        return PGCursor(first.get("columns", []), first.get("rows", []), first.get("rowcount", -1), self._use_row_factory())

    def executemany(self, sql: str, seq_of_parameters: Iterable[Iterable[Any]]) -> PGCursor:
        plist = [list(p) for p in seq_of_parameters]
        if not plist:
            return PGCursor([], [], 0, self._use_row_factory())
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
            self._tx_id = None
            self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{tx_id}/commit", {})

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
