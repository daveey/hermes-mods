"""PostgreSQL / Aurora Serverless v2 backend for the latency store.

Self-contained ``latency_*`` schema (``CREATE TABLE IF NOT EXISTS``) with the
exact same contract as SQLite ``Store``. Uses a lightweight thread-safe
connection pool over ``psycopg`` (v3) and transaction-scoped advisory locks
for single-writer reconciliation across processes.
"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
import json
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time
from zoneinfo import ZoneInfo

from .store import (
    MIN_RETENTION_SECONDS,
    RETENTION_SECONDS,
    _bucket,
    _edge,
    _number,
    _sample,
    _stats,
    StoreUnavailable,
)

# Deterministic 64-bit advisory lock ID for single-writer reconcile/prune.
_RECONCILE_LOCK_KEY = 74910283749199

_SCHEMA_STATEMENTS = (
    '''CREATE TABLE IF NOT EXISTS latency_identities (
        id TEXT PRIMARY KEY,
        start DOUBLE PRECISION NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS latency_identities_start ON latency_identities (start)',
    '''CREATE TABLE IF NOT EXISTS latency_hist (
        metric TEXT NOT NULL,
        host TEXT NOT NULL,
        hour BIGINT NOT NULL,
        bucket INTEGER NOT NULL,
        n BIGINT NOT NULL,
        PRIMARY KEY (metric, host, hour, bucket)
    )''',
    'CREATE INDEX IF NOT EXISTS latency_hist_hour ON latency_hist (hour)',
    '''CREATE TABLE IF NOT EXISTS latency_hist_min (
        metric TEXT NOT NULL,
        host TEXT NOT NULL,
        minute BIGINT NOT NULL,
        bucket INTEGER NOT NULL,
        n BIGINT NOT NULL,
        PRIMARY KEY (metric, host, minute, bucket)
    )''',
    'CREATE INDEX IF NOT EXISTS latency_hist_min_minute ON latency_hist_min (minute)',
    '''CREATE TABLE IF NOT EXISTS latency_slow (
        id TEXT PRIMARY KEY,
        metric TEXT NOT NULL,
        day BIGINT NOT NULL,
        start DOUBLE PRECISION NOT NULL,
        dur DOUBLE PRECISION NOT NULL,
        sample TEXT NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS latency_slow_group ON latency_slow (metric, day, dur DESC, id)',
    '''CREATE TABLE IF NOT EXISTS latency_cursors (
        source TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS latency_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS latency_contributions (
        id TEXT PRIMARY KEY,
        metric TEXT NOT NULL,
        host TEXT NOT NULL,
        start DOUBLE PRECISION NOT NULL,
        dur DOUBLE PRECISION NOT NULL,
        sample TEXT NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS latency_contributions_day ON latency_contributions (metric, start, dur)',
    '''CREATE TABLE IF NOT EXISTS latency_turn_spans (
        trace TEXT NOT NULL,
        span TEXT NOT NULL,
        start DOUBLE PRECISION NOT NULL,
        sample TEXT NOT NULL,
        PRIMARY KEY (trace, span, sample)
    )''',
    'CREATE INDEX IF NOT EXISTS latency_turn_spans_start ON latency_turn_spans (start DESC)',
)


def _import_psycopg():
    """Import psycopg (v3), probing version-matched local venvs when absent from managed Python."""
    try:
        import psycopg
        return psycopg
    except ImportError:
        pass
    import importlib
    py_ver = f'python{sys.version_info.major}.{sys.version_info.minor}'
    candidates = []
    explicit = (os.environ.get('HERMES_LATENCY_PG_SITE') or '').strip()
    if explicit:
        candidates.append(Path(explicit))
    plugin_dir = Path(__file__).resolve().parent
    candidates.append(plugin_dir / '.venv' / 'lib' / py_ver / 'site-packages')
    hermes_home = (os.environ.get('HERMES_HOME') or '').strip()
    roots = [Path(hermes_home)] if hermes_home else []
    default_home = Path.home() / '.hermes'
    if default_home not in roots:
        roots.append(default_home)
    for root in roots:
        candidates.append(root / 'latency' / '.venv' / 'lib' / py_ver / 'site-packages')
        candidates.append(root / 'hermes-agent' / '.venv' / 'lib' / py_ver / 'site-packages')
    for cand in candidates:
        added = False
        cand_str = str(cand)
        try:
            if not (cand.is_dir() and (cand / 'psycopg').is_dir()):
                continue
            if cand_str not in sys.path:
                sys.path.append(cand_str)
                added = True
            importlib.invalidate_caches()
            import psycopg
            return psycopg
        except (ImportError, OSError):
            if added and cand_str in sys.path:
                sys.path.remove(cand_str)
            continue
    import psycopg  # re-raise original ImportError
    return psycopg


class PgStore:
    """PostgreSQL-backed latency store with full Store API parity."""

    backend = 'postgres'

    def __init__(self, dsn, *, max_pool=4, connect_timeout=10):
        psycopg = _import_psycopg()
        self._psycopg = psycopg
        self.dsn = str(dsn)
        self.path = None
        self._connect_timeout = connect_timeout
        self._pool = queue.LifoQueue(maxsize=max_pool)
        self._closed = False
        self._close_lock = threading.Lock()
        self._ensure_schema()

    def _new_conn(self):
        return self._psycopg.connect(
            self.dsn,
            autocommit=False,
            connect_timeout=self._connect_timeout,
            options='-c statement_timeout=2000 -c lock_timeout=2000',
        )

    @contextmanager
    def _connection(self):
        conn = None
        while True:
            try:
                candidate = self._pool.get_nowait()
            except queue.Empty:
                break
            if not candidate.closed:
                try:
                    if candidate.info.transaction_status != 0:
                        candidate.rollback()
                    conn = candidate
                    break
                except Exception:
                    try:
                        candidate.close()
                    except Exception:
                        pass
            else:
                try:
                    candidate.close()
                except Exception:
                    pass
        if conn is None:
            try:
                conn = self._new_conn()
            except self._psycopg.Error:
                raise StoreUnavailable() from None
        broken = False
        try:
            yield conn
            conn.commit()
        except Exception as error:
            broken = True
            try:
                if not conn.closed:
                    conn.rollback()
            except Exception:
                pass
            if isinstance(error, self._psycopg.Error):
                raise StoreUnavailable() from None
            raise
        finally:
            if broken or self._closed or conn.closed:
                try:
                    conn.close()
                except Exception:
                    pass
            else:
                try:
                    self._pool.put_nowait(conn)
                except queue.Full:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def close(self):
        with self._close_lock:
            self._closed = True
            while True:
                try:
                    conn = self._pool.get_nowait()
                except queue.Empty:
                    break
                try:
                    conn.close()
                except Exception:
                    pass

    def _ensure_schema(self):
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', (_RECONCILE_LOCK_KEY,))
                for stmt in _SCHEMA_STATEMENTS:
                    cur.execute(stmt)
                cur.execute('SELECT 1 FROM latency_hist LIMIT 1')
                existed = cur.fetchone() is not None
                cur.execute('INSERT INTO latency_metadata (key,value) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                            ('hist_min_since', json.dumps(time.time() if existed else 0)))

    def ingest(self, samples, source=None, cursor=None, accepted=None):
        samples = [_sample(s) for s in samples]
        encoded_cursor = json.dumps(cursor, allow_nan=False)
        inserted = 0
        with self._connection() as conn:
            with conn.cursor() as cur:
                groups = set()
                hist_deltas = defaultdict(int)
                min_deltas = defaultdict(int)
                slow_rows = []
                for sample in samples:
                    cur.execute(
                        'INSERT INTO latency_identities (id, start) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING',
                        (sample['id'], sample['start']),
                    )
                    if cur.rowcount == 0:
                        continue
                    inserted += 1
                    if accepted is not None:
                        accepted.append(sample)
                    hour = math.floor(sample['start'] / 3600) * 3600
                    minute = math.floor(sample['start'] / 60) * 60
                    day = math.floor(sample['start'] / 86400) * 86400
                    bucket = _bucket(sample['dur_ms'])
                    hist_deltas[(sample['metric'], sample['host'], hour, bucket)] += 1
                    min_deltas[(sample['metric'], sample['host'], minute, bucket)] += 1
                    slow_rows.append((
                        sample['id'], sample['metric'], day, sample['start'],
                        sample['dur_ms'], json.dumps(sample, allow_nan=False),
                    ))
                    groups.add((sample['metric'], day))
                if hist_deltas:
                    cur.executemany(
                        '''INSERT INTO latency_hist (metric, host, hour, bucket, n) VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (metric, host, hour, bucket) DO UPDATE SET n = latency_hist.n + EXCLUDED.n''',
                        [(m, h, hr, b, n) for (m, h, hr, b), n in hist_deltas.items()],
                    )
                if min_deltas:
                    cur.executemany(
                        '''INSERT INTO latency_hist_min (metric, host, minute, bucket, n) VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (metric, host, minute, bucket) DO UPDATE SET n = latency_hist_min.n + EXCLUDED.n''',
                        [(m, h, mn, b, n) for (m, h, mn, b), n in min_deltas.items()],
                    )
                if slow_rows:
                    cur.executemany(
                        '''INSERT INTO latency_slow (id, metric, day, start, dur, sample)
                           VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING''',
                        slow_rows,
                    )
                for metric, day in groups:
                    cur.execute(
                        '''DELETE FROM latency_slow WHERE metric = %s AND day = %s AND id NOT IN
                           (SELECT id FROM latency_slow WHERE metric = %s AND day = %s
                            ORDER BY dur DESC, id ASC LIMIT 20)''',
                        (metric, day, metric, day),
                    )
                if source is not None:
                    cur.execute(
                        '''INSERT INTO latency_cursors (source, value) VALUES (%s, %s)
                           ON CONFLICT (source) DO UPDATE SET value = EXCLUDED.value''',
                        (source, encoded_cursor),
                    )
        return inserted

    def reconcile(self, samples, metrics, source, cursor, observed_ids, now=None):
        samples = [_sample(s) for s in samples]
        metrics = set(metrics)
        if any(s['metric'] not in metrics for s in samples):
            raise ValueError('sample outside reconciled metrics')
        encoded = json.dumps(cursor, allow_nan=False)
        incoming = {s['id']: s for s in samples}
        observed_ids = set(observed_ids) | incoming.keys()
        ref_now = now
        if ref_now is None and isinstance(cursor, dict):
            at = cursor.get('at')
            if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at):
                ref_now = at
        if ref_now is None and samples:
            ref_now = max(s['start'] for s in samples)
        min_cutoff = (
            math.floor((_number(ref_now, 'now') - MIN_RETENTION_SECONDS) / 60) * 60
            if ref_now is not None
            else None
        )
        changed, groups = 0, set()
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', (_RECONCILE_LOCK_KEY,))
                for metric in sorted(metrics):
                    marker = 'event-semantics-v2:' + metric
                    cur.execute('SELECT 1 FROM latency_metadata WHERE key = %s', (marker,))
                    if cur.fetchone() is None:
                        for table in ('latency_hist', 'latency_hist_min', 'latency_slow', 'latency_contributions'):
                            cur.execute(f'DELETE FROM {table} WHERE metric = %s', (metric,))
                        cur.execute(
                            'INSERT INTO latency_metadata (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING',
                            (marker, 'true'),
                        )

                existing_map = {}
                if observed_ids:
                    cur.execute(
                        'SELECT id, sample FROM latency_contributions WHERE id = ANY(%s)',
                        (list(observed_ids),),
                    )
                    existing_map = {row[0]: json.loads(row[1]) for row in cur.fetchall()}

                def adjust(s, delta):
                    hour = math.floor(s['start'] / 3600) * 3600
                    b = _bucket(s['dur_ms'])
                    key = (s['metric'], s['host'], hour, b)
                    if delta < 0:
                        cur.execute(
                            'UPDATE latency_hist SET n = n - 1 WHERE metric = %s AND host = %s AND hour = %s AND bucket = %s',
                            key,
                        )
                        cur.execute(
                            'DELETE FROM latency_hist WHERE metric = %s AND host = %s AND hour = %s AND bucket = %s AND n <= 0',
                            key,
                        )
                    else:
                        cur.execute(
                            '''INSERT INTO latency_hist (metric, host, hour, bucket, n) VALUES (%s, %s, %s, %s, 1)
                               ON CONFLICT (metric, host, hour, bucket) DO UPDATE SET n = latency_hist.n + 1''',
                            key,
                        )
                    minute = math.floor(s['start'] / 60) * 60
                    if min_cutoff is None or minute >= min_cutoff:
                        mkey = (s['metric'], s['host'], minute, b)
                        if delta < 0:
                            cur.execute(
                                'UPDATE latency_hist_min SET n = n - 1 WHERE metric = %s AND host = %s AND minute = %s AND bucket = %s',
                                mkey,
                            )
                            cur.execute(
                                'DELETE FROM latency_hist_min WHERE metric = %s AND host = %s AND minute = %s AND bucket = %s AND n <= 0',
                                mkey,
                            )
                        else:
                            cur.execute(
                                '''INSERT INTO latency_hist_min (metric, host, minute, bucket, n) VALUES (%s, %s, %s, %s, 1)
                                   ON CONFLICT (metric, host, minute, bucket) DO UPDATE SET n = latency_hist_min.n + 1''',
                                mkey,
                            )
                    groups.add((s['metric'], math.floor(s['start'] / 86400) * 86400))

                ident_upserts = []
                for identity in observed_ids:
                    old = existing_map.get(identity)
                    new = incoming.get(identity)
                    if old and old['metric'] not in metrics:
                        raise ValueError('identity belongs to another metric')
                    if new:
                        ident_upserts.append((identity, new['start']))
                    if old == new:
                        continue
                    changed += 1
                    if old:
                        adjust(old, -1)
                        cur.execute('DELETE FROM latency_contributions WHERE id = %s', (identity,))
                    if new:
                        adjust(new, 1)
                        cur.execute(
                            '''INSERT INTO latency_contributions (id, metric, host, start, dur, sample)
                               VALUES (%s, %s, %s, %s, %s, %s)''',
                            (identity, new['metric'], new['host'], new['start'], new['dur_ms'], json.dumps(new, allow_nan=False)),
                        )
                if ident_upserts:
                    cur.executemany(
                        '''INSERT INTO latency_identities (id, start) VALUES (%s, %s)
                           ON CONFLICT (id) DO UPDATE SET start = EXCLUDED.start''',
                        ident_upserts,
                    )

                for metric in sorted(metrics):
                    # Always prune expired minutes first so actual_min == expected_min on idle cycles.
                    if min_cutoff is not None:
                        cur.execute(
                            'DELETE FROM latency_hist_min WHERE metric = %s AND minute < %s',
                            (metric, min_cutoff),
                        )
                    # Verify bounded 2h hist_min using indexed range scan.
                    expected_min = defaultdict(int)
                    if min_cutoff is not None:
                        cur.execute(
                            'SELECT host, start, dur FROM latency_contributions WHERE metric = %s AND start >= %s',
                            (metric, min_cutoff),
                        )
                    else:
                        cur.execute(
                            'SELECT host, start, dur FROM latency_contributions WHERE metric = %s',
                            (metric,),
                        )
                    for host, start, dur in cur.fetchall():
                        expected_min[(host, math.floor(start / 60) * 60, _bucket(dur))] += 1
                    cur.execute(
                        'SELECT host, minute, bucket, n FROM latency_hist_min WHERE metric = %s',
                        (metric,),
                    )
                    actual_min = {(h, mn, b): int(n) for h, mn, b, n in cur.fetchall()}
                    if actual_min != expected_min:
                        cur.execute('DELETE FROM latency_hist_min WHERE metric = %s', (metric,))
                        if expected_min:
                            cur.executemany(
                                'INSERT INTO latency_hist_min (metric, host, minute, bucket, n) VALUES (%s, %s, %s, %s, %s)',
                                [(metric, h, mn, b, n) for (h, mn, b), n in expected_min.items()],
                            )

                    # Always compare latency_hist to the authoritative contributions (SQLite
                    # parity). A count-only check misses same-total bucket drift, e.g. a stale
                    # legacy collector or manual edit. Aggregate in SQL so only distinct
                    # (host, hour, duration) groups cross the wire, then bucket in Python.
                    expected = defaultdict(int)
                    days = set()
                    cur.execute(
                        '''SELECT host, (FLOOR(start / 3600) * 3600)::bigint, dur, COUNT(*)
                           FROM latency_contributions WHERE metric = %s GROUP BY 1, 2, 3''',
                        (metric,),
                    )
                    for host, hour, dur, n in cur.fetchall():
                        expected[(host, int(hour), _bucket(dur))] += int(n)
                        days.add(int(hour) // 86400 * 86400)
                    cur.execute(
                        'SELECT host, hour, bucket, n FROM latency_hist WHERE metric = %s',
                        (metric,),
                    )
                    actual = {(h, int(hr), int(b)): int(n) for h, hr, b, n in cur.fetchall()}
                    if actual != expected:
                        cur.execute('SELECT DISTINCT day FROM latency_slow WHERE metric = %s', (metric,))
                        days.update(int(row[0]) for row in cur.fetchall())
                        cur.execute('DELETE FROM latency_hist WHERE metric = %s', (metric,))
                        if expected:
                            cur.executemany(
                                'INSERT INTO latency_hist (metric, host, hour, bucket, n) VALUES (%s, %s, %s, %s, %s)',
                                [(metric, h, hr, b, n) for (h, hr, b), n in expected.items()],
                            )
                        groups.update((metric, day) for day in days)

                for metric, day in groups:
                    cur.execute('DELETE FROM latency_slow WHERE metric = %s AND day = %s', (metric, day))
                for metric, day in groups:
                    cur.execute(
                        '''INSERT INTO latency_slow (id, metric, day, start, dur, sample)
                           SELECT id, metric, %s, start, dur, sample FROM latency_contributions
                           WHERE metric = %s AND start >= %s AND start < %s
                           ORDER BY dur DESC, id ASC LIMIT 20''',
                        (day, metric, day, day + 86400),
                    )
                cur.execute(
                    '''INSERT INTO latency_cursors (source, value) VALUES (%s, %s)
                       ON CONFLICT (source) DO UPDATE SET value = EXCLUDED.value''',
                    (source, encoded),
                )
        return changed

    def cursor(self, source):
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT value FROM latency_cursors WHERE source = %s', (source,))
                row = cur.fetchone()
        return json.loads(row[0]) if row else None

    def meta_get(self, key, default=None):
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT value FROM latency_metadata WHERE key = %s', (key,))
                row = cur.fetchone()
        return json.loads(row[0]) if row else default

    def meta_set(self, key, value):
        encoded = json.dumps(value, allow_nan=False)
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    '''INSERT INTO latency_metadata (key, value) VALUES (%s, %s)
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value''',
                    (key, encoded),
                )

    def prune(self, now):
        now_num = _number(now, 'now')
        cutoff = now_num - RETENTION_SECONDS
        min_cutoff = math.floor((now_num - MIN_RETENTION_SECONDS) / 60) * 60
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', (_RECONCILE_LOCK_KEY,))
                for table in ('latency_identities', 'latency_slow', 'latency_contributions'):
                    cur.execute(f'DELETE FROM {table} WHERE start < %s', (cutoff,))
                cur.execute('DELETE FROM latency_hist WHERE hour + 3600 <= %s', (cutoff,))
                cur.execute('DELETE FROM latency_hist_min WHERE minute < %s', (min_cutoff,))

    def components(self, parent, since, until):
        since, until = _number(since, 'since'), _number(until, 'until')
        sub_hour = until - since <= 3600
        lower = math.floor(since / 3600) * 3600
        lower_min = math.floor(since / 60) * 60
        like_pat = parent.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '~%'
        rows = []
        with self._connection() as conn:
            with conn.cursor() as cur:
                if sub_hour:
                    cur.execute(
                        '''SELECT metric, bucket, SUM(n) FROM latency_hist_min
                           WHERE metric LIKE %s ESCAPE '!' AND minute >= %s AND minute < %s
                           GROUP BY metric, bucket''',
                        (like_pat, lower_min, until if until > since else lower_min),
                    )
                    rows = cur.fetchall()
                if not rows:
                    cur.execute(
                        '''SELECT metric, bucket, SUM(n) FROM latency_hist
                           WHERE metric LIKE %s ESCAPE '!' AND hour >= %s AND hour < %s
                           GROUP BY metric, bucket''',
                        (like_pat, lower, until if until > since else lower),
                    )
                    rows = cur.fetchall()
        hists = defaultdict(lambda: defaultdict(int))
        for metric, bucket, n in rows:
            hists[metric[len(parent) + 1:]][int(bucket)] += int(n)
        parts = []
        for name, hist in hists.items():
            total = sum(_edge(b) * n for b, n in hist.items())
            parts.append(dict(name=name, total_ms=total, **_stats(hist)))
        whole = sum(p['total_ms'] for p in parts if p['name'] in ('model', 'tools')) or None
        for p in parts:
            p['share'] = p['total_ms'] / whole if whole else None
            p.pop('p99', None)
        rank = {'model': 0, 'tools': 1}
        return sorted(parts, key=lambda p: (rank.get(p['name'], 2), -p['total_ms'], p['name']))

    def view(self, metric, since, until, timezone='America/Los_Angeles'):
        since, until = _number(since, 'since'), _number(until, 'until')
        if until < since:
            raise ValueError('until must not precede since')
        zone = ZoneInfo(timezone)
        sub_hour = until - since <= 3600
        lower = math.floor(since / 3600) * 3600
        lower_min = math.floor(since / 60) * 60
        min_rows = []
        use_min = False
        with self._connection() as conn:
            with conn.cursor() as cur:
                if sub_hour:
                    cur.execute(
                        '''SELECT minute, bucket, n FROM latency_hist_min
                           WHERE metric = %s AND minute >= %s AND minute < %s''',
                        (metric, lower_min, until if until > since else lower_min),
                    )
                    min_rows = cur.fetchall()
                    if min_rows:
                        use_min = True
                    else:
                        cur.execute('SELECT MIN(minute) FROM latency_hist_min')
                        oldest_min = cur.fetchone()[0]
                        if oldest_min is not None and oldest_min <= lower_min:
                            use_min = True
                cur.execute(
                    '''SELECT hour, bucket, n FROM latency_hist
                       WHERE metric = %s AND hour >= %s AND hour < %s''',
                    (metric, lower, until if until > since else lower),
                )
                rows = cur.fetchall()
                cur.execute(
                    '''SELECT sample FROM latency_slow
                       WHERE metric = %s AND start >= %s AND start < %s
                       ORDER BY dur DESC, id ASC LIMIT 20''',
                    (metric, since, until),
                )
                slow = cur.fetchall()
        total, days, hours, minutes = (
            defaultdict(int),
            defaultdict(lambda: defaultdict(int)),
            defaultdict(lambda: defaultdict(int)),
            defaultdict(lambda: defaultdict(int)),
        )
        if use_min:
            for minute, bucket, n in min_rows:
                minute, bucket, n = int(minute), int(bucket), int(n)
                hour = math.floor(minute / 3600) * 3600
                total[bucket] += n
                days[datetime.fromtimestamp(minute, zone).date().isoformat()][bucket] += n
                hours[hour][bucket] += n
                minutes[minute][bucket] += n
        else:
            for hour, bucket, n in rows:
                hour, bucket, n = int(hour), int(bucket), int(n)
                total[bucket] += n
                days[datetime.fromtimestamp(hour, zone).date().isoformat()][bucket] += n
                hours[hour][bucket] += n
        result = {
            **_stats(total),
            'series': [{'day': day, **_stats(hist)} for day, hist in sorted(days.items())],
            'hours': [{'hour': hour, **_stats(hist)} for hour, hist in sorted(hours.items())],
            'slowest': [json.loads(row[0]) for row in slow],
        }
        if sub_hour:
            result['minutes'] = [{'minute': minute, **_stats(hist)} for minute, hist in sorted(minutes.items())]
            coverage = self.meta_get('hist_min_since') or 0
            result['minute_coverage'] = {'since': coverage, 'complete': lower_min >= coverage}
        return result

    def hist_rows_since(self, since_hour_end, until):
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    'SELECT metric, host, hour, bucket, n FROM latency_hist WHERE hour + 3600 > %s AND hour < %s',
                    (since_hour_end, until),
                )
                return [(m, h, int(hr), int(b), int(n)) for m, h, hr, b, n in cur.fetchall()]

    def ingest_turn_spans(self, admitted, now, retention, max_traces, accepted=None):
        inserted = 0
        with self._connection() as conn:
            with conn.cursor() as cur:
                for row in admitted:
                    cur.execute(
                        '''INSERT INTO latency_turn_spans (trace, span, start, sample)
                           VALUES (%s, %s, %s, %s) ON CONFLICT (trace, span, sample) DO NOTHING''',
                        (row['trace_id'], row['span_id'], row['start'], json.dumps(row, sort_keys=True)),
                    )
                    inserted += cur.rowcount
                    if cur.rowcount and accepted is not None:
                        accepted.append(row)
                cur.execute('DELETE FROM latency_turn_spans WHERE start < %s', (now - retention,))
                cur.execute(
                    '''DELETE FROM latency_turn_spans WHERE trace NOT IN
                       (SELECT trace FROM latency_turn_spans GROUP BY trace ORDER BY MAX(start) DESC, trace ASC LIMIT %s)''',
                    (max_traces,),
                )
                cur.execute(
                    '''DELETE FROM latency_turn_spans WHERE ctid NOT IN
                       (SELECT ctid FROM latency_turn_spans ORDER BY start DESC, trace ASC, span ASC LIMIT %s)''',
                    (max_traces * 10,),
                )
        return inserted

    def canonical_export_snapshot(self, until, now):
        from . import canonical
        with self._connection() as db:
            with db.cursor() as cur:
                cur.execute('SELECT pg_try_advisory_xact_lock(%s)', (74910283749200,))
                if not cur.fetchone()[0]:
                    raise StoreUnavailable(reason='canonical snapshot busy')
                # One statement snapshot for histogram plus state/coverage prevents
                # concurrent reconciliation from producing a mixed population.
                cur.execute('''SELECT
                    (SELECT value FROM latency_metadata WHERE key=%s),
                    (SELECT value FROM latency_metadata WHERE key='hist_min_since'),
                    (SELECT value FROM latency_metadata WHERE key=%s),
                    (SELECT COALESCE(json_agg(r), '[]'::json) FROM
                      (SELECT metric,host,bucket,SUM(n) AS n FROM latency_hist_min
                       WHERE minute >= %s AND minute < %s GROUP BY metric,host,bucket) r)''',
                    (canonical.METADATA_NAME, 'otlp.histogram.v3', until - canonical.WINDOW_SECONDS, until))
                raw, coverage, hist, rows = cur.fetchone()
                raw, snapshot = canonical.update(raw,
                    [(r['metric'], r['host'], r['bucket'], r['n']) for r in rows],
                    json.loads(coverage) if coverage else 0, until, now, 1600 - (json.loads(hist)['physical'] if hist else 0))
                cur.execute('''INSERT INTO latency_metadata (key,value) VALUES (%s,%s)
                               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value''', (canonical.METADATA_NAME, raw))
        return snapshot

    def observe_export_histograms(self, observations):
        """One shared aggregation domain across every process/host using this DB."""
        from . import histogram
        with self._connection() as db:
            with db.cursor() as cur:
                # Lock also arbitrates the first insert; SELECT FOR UPDATE alone
                # cannot lock a row that does not exist yet. Never retry contention.
                cur.execute('SELECT pg_try_advisory_xact_lock(%s)', (74910283749200,))
                if not cur.fetchone()[0]:
                    raise StoreUnavailable(reason='histogram aggregation busy')
                cur.execute('SELECT value FROM latency_metadata WHERE key=%s', (histogram.METADATA_NAME,))
                row = cur.fetchone()
                from .canonical import METADATA_NAME
                cur.execute('SELECT value FROM latency_metadata WHERE key=%s', (METADATA_NAME,))
                canonical = cur.fetchone()
                saved = json.loads(canonical[0]) if canonical else None
                reserved = 3 + len(saved['admitted']) + 3 * len(saved['metrics']) if saved else 0
                raw, snapshot = histogram.update(row[0] if row else None, observations, 1600 - reserved)
                cur.execute('''INSERT INTO latency_metadata (key,value) VALUES (%s,%s)
                               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value''', (histogram.METADATA_NAME, raw))
        return snapshot

    def claim_export_samples(self, samples):
        claimed = []
        with self._connection() as db:
            with db.cursor() as cur:
                for sample in samples:
                    cur.execute('INSERT INTO latency_identities (id,start) VALUES (%s,%s) ON CONFLICT (id) DO NOTHING',
                        ('otlp.sample:' + sample['id'], sample['start']))
                    if cur.rowcount:
                        claimed.append(sample)
        return claimed

    def claim_turn_observations(self, observations):
        """Unique identity inserts arbitrate concurrent processes, not a Python lock."""
        claimed = []
        with self._connection() as db:
            with db.cursor() as cur:
                for trace, stage, host, seconds, start in observations:
                    identity = 'otlp.turn-stage:' + trace + ':' + stage
                    cur.execute('INSERT INTO latency_identities (id,start) VALUES (%s,%s) ON CONFLICT (id) DO NOTHING',
                                (identity, start))
                    if cur.rowcount:
                        claimed.append((stage, host, seconds))
        return claimed

    def turn_rows(self, traces):
        traces = sorted(set(traces))
        if not traces:
            return []
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT sample FROM latency_turn_spans WHERE trace = ANY(%s)', (traces,))
                return [json.loads(raw) for (raw,) in cur.fetchall()]

    def latest_turn_span_rows(self, since, until):
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    '''SELECT trace, sample FROM latency_turn_spans
                       WHERE start >= %s AND start <= %s
                       ORDER BY start DESC, trace ASC, span ASC''',
                    (since, until),
                )
                roots = cur.fetchall()
                trace = next((t for t, raw in roots if json.loads(raw)['metric'] == 'turn.send'), None)
                if trace is None:
                    return []
                cur.execute('SELECT sample FROM latency_turn_spans WHERE trace = %s', (trace,))
                return [json.loads(raw) for (raw,) in cur.fetchall()]
