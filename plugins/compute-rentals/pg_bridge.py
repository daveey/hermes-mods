"""SQLite-compatible CP ledgers: compute registry and worker scaler only.

Only canonical ledger paths are admitted. Missing Aurora authority, credentials
and CP outages fail closed; local ledgers are never opened.
"""
from __future__ import annotations
import json
import os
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
    _storage_sys.modules[_storage_spec.name] = storage
    try:
        _storage_spec.loader.exec_module(storage)
    except BaseException:
        if _storage_sys.modules.get(_storage_spec.name) is storage:
            _storage_sys.modules.pop(_storage_spec.name, None)
        raise
else:
    storage = _storage_sys.modules[_storage_name]
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional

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


_SHARED = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")
PATHS = {'compute_rentals': ('compute-rentals', 'registry.db'),
         'worker_scaler': ('state', 'worker-scaler.db')}


def ledger_config(path, schema):
    relative = PATHS[schema]
    home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    # Profile ledgers are live too, even when accessed from the root process.
    # Shared CP credentials/primary authority belong to the root, not the profile.
    root = home.parent.parent if home.parent.name == 'profiles' else home
    roots = [root, (Path.home() / '.hermes').resolve()]
    path = Path(path).expanduser().resolve()
    matching = None
    for candidate in roots:
        if path == candidate.joinpath(*relative):
            matching = candidate
            break
        try:
            parts = path.relative_to(candidate / 'profiles').parts
        except ValueError:
            continue
        if len(parts) == 3 and parts[1:] == relative:
            matching = candidate
            break
    if matching is None:
        raise storage.OperationalError('Aurora canonical ledger path is required; SQLite fallback refused')
    # Match configuration to the owning home and retain shared pytest isolation.
    primary_keys = ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES')
    if not _SHARED['is_flag_enabled'](matching, primary_keys):
        raise storage.OperationalError('Live ledger requires Aurora primary; SQLite fallback refused')
    cfg = _SHARED['config'](matching, enable_keys=primary_keys)
    if cfg is None:
        raise storage.OperationalError('Aurora primary ledger requires a CP token; SQLite fallback refused')
    return cfg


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
        schema: str = "compute_rentals",
        *,
        read_only: bool = False,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.schema = schema
        self.read_only = read_only
        self.timeout = timeout
        self.row_factory: Any = None
        self.isolation_level: Any = None
        self._tx_id: Optional[str] = None
        self._closed = False

    @property
    def in_transaction(self) -> bool:
        return self._tx_id is not None

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if _SHARED['is_real_urlopen'](urllib.request.urlopen):
            refusal = _SHARED['live_cp_refusal_message'](self.base_url)
            if refusal:
                raise storage.OperationalError(refusal)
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
            raise storage.OperationalError(detail) from None
        except urllib.error.URLError as exc:
            raise storage.OperationalError(str(exc)) from None

    def _use_row_factory(self) -> bool:
        return self.row_factory is storage.Row

    def begin(self, *, read_only: Optional[bool] = None) -> None:
        if self._tx_id is not None:
            return
        ro = self.read_only if read_only is None else read_only
        res = self._post(f"/v1/stores/pg-schema/{self.schema}/tx/begin", {"read_only": ro})
        self._tx_id = res["tx_id"]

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
                if self.schema == 'worker_scaler' and 'IMMEDIATE' in sql.upper():
                    self.execute("SELECT k FROM slot WHERE k='slot' FOR UPDATE")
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
        # Only schema bootstrap scripts are supported. Never silently discard data writes.
        if not all(_DDL_NOOP_RE.match(statement.strip()) for statement in script.split(';') if statement.strip()):
            raise storage.OperationalError('only schema bootstrap scripts are supported by the ledger bridge')
        return PGCursor([], [], 0, self._use_row_factory())

    def commit(self) -> None:
        if self._tx_id is not None:
            tx_id = self._tx_id
            self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{tx_id}/commit", {})
            self._tx_id = None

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
        self.begin()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()



class ClosingCPConnection(CPPostgresConnection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def open_ledger_pg(path, schema, *, read_only=False, timeout=5, closing=False):
    config = ledger_config(path, schema)
    cls = ClosingCPConnection if closing else CPPostgresConnection
    return cls(*config, schema=schema, read_only=read_only, timeout=max(timeout, 5) if schema == "compute_rentals" else timeout)