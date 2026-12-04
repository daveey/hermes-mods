"""Per-minute throughput series: ``<hermes root>/cache/throughput/series.sqlite``.

One row per (gateway, metric, minute). ``value`` is the count in that minute; NULL means the minute was
not sampled (gateway offline, sampler down, a gap too long to spread). A gateway "reports" a metric when it
has any row for it inside the retention window; one that never reported has no rows, and the API returns
``null`` for its whole series rather than zeros.

Counter baselines (``counters``) survive a restart so a short sampler outage is spread over the minutes it
covered instead of being lost.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})
_DEFAULT_CP_URL = "http://127.0.0.1:8780"
_ENV_FILE_CACHE: dict[str, tuple[int, dict[str, str]]] = {}
_AURORA_GUARD: Optional[dict[str, Any]] = None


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


def _aurora_guard() -> dict[str, Any]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _AURORA_GUARD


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
                if k.startswith("export "):
                    k = k[len("export "):].strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    parsed[k] = v
    except OSError:
        return {}
    _ENV_FILE_CACHE[key] = (st.st_mtime_ns, parsed)
    return parsed


def _is_live_throughput_path(path: Path) -> tuple[bool, str]:
    resolved = path.expanduser().resolve()
    roots: list[Path] = []
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        roots.append(Path(env_home).expanduser().resolve())
    default_home = (Path.home() / ".hermes").resolve()
    if default_home not in roots:
        roots.append(default_home)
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


def _aurora_throughput_config(path: Path) -> Optional[tuple[str, str, str]]:
    explicit = os.environ.get("HERMES_AURORA_THROUGHPUT", "").strip().lower()
    if explicit in _FALSY:
        return None
    force = (
        explicit in _TRUTHY
        or os.environ.get("HERMES_AURORA_STORES_FORCE", "").strip().lower() in _TRUTHY
    )
    is_live, namespace = _is_live_throughput_path(path)
    if not force and not is_live:
        return None
    custom_ns = os.environ.get("HERMES_AURORA_STORE_NAMESPACE", "").strip()
    if custom_ns:
        namespace = custom_ns
    raw_home = os.environ.get("HERMES_HOME", "").strip()
    hermes_root = Path(raw_home or (Path.home() / ".hermes")).expanduser()
    guard = _aurora_guard()
    allow_env_files = True
    if guard["pytest_live_aurora_blocked"]():
        allow_env_files = guard["env_files_allowed_under_pytest"](raw_home)
    dot_env = _read_env_file(hermes_root / ".env") if (is_live and allow_env_files) else {}
    cp_env = _read_env_file(hermes_root / "aurora-cp.env") if (is_live and allow_env_files) else {}
    opt_out_file = (
        dot_env.get("HERMES_AURORA_THROUGHPUT", "").strip().lower()
        or cp_env.get("HERMES_AURORA_THROUGHPUT", "").strip().lower()
    )
    if not explicit and opt_out_file in _FALSY:
        return None
    primary_raw = (
        os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or os.environ.get("HERMES_AURORA_STORES", "").strip().lower()
        or dot_env.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or dot_env.get("HERMES_AURORA_STORES", "").strip().lower()
        or cp_env.get("HERMES_AURORA_PRIMARY", "").strip().lower()
        or cp_env.get("HERMES_AURORA_STORES", "").strip().lower()
    )
    kanban_raw = (
        os.environ.get("HERMES_AURORA_KANBAN", "").strip().lower()
        or dot_env.get("HERMES_AURORA_KANBAN", "").strip().lower()
        or cp_env.get("HERMES_AURORA_KANBAN", "").strip().lower()
    )
    # Native stateless-worker and card-cutover gateways (e.g. MacBook/mini/pool workers)
    # advertise HERMES_AURORA_KANBAN in env/.env/aurora-cp.env even when session-primary is 0.
    default_series_paths = {
        (Path.home() / ".hermes/cache/throughput/series.sqlite").resolve(),
        (hermes_root / "cache/throughput/series.sqlite").resolve(),
    }
    native_worker = (
        path.expanduser().resolve() in default_series_paths
        and kanban_raw in _TRUTHY
    )
    if not force and opt_out_file not in _TRUTHY and primary_raw not in _TRUTHY and not native_worker:
        return None
    cp_url = (
        os.environ.get("HERMES_AURORA_CP_URL", "").strip()
        or dot_env.get("HERMES_AURORA_CP_URL", "").strip()
        or cp_env.get("HERMES_AURORA_CP_URL", "").strip()
        or _DEFAULT_CP_URL
    ).rstrip("/")
    token = (
        os.environ.get("HERMES_AURORA_CP_TOKEN", "").strip()
        or os.environ.get("HERMES_CP_API_TOKEN", "").strip()
        or os.environ.get("HERMES_CONTROL_PLANE_TOKEN", "").strip()
    )
    if not token and allow_env_files:
        token = (
            cp_env.get("HERMES_AURORA_CP_TOKEN", "")
            or cp_env.get("HERMES_CP_API_TOKEN", "")
            or cp_env.get("HERMES_CONTROL_PLANE_TOKEN", "")
            or dot_env.get("HERMES_AURORA_CP_TOKEN", "")
            or dot_env.get("HERMES_CP_API_TOKEN", "")
        )
    return cp_url, token, namespace


def _cp_request(base_url: str, token: str, method: str, endpoint: str, payload=None, params=None, timeout: float = 15.0):
    guard = _aurora_guard()
    if guard["is_real_urlopen"](urllib.request.urlopen):
        refusal = guard["live_cp_refusal_message"](base_url)
        if refusal:
            raise RuntimeError(refusal)
    url = f"{base_url}{endpoint}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

RETENTION_S = 8 * 24 * 3600
SPREAD_MAX_MIN = 5  # a gap of up to this many minutes is spread evenly; longer gaps are stored as missing

SCHEMA = """
CREATE TABLE IF NOT EXISTS minutes (
    gateway TEXT NOT NULL, metric TEXT NOT NULL, minute INTEGER NOT NULL, value REAL,
    PRIMARY KEY (gateway, metric, minute)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS minutes_by_time ON minutes(minute);
CREATE TABLE IF NOT EXISTS counters (
    gateway TEXT NOT NULL, metric TEXT NOT NULL, minute INTEGER NOT NULL, value REAL NOT NULL, at REAL,
    PRIMARY KEY (gateway, metric)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# Power-of-two scales tried for a REAL (see batch_rows). A double x with 2**e <= |x| < 2**(e+1) has 53 significant
# bits, so x * 2**K is an integer below 2**63 for every K in [52 - e, 62 - e]: steps of 10 always hit one for
# 2**-38 <= |x| < 2**63 (timestamps, percentages, token sums); smaller values fit when they have fewer low bits.
REAL_SCALES = tuple(range(0, 100, 10))


def _scaled(col: str, k: int) -> str:
    """SQL for ``col * 2**k`` as products of exact integer literals (each power of two, at most 2**60)."""
    return f"({col} * {2 ** min(k, 60)}" + (f" * {2 ** (k - 60)})" if k > 60 else ")")


def _real_sql(col: str) -> str:
    """``'K:m'`` with ``col == m * 2**-K`` exactly, or NULL when no ``REAL_SCALES`` K makes it an int64."""
    tries = ", ".join(f"CASE WHEN {_scaled(col, k)} = CAST({_scaled(col, k)} AS INTEGER) "
                      f"THEN '{k}:' || CAST({_scaled(col, k)} AS INTEGER) END" for k in REAL_SCALES)
    return f"COALESCE({tries})"


def batch_query(sql: str, width: int) -> str:
    """The single-row query ``batch_rows`` runs for ``sql`` (``decode_batch`` reads its value)."""
    columns = ','.join(f'c{i}' for i in range(width))
    # One flag per column: '1' REAL (sent as 'K:m'), '2' BLOB (never handed to a JSON function: SQLite 3.45+ reads
    # some BLOBs as JSONB, so x'00' would come back as null; any BLOB sends the whole result row by row), '0' other.
    flags = "''||" + '||'.join(f"(CASE typeof(c{i}) WHEN 'real' THEN '1' WHEN 'blob' THEN '2' ELSE '0' END)"
                               for i in range(width))
    values = ','.join(f"CASE typeof(c{i}) WHEN 'real' THEN {_real_sql(f'c{i}')} WHEN 'blob' THEN NULL ELSE c{i} END"
                      for i in range(width))
    unsent = ' OR '.join(f"substr(f, {i + 1}, 1) = '2' OR (substr(f, {i + 1}, 1) = '1' AND v{i} IS NULL)"
                         for i in range(width))
    # Keep enc as a coroutine rather than letting SQLite flatten it into the
    # aggregate: each fallback predicate would otherwise inline the entire flags
    # expression again (quadratic source work in width). OFFSET 0 prevents that
    # flattening on older JSON-capable SQLite too, without an eager temp table.
    return (f"WITH data({columns}) AS ({sql}), "
            f"enc(f, {','.join(f'v{i}' for i in range(width))}) AS (SELECT {flags}, {values} FROM data LIMIT -1 OFFSET 0) "
            f"SELECT CASE WHEN MAX({unsent}) THEN NULL ELSE "
            f"json_group_array(json_array(f, {','.join(f'v{i}' for i in range(width))})) END FROM enc")


def decode_batch(encoded: str) -> list:
    """Rows of ``batch_query``'s value; raises ValueError/TypeError on anything it did not produce."""
    out = []
    for flags, *values in json.loads(encoded):
        if '1' in flags:
            values = [v if f != '1' else _real(v) for f, v in zip(flags, values)]
        out.append(values)
    return out


def _real(text: str) -> float:
    k, m = text.split(':')
    return math.ldexp(float(int(m)), -int(k))  # m has at most 53 significant bits: both steps are exact


def batch_rows(c: sqlite3.Connection, sql: str, width: int, parameters=()) -> list:
    """``c.execute(sql, parameters).fetchall()``'s values, transferred as ONE SQLite row.

    Every SQLite row a cursor returns releases and re-takes the GIL. Inside the busy Desktop backend (one process,
    ~190 threads) each re-take can wait a whole switch interval (5 ms), so a read of a few thousand rows that takes
    40 ms standalone takes seconds there. Here the original SELECT (filtering, aggregation and NULL semantics
    unchanged) runs inside ``json_group_array`` and Python decodes one JSON text without releasing the GIL per row.

    Values keep their Python types and values: INTEGER (any size; json.loads keeps integer precision) -> int,
    TEXT -> str, NULL -> None, REAL -> float. No decimal text carries a REAL (JSON keeps 15 digits, and SQLite's
    printf/quote are not correctly rounded on every build: 3.50.4 misrenders ~10 % of random doubles): a REAL x
    travels as integers ``K:m`` with ``x == m * 2**-K``, found in SQL with exact operations only (scaling by a
    power of two, integer CAST, SQLite's exact INTEGER/REAL comparison). If some REAL fits no ``REAL_SCALES`` K
    (|x| >= 2**63, infinities, values with bits below 2**-90) the whole result takes the row path. A REAL -0.0
    comes back as 0.0: callers read REAL-affinity columns (SQLite stores -0.0 there as integer 0) or sums of them,
    which never produce -0.0. Any BLOB in the result, SQLite without JSON functions, and a batch that cannot be read
    back (an encoding or decode error) also use the row path, which then answers (or fails) exactly as a plain
    fetchall; other SQLite errors (locked, I/O) propagate without a retry. Rows come back in the statement's order,
    as lists (tuples on the row path)."""
    try:
        encoded = c.execute(batch_query(sql, width), parameters).fetchone()[0]
        if encoded is not None:
            return decode_batch(encoded)
    except sqlite3.OperationalError as exc:
        message = str(exc).lower()
        if not (message.startswith('no such function: json_') or 'json cannot hold blob values' in message
                or 'could not decode to utf-8' in message or 'malformed json' in message):
            raise
    except (ValueError, TypeError):  # json.loads / decode of an unexpected batch value
        pass
    return c.execute(sql, parameters).fetchall()


def minute_of(t: float) -> int:
    return int(t // 60) * 60


def spread(m_prev: int, m_now: int, delta: Optional[float]) -> list[tuple[int, Optional[float]]]:
    """Rows for the minutes ``[m_prev, m_now)`` that a delta measured between two samples covers.

    One minute: the whole delta. Up to SPREAD_MAX_MIN minutes: split evenly. Longer, or no delta: every
    minute is missing (None), never 0."""
    n = (m_now - m_prev) // 60
    if n <= 0:
        return []
    if delta is None or n > SPREAD_MAX_MIN:
        first = max(m_prev, m_now - RETENTION_S)  # never write gap rows older than the retention window
        return [(m, None) for m in range(first, m_now, 60)]
    return [(m_prev + 60 * i, delta / n) for i in range(n)]


RESERVED_MODELS = ("other", "unreported")
MODEL_KINDS = ("tokens_io", "tokens_cache")
MAX_MODELS = 64  # per reading: a hostile or buggy registry map cannot create unbounded series



def model_name(model) -> str:
    """Normalize blank names; retain the wire's reserved overflow bucket ``other``.

    ``unreported`` is also reserved by the API. Normalization is idempotent because registry
    baselines and stored deltas pass through this helper independently.
    """
    return str(model).strip()[:128] or "unknown"


def apportion(scalar: float, models: Optional[dict]) -> tuple[dict, float]:
    """Split one scalar delta into per-model deltas plus ``unreported``, always summing to ``scalar``.

    The scalar counter is the authority. Models short of it leave the rest as ``unreported``; models above it
    (per-model cumulative churn: a deleted session removes more model tokens than scalar tokens, a reset in
    one counter) are scaled down proportionally, ``unreported`` 0. Missing/empty ``models`` -> all unreported."""
    scalar = max(0.0, float(scalar))
    parts = {m: float(v) for m, v in (models or {}).items() if v and v > 0}
    total = sum(parts.values())
    if total > scalar:
        f = scalar / total if total else 0.0
        return {m: v * f for m, v in parts.items()}, 0.0
    return parts, scalar - total


def counter_delta(prev: float, cur: float) -> float:
    """A monotonic counter's increase; a decrease means the counter was reset (or rows were deleted): 0."""
    d = cur - prev
    return d if d > 0 else 0.0


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._aurora = _aurora_throughput_config(self.path)
        if self._aurora is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            # WAL is persistent in the db file: set it once, and read the row it returns. An unread row leaves the
            # statement active until its cursor is freed, and a COMMIT on that connection then fails with
            # "SQL statements in progress".
            c.execute("PRAGMA journal_mode=WAL").fetchone()
            c.executescript(SCHEMA)

    @contextlib.contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """A fresh connection for one transaction: committed (or rolled back) and closed on exit."""
        c = sqlite3.connect(str(self.path), timeout=10)
        try:
            with c:
                yield c
        finally:
            c.close()

    # --- writes -------------------------------------------------------------------------------------
    def put(self, gateway: str, metric: str, rows: Iterable[tuple[int, Optional[float]]], *, replace: bool = True):
        """Write minute rows. ``replace=False`` keeps an existing non-NULL value (a gap fill never erases data)."""
        rows = list(rows)
        if not rows:
            return
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            _cp_request(
                base_url,
                token,
                "POST",
                "/v1/stores/throughput/put",
                payload={
                    "namespace": ns,
                    "gateway": gateway,
                    "metric": metric,
                    "rows": [[int(m), v] for m, v in rows],
                    "replace": bool(replace),
                },
            )
            return
        sql = ("INSERT INTO minutes(gateway, metric, minute, value) VALUES (?,?,?,?) "
               "ON CONFLICT(gateway, metric, minute) DO UPDATE SET value=excluded.value"
               + ("" if replace else " WHERE minutes.value IS NULL"))
        with self._lock, self._conn() as c:
            c.executemany(sql, [(gateway, metric, int(m), v) for m, v in rows])

    def record_delta(self, gateway: str, metric: str, m_prev: int, m_now: int, delta: Optional[float]):
        rows = spread(m_prev, m_now, delta)
        self.put(gateway, metric, [r for r in rows if r[1] is not None])
        self.put(gateway, metric, [r for r in rows if r[1] is None], replace=False)

    def record_models(self, gateway: str, kind: str, m_prev: int, m_now: int, scalar: Optional[float],
                      models: Optional[dict]):
        """Per-model rows for ``[m_prev, m_now)`` next to a scalar delta: ``<kind>:<model>`` rows (non-zero only)
        plus ``<kind>:unreported``, written for every sampled minute (0 included) as the sampled-minute marker of
        the model view. ``scalar`` None (long gap): only missing ``unreported`` rows, never 0. Minutes before
        deployment get no rows: model history starts at deployment."""
        if scalar is None:
            self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, None)
            return
        normalized = {}
        for key, value in (models or {}).items():
            name = model_name(key)
            normalized[name] = normalized.get(name, 0.0) + value
        parts, unreported = apportion(scalar, normalized)
        unreported += parts.pop("unreported", 0.0)
        for model, v in parts.items():
            self.record_delta(gateway, f"{kind}:{model}", m_prev, m_now, v)
        self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, unreported)

    def observe_token_counter(self, gateway: str, kind: str, minute: int, value: float, at: Optional[float],
                              models: Optional[dict]):
        """``observe_counter`` for a token scalar plus its per-model cumulative counters (``models`` {model: value};
        None/empty when the machine reports no model map). A model baseline is used only when taken at the scalar's
        previous baseline minute, so a model that is new, came back after being absent, or follows a period without
        a map starts from a baseline (its tokens stay in ``unreported``) instead of a stale cumulative."""
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            _cp_request(
                base_url,
                token,
                "POST",
                "/v1/stores/throughput/observe-token-counter",
                payload={
                    "namespace": ns,
                    "gateway": gateway,
                    "kind": kind,
                    "minute": int(minute),
                    "value": float(value),
                    "at": at,
                    "models": dict(models) if models else None,
                },
            )
            return
        normalized = {}
        for key, cumulative in list((models or {}).items())[:MAX_MODELS]:
            name = model_name(key)
            normalized[name] = normalized.get(name, 0.0) + float(cumulative)
        models = normalized
        marker = f"model_sampling:{gateway}:{kind}"
        with self._lock, self._conn() as c:
            model_started = c.execute("SELECT 1 FROM meta WHERE key=?", (marker,)).fetchone() is not None
            row = c.execute("SELECT minute, value, at FROM counters WHERE gateway=? AND metric=?",
                            (gateway, kind)).fetchone()
            if row is not None and at is not None and row[2] is not None and float(at) == float(row[2]):
                return
            if row is not None and minute <= row[0]:
                return
            base = {}
            if row is not None and models:
                prefix = kind + ":"
                for metric, bmin, bval in c.execute(
                        "SELECT metric, minute, value FROM counters WHERE gateway=? AND substr(metric,1,?)=?",
                        (gateway, len(prefix), prefix)):
                    if int(bmin) == int(row[0]):
                        base[metric[len(prefix):]] = float(bval)
        if row is not None:
            deltas = {m: counter_delta(base[m], v) for m, v in models.items() if m in base}
            scalar = counter_delta(float(row[1]), float(value))
            self.record_delta(gateway, kind, int(row[0]), int(minute), scalar)
            if model_started:
                self.record_models(gateway, kind, int(row[0]), int(minute), scalar, deltas)
            # An existing scalar baseline may predate this feature. Preserve its scalar gap, but never
            # create model (even unreported) rows before our first model-aware observation.
        upsert = ("INSERT INTO counters(gateway, metric, minute, value, at) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(gateway, metric) DO UPDATE SET minute=excluded.minute, value=excluded.value, "
                  "at=excluded.at")
        with self._lock, self._conn() as c:
            c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, '1')", (marker,))
            c.execute(upsert, (gateway, kind, int(minute), float(value), at))
            c.executemany(upsert, [(gateway, f"{kind}:{m}", int(minute), v, at) for m, v in models.items()])
            c.execute("DELETE FROM counters WHERE gateway=? AND metric GLOB ? AND minute < ?",
                      (gateway, kind + ":*", int(minute) - RETENTION_S))

    def observe_counter(self, gateway: str, metric: str, minute: int, value: float, at: Optional[float] = None):
        """Feed one cumulative counter reading. The first reading is only a baseline (no row). A reading whose
        report time ``at`` equals the baseline's is stale (the machine stopped reporting): nothing is written now,
        and the gap logic decides on the next fresh reading."""
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            _cp_request(
                base_url,
                token,
                "POST",
                "/v1/stores/throughput/observe-counter",
                payload={
                    "namespace": ns,
                    "gateway": gateway,
                    "metric": metric,
                    "minute": int(minute),
                    "value": float(value),
                    "at": at,
                },
            )
            return
        with self._lock, self._conn() as c:
            row = c.execute("SELECT minute, value, at FROM counters WHERE gateway=? AND metric=?",
                            (gateway, metric)).fetchone()
        if row is not None and at is not None and row[2] is not None and float(at) == float(row[2]):
            return
        if row is not None and minute <= row[0]:
            return
        if row is not None:
            self.record_delta(gateway, metric, int(row[0]), int(minute), counter_delta(float(row[1]), float(value)))
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO counters(gateway, metric, minute, value, at) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(gateway, metric) DO UPDATE SET minute=excluded.minute, value=excluded.value, "
                      "at=excluded.at", (gateway, metric, int(minute), float(value), at))

    def get_meta(self, key: str) -> Optional[str]:
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            res = _cp_request(
                base_url,
                token,
                "GET",
                f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}",
                params={"namespace": ns},
            )
            return res.get("value")
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str):
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            _cp_request(
                base_url,
                token,
                "PUT",
                f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}",
                payload={"namespace": ns, "value": str(value)},
            )
            return
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, str(value)))

    def prune(self, now: float):
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            _cp_request(
                base_url,
                token,
                "POST",
                "/v1/stores/throughput/prune",
                payload={"namespace": ns, "cutoff": int(now) - RETENTION_S},
            )
            return
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM minutes WHERE minute < ?", (int(now) - RETENTION_S,))

    # --- reads --------------------------------------------------------------------------------------
    def reporters(self, now: float) -> set[tuple[str, str]]:
        """(gateway, metric) pairs with any row in the retention window."""
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            res = _cp_request(
                base_url,
                token,
                "GET",
                "/v1/stores/throughput/reporters",
                params={"namespace": ns, "cutoff": int(now) - RETENTION_S},
            )
            return {(g, m) for g, m in res.get("reporters", [])}
        with self._conn() as c:
            return {(g, m) for g, m in c.execute(
                "SELECT DISTINCT gateway, metric FROM minutes WHERE minute >= ?", (int(now) - RETENTION_S,))}

    def bucketed(self, since: int, until: int, bucket_s: int) -> dict[tuple[str, str], list[Optional[float]]]:
        """``{(gateway, metric): [sum per bucket]}`` over ``[since, until)``; a bucket with no sampled minute is
        None (missing), a bucket with some sampled minutes sums those."""
        return self.bucketed_sampled(since, until, bucket_s)[0]

    def bucketed_sampled(self, since: int, until: int, bucket_s: int):
        """``(sums, sampled)``: ``bucketed`` plus ``{(gateway, metric): [sampled minutes per bucket]}``, so a
        partly sampled bucket's rate can be its sum over the sampled minutes, not over the whole bucket.

        One (gateway, metric, bucket) group per result row: thousands of rows (7d: ~4.6k, 1h: ~1.9k on the hub),
        so they cross into Python as one ``batch_rows`` row."""
        n = (until - since) // bucket_s
        out: dict[tuple[str, str], list[Optional[float]]] = {}
        cover: dict[tuple[str, str], list[int]] = {}
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            res = _cp_request(
                base_url,
                token,
                "GET",
                "/v1/stores/throughput/bucketed-sampled",
                params={"namespace": ns, "since": int(since), "until": int(until), "bucket_s": int(bucket_s)},
            )
            rows = res.get("rows", [])
        else:
            with self._conn() as c:
                rows = batch_rows(
                    c, "SELECT gateway, metric, (minute - ?) / ?, SUM(value), COUNT(value) FROM minutes "
                    "WHERE minute >= ? AND minute < ? AND metric NOT GLOB '*:*' GROUP BY 1, 2, 3", 5,
                    (since, bucket_s, since, until))
        for g, m, b, total, sampled in rows:
            arr = out.setdefault((g, m), [None] * n)
            cov = cover.setdefault((g, m), [0] * n)
            if 0 <= b < n and sampled:
                arr[b] = float(total)
                cov[b] = int(sampled)
        return out, cover

    def model_minutes(self, since: int, until: int) -> dict:
        """``{kind: {model: {minute: tokens summed over gateways}}}`` over ``[since, until)`` for the model rows
        (``unreported`` included: it marks the sampled minutes). Minutes where every gateway's row is NULL are
        absent."""
        if self._aurora is not None:
            base_url, token, ns = self._aurora
            res = _cp_request(
                base_url,
                token,
                "GET",
                "/v1/stores/throughput/model-minutes",
                params={"namespace": ns, "since": int(since), "until": int(until)},
            )
            kinds = res.get("kinds", {})
            return {
                k: {
                    model: {int(minute): float(total) for minute, total in mins.items()}
                    for model, mins in kinds.get(k, {}).items()
                }
                for k in MODEL_KINDS
            }
        out: dict = {k: {} for k in MODEL_KINDS}
        with self._conn() as c:
            for kind in MODEL_KINDS:
                rows = c.execute(
                    "SELECT metric, minute, SUM(value) FROM minutes WHERE metric GLOB ? AND minute >= ? AND minute < ? "
                    "GROUP BY 1, 2 HAVING COUNT(value) > 0", (kind + ":*", since, until)).fetchall()
                for metric, minute, total in rows:
                    out[kind].setdefault(metric[len(kind) + 1:], {})[int(minute)] = float(total)
        return out
