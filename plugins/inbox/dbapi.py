"""Stdlib DB-API transport for this plugin's restricted CP schema.
No backend selection or retired-plugin imports; schema/config supplied by pg_bridge.
"""
from __future__ import annotations
import json
import re
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("mods_db_errors.py")
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    if _storage_spec is None or _storage_spec.loader is None:
        raise ImportError("cannot load database error types")
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_sys.modules[_storage_name] = storage
    try:
        _storage_spec.loader.exec_module(storage)
    except BaseException:
        _storage_sys.modules.pop(_storage_name, None)
        raise
else:
    storage = _storage_sys.modules[_storage_name]
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional

class PGRow:
    """DB-API sequence/mapping row."""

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
            raise storage.OperationalError("statement was discarded before it was sent")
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
    """DB-API connection backed by `hermes-control-plane` `/v1/stores/pg-schema/<schema>/*`."""

    def __init__(
        self,
        base_url: str,
        token: str,
        schema: str = "inbox",
        *,
        read_only: bool = False,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.schema = schema
        self.read_only = read_only
        self.timeout = timeout
        self.row_factory: Any = storage.Row
        self.isolation_level: Any = None
        self._pending: Optional[list[dict[str, Any]]] = None
        self._slots: list[_DeferredCursor] = []
        self._closed = False

    @property
    def in_transaction(self) -> bool:
        return self._pending is not None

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
                raise storage.IntegrityError(detail) from None
            error = storage.OperationalError(detail)
            error.http_status = exc.code
            raise error from None
        except urllib.error.URLError as exc:
            raise storage.OperationalError(str(exc)) from None

    def _use_row_factory(self) -> bool:
        return self.row_factory is storage.Row

    def begin(self, *, read_only: Optional[bool] = None) -> None:
        """Start buffering writes; nothing is sent (and no server state exists) until observed."""
        ro = self.read_only if read_only is None else read_only
        if self._pending is None and not ro:
            self._pending = []

    def _segment_prefix(self) -> list[dict[str, Any]]:
        """Statements prepended to every flushed write segment (e.g. a namespace advisory lock)."""
        return []

    def _flush(self) -> None:
        """Send all buffered writes as ONE atomic CP /exec batch (the CP keeps no transaction)."""
        pending, slots = self._pending, self._slots
        if not pending:
            return
        self._pending, self._slots = [], []
        prefix = self._segment_prefix()
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": False, "statements": prefix + pending},
        )
        results = (res.get("results") or [])[len(prefix):]
        for slot, item in zip(slots, results):
            slot._fill(item, self._use_row_factory())

    def _enqueue(self, statement: dict[str, Any], slot_rows: int | None = None) -> "_DeferredCursor":
        slot = _DeferredCursor(self)
        self._pending.append(statement)
        self._slots.append(slot)
        return slot

    def _run(self, statement: dict[str, Any]) -> Any:
        first = (statement.get("sql") or "").lstrip().split(None, 1)
        is_read = bool(first) and first[0].upper() in ("SELECT", "WITH", "PRAGMA")
        if self._pending is not None and not self.read_only:
            if not is_read:
                return self._enqueue(statement)
            if self._pending:
                # Observing a read after buffered writes sends them atomically with the read.
                slot = self._enqueue(statement)
                self._flush()
                return slot._real
        res = self._post(
            f"/v1/stores/pg-schema/{self.schema}/exec",
            {"read_only": self.read_only, "statements": [statement]},
        )
        item = (res.get("results") or [{}])[0]
        return PGCursor(item.get("columns", []), item.get("rows", []), item.get("rowcount", -1), self._use_row_factory())

    def execute(self, sql: str, parameters: Iterable[Any] = ()) -> Any:
        if _BEGIN_RE.match(sql):
            self.begin()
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
        return self._run({"sql": sql, "params": params})

    def executemany(self, sql: str, seq_of_parameters: Iterable[Iterable[Any]]) -> Any:
        plist = [list(p) for p in seq_of_parameters]
        if not plist:
            return PGCursor([], [], 0, self._use_row_factory())
        return self._run({"sql": sql, "params_list": plist})

    def executescript(self, script: str) -> PGCursor:
        # Used for DDL setup or SQLite temp-trigger scripts; tables live in the server migration.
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
