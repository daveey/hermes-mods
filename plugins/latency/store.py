"""Bounded, replay-safe latency aggregation. All durations are milliseconds.

Positive values use logarithmic buckets with ratio 1.005 (upper-edge error
at most 0.5%); zero has its own bucket. Queries select whole UTC hours
intersecting [since, until), then label those hours in the requested timezone.
Only identities, mutable board/CI contributions and the slowest twenty events
per metric/UTC day retain minimal identifier data (never transcript bodies).
"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo

_AURORA_GUARD = None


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


def _aurora_guard():
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = _load_helper_vars(str(Path(__file__).resolve().parents[1] / 'aurora_cp.py'))
    return _AURORA_GUARD

RETENTION_SECONDS = 90 * 86400
MIN_RETENTION_SECONDS = 7200
_LOG_RATIO = math.log(1.005)
_ZERO = -1000000


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + ' must be a finite number')
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise ValueError(name + ' must be a finite number') from None
    if not math.isfinite(value):
        raise ValueError(name + ' must be a finite number')
    return value


def _sample(sample):
    if not isinstance(sample, dict):
        raise ValueError('sample must be an object')
    result = {key: sample.get(key) for key in ('id', 'metric', 'host', 'gateway')}
    for key, value in result.items():
        if not isinstance(value, str) or not value or len(value) > 1024:
            raise ValueError(key + ' must be a nonempty string')
    result['start'] = _number(sample.get('start'), 'start')
    result['dur_ms'] = _number(sample.get('dur_ms'), 'dur_ms')
    if result['dur_ms'] < 0:
        raise ValueError('dur_ms must be nonnegative')
    attrs = sample.get('attrs', {})
    if not isinstance(attrs, dict) or set(attrs) - {'session', 'card', 'pr', 'run', 'phase', 'profile', 'board'}:
        raise ValueError('unsupported attrs')
    if any(not isinstance(v, str) or len(v) > 256 for v in attrs.values()):
        raise ValueError('attrs must be short strings')
    result['attrs'] = dict(attrs)
    # Preserve only validated trace context on admitted spans. Collector samples
    # have no context and keep their existing identity/serialization unchanged.
    if 'trace_id' in sample:
        from . import otel
        result['trace_id'] = otel.identifier(sample['trace_id'], 32)
        result['span_id'] = otel.identifier(sample.get('span_id'), 16)
        for field in ('start_time_unix_nano', 'end_time_unix_nano'):
            result[field] = str(otel.nanos(sample.get(field)))
        if 'parent_span_id' in sample:
            result['parent_span_id'] = otel.identifier(sample['parent_span_id'], 16)
        result['service_name'] = sample.get('service_name', 'hermes-gateway')
    return result


def _bucket(value):
    if value == 0:
        return _ZERO
    bucket = math.ceil(math.log(value) / _LOG_RATIO)
    # log/exp roundoff near a boundary must never turn an upper edge into
    # an underestimate. Advancing a bucket still stays below 1% error.
    if _edge(bucket) < value:
        bucket += 1
    return bucket


def _edge(bucket):
    if bucket == _ZERO:
        return 0.0
    try:
        return math.exp(bucket * _LOG_RATIO)
    except OverflowError:
        return float.fromhex('0x1.fffffffffffffp+1023')


def _stats(hist):
    n = sum(hist.values())
    result = dict(n=n, p50=None, p90=None, p99=None)
    if n:
        ordered = sorted(hist.items())
        for label, percentile in (('p50', 50), ('p90', 90), ('p99', 99)):
            rank = (n * percentile + 99) // 100
            total = 0
            for bucket, count in ordered:
                total += count
                if total >= rank:
                    result[label] = _edge(bucket)
                    break
    return result


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute('PRAGMA journal_mode=WAL').fetchone()
            db.executescript('''
                CREATE TABLE IF NOT EXISTS identities(id TEXT PRIMARY KEY, start REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS identities_start ON identities(start);
                CREATE TABLE IF NOT EXISTS hist(metric TEXT, host TEXT, hour INTEGER,
                    bucket INTEGER, n INTEGER NOT NULL, PRIMARY KEY(metric,host,hour,bucket));
                CREATE INDEX IF NOT EXISTS hist_hour ON hist(hour);
                CREATE TABLE IF NOT EXISTS hist_min(metric TEXT, host TEXT, minute INTEGER,
                    bucket INTEGER, n INTEGER NOT NULL, PRIMARY KEY(metric,host,minute,bucket));
                CREATE INDEX IF NOT EXISTS hist_min_minute ON hist_min(minute);
                CREATE TABLE IF NOT EXISTS slow(id TEXT PRIMARY KEY, metric TEXT, day INTEGER,
                    start REAL, dur REAL, sample TEXT);
                CREATE INDEX IF NOT EXISTS slow_group ON slow(metric,day,dur);
                CREATE TABLE IF NOT EXISTS cursors(source TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS contributions(id TEXT PRIMARY KEY,
                    metric TEXT, host TEXT, start REAL, dur REAL, sample TEXT);
                CREATE INDEX IF NOT EXISTS contributions_day ON contributions(metric,start,dur);
            ''')
            # Historical ingest events only retain hourly buckets. Mark the
            # minute warm-up rather than presenting partial counts as complete.
            existed = db.execute('SELECT 1 FROM hist LIMIT 1').fetchone()
            db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)',
                       ('hist_min_since', json.dumps(time.time() if existed else 0)))

    @contextmanager
    def _connection(self, timeout=30):
        db = sqlite3.connect(str(self.path), timeout=timeout)
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, samples, source=None, cursor=None, accepted=None):
        samples = [_sample(s) for s in samples]
        encoded_cursor = json.dumps(cursor, allow_nan=False)
        inserted = 0
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            groups = set()
            for sample in samples:
                if not db.execute('INSERT OR IGNORE INTO identities VALUES (?,?)',
                                  (sample['id'], sample['start'])).rowcount:
                    continue
                inserted += 1
                if accepted is not None:
                    accepted.append(sample)
                hour = math.floor(sample['start'] / 3600) * 3600
                minute = math.floor(sample['start'] / 60) * 60
                day = math.floor(sample['start'] / 86400) * 86400
                bucket = _bucket(sample['dur_ms'])
                db.execute('''INSERT INTO hist VALUES (?,?,?,?,1)
                    ON CONFLICT(metric,host,hour,bucket) DO UPDATE SET n=n+1''',
                           (sample['metric'], sample['host'], hour, bucket))
                db.execute('''INSERT INTO hist_min VALUES (?,?,?,?,1)
                    ON CONFLICT(metric,host,minute,bucket) DO UPDATE SET n=n+1''',
                           (sample['metric'], sample['host'], minute, bucket))
                db.execute('INSERT INTO slow VALUES (?,?,?,?,?,?)',
                           (sample['id'], sample['metric'], day, sample['start'],
                            sample['dur_ms'], json.dumps(sample, allow_nan=False)))
                groups.add((sample['metric'], day))
            for metric, day in groups:
                db.execute('''DELETE FROM slow WHERE metric=? AND day=? AND id NOT IN
                    (SELECT id FROM slow WHERE metric=? AND day=? ORDER BY dur DESC,id LIMIT 20)''',
                           (metric, day, metric, day))
            if source is not None:
                db.execute('INSERT OR REPLACE INTO cursors VALUES (?,?)', (source, encoded_cursor))
        return inserted

    def reconcile(self, samples, metrics, source, cursor, observed_ids, now=None):
        """Replace mutable logical observations, atomically migrating legacy metrics.

        Unlike append-only spans, board completions and Actions reruns can change.
        Retain their minimal contributions so old buckets can be retracted and
        the true daily slowest twenty rebuilt. Never clear unrelated metrics.
        The collector singleton lock must cover source read through this commit.
        """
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
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS contributions(id TEXT PRIMARY KEY,
                metric TEXT, host TEXT, start REAL, dur REAL, sample TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS contributions_day ON contributions(metric,start,dur)')
            for metric in metrics:
                marker = 'event-semantics-v2:' + metric
                if db.execute('SELECT 1 FROM metadata WHERE key=?', (marker,)).fetchone() is None:
                    for table in ('hist', 'hist_min', 'slow', 'contributions'):
                        db.execute(f'DELETE FROM {table} WHERE metric=?', (metric,))
                    db.execute('INSERT INTO metadata VALUES (?,?)', (marker, 'true'))
            def adjust(s, delta):
                hour = math.floor(s['start']/3600)*3600
                b = _bucket(s['dur_ms'])
                key = (s['metric'], s['host'], hour, b)
                if delta < 0:
                    db.execute('UPDATE hist SET n=n-1 WHERE metric=? AND host=? AND hour=? AND bucket=?', key)
                    db.execute('DELETE FROM hist WHERE metric=? AND host=? AND hour=? AND bucket=? AND n=0', key)
                else:
                    db.execute('''INSERT INTO hist VALUES (?,?,?,?,1)
                        ON CONFLICT(metric,host,hour,bucket) DO UPDATE SET n=n+1''', key)
                minute = math.floor(s['start']/60)*60
                if min_cutoff is None or minute >= min_cutoff:
                    mkey = (s['metric'], s['host'], minute, b)
                    if delta < 0:
                        db.execute('UPDATE hist_min SET n=n-1 WHERE metric=? AND host=? AND minute=? AND bucket=?', mkey)
                        db.execute('DELETE FROM hist_min WHERE metric=? AND host=? AND minute=? AND bucket=? AND n=0', mkey)
                    else:
                        db.execute('''INSERT INTO hist_min VALUES (?,?,?,?,1)
                            ON CONFLICT(metric,host,minute,bucket) DO UPDATE SET n=n+1''', mkey)
                groups.add((s['metric'], math.floor(s['start']/86400)*86400))
            for identity in observed_ids:
                old = db.execute('SELECT sample FROM contributions WHERE id=?', (identity,)).fetchone()
                old = json.loads(old[0]) if old else None
                new = incoming.get(identity)
                if old and old['metric'] not in metrics:
                    raise ValueError('identity belongs to another metric')
                if new:
                    # Fence pre-migration append-only collectors as well: the
                    # singleton lock serializes generations, but an old module
                    # can acquire it later and must not count these IDs again.
                    db.execute('''INSERT INTO identities VALUES (?,?)
                        ON CONFLICT(id) DO UPDATE SET start=excluded.start''',
                               (identity,new['start']))
                if old == new:
                    continue
                changed += 1
                if old:
                    adjust(old, -1)
                    db.execute('DELETE FROM contributions WHERE id=?', (identity,))
                if new:
                    adjust(new, 1)
                    db.execute('INSERT INTO contributions VALUES (?,?,?,?,?,?)',
                               (identity,new['metric'],new['host'],new['start'],new['dur_ms'],json.dumps(new,allow_nan=False)))
            # contributions are authoritative after migration. A stale module
            # can later win the process-shared lock and append new/attempt IDs
            # via legacy ingest. Heal ALL hours, including legacy-only hours and
            # unchanged replays, rather than leaving silent 90-day double counts.
            # Keep hist_min strictly bounded to the 2h retention window so
            # reconcile() and prune() agree and never thrash all-time rows.
            for metric in metrics:
                expected = defaultdict(int)
                expected_min = defaultdict(int)
                days = set()
                for host, start, dur in db.execute(
                        'SELECT host,start,dur FROM contributions WHERE metric=?', (metric,)):
                    b = _bucket(dur)
                    expected[(host,math.floor(start/3600)*3600,b)] += 1
                    minute = math.floor(start/60)*60
                    if min_cutoff is None or minute >= min_cutoff:
                        expected_min[(host,minute,b)] += 1
                    days.add(math.floor(start/86400)*86400)
                actual = {(host,hour,bucket):n for host,hour,bucket,n in db.execute(
                    'SELECT host,hour,bucket,n FROM hist WHERE metric=?', (metric,))}
                if actual != expected:
                    days.update(row[0] for row in db.execute('SELECT DISTINCT day FROM slow WHERE metric=?', (metric,)))
                    db.execute('DELETE FROM hist WHERE metric=?', (metric,))
                    db.executemany('INSERT INTO hist VALUES (?,?,?,?,?)',
                                   [(metric,host,hour,bucket,n) for (host,hour,bucket),n in expected.items()])
                    groups.update((metric,day) for day in days)
                if min_cutoff is not None:
                    db.execute('DELETE FROM hist_min WHERE metric=? AND minute<?', (metric, min_cutoff))
                actual_min = {(host,minute,bucket):n for host,minute,bucket,n in db.execute(
                    'SELECT host,minute,bucket,n FROM hist_min WHERE metric=?', (metric,))}
                if actual_min != expected_min:
                    db.execute('DELETE FROM hist_min WHERE metric=?', (metric,))
                    db.executemany('INSERT INTO hist_min VALUES (?,?,?,?,?)',
                                   [(metric,host,minute,bucket,n) for (host,minute,bucket),n in expected_min.items()])
            # Remove every old group before any refill: the same identity can
            # move between days, regardless of hash-dependent set iteration order.
            for metric, day in groups:
                db.execute('DELETE FROM slow WHERE metric=? AND day=?', (metric,day))
            for metric, day in groups:
                db.execute('''INSERT INTO slow SELECT id,metric,?,start,dur,sample FROM contributions
                    WHERE metric=? AND start>=? AND start<? ORDER BY dur DESC,id LIMIT 20''',
                           (day,metric,day,day+86400))
            db.execute('INSERT OR REPLACE INTO cursors VALUES (?,?)', (source,encoded))
        return changed

    def cursor(self, source):
        with self._connection() as db:
            row = db.execute('SELECT value FROM cursors WHERE source=?', (source,)).fetchone()
        return json.loads(row[0]) if row else None

    def meta_get(self, key, default=None):
        with self._connection() as db:
            row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def meta_set(self, key, value):
        encoded = json.dumps(value, allow_nan=False)
        with self._connection() as db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, encoded))

    def prune(self, now):
        now_num = _number(now, 'now')
        cutoff = now_num - RETENTION_SECONDS
        min_cutoff = math.floor((now_num - MIN_RETENTION_SECONDS) / 60) * 60
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            for table, field in (('identities', 'start'), ('slow', 'start'), ('contributions', 'start')):
                db.execute(f'DELETE FROM {table} WHERE {field} < ?', (cutoff,))
            # Keep the boundary hour: it can contain observations newer than cutoff.
            db.execute('DELETE FROM hist WHERE hour + 3600 <= ?', (cutoff,))
            db.execute('DELETE FROM hist_min WHERE minute < ?', (min_cutoff,))

    def components(self, parent, since, until):
        """Per-turn parts of `parent` (metrics named `parent~part`) for [since, until).

        Returns model, tools, then individual tools by total time, each with
        n, p50, p90 and its share of the summed parent time (bucket upper
        edges, so shares carry the same 0.5% bound as quantiles).
        """
        since, until = _number(since, 'since'), _number(until, 'until')
        sub_hour = until - since <= 3600
        lower = math.floor(since / 3600) * 3600
        lower_min = math.floor(since / 60) * 60
        with self._connection() as db:
            encoded = '[]'
            if sub_hour:
                encoded = db.execute('''SELECT json_group_array(json_array(metric,bucket,n)) FROM
                    (SELECT metric,bucket,SUM(n) n FROM hist_min WHERE metric>? AND metric<? AND minute>=? AND minute<?
                     GROUP BY metric,bucket)''',
                    (parent + '~', parent + '\x7f', lower_min, until if until > since else lower_min)).fetchone()[0]
            if encoded == '[]':
                encoded = db.execute('''SELECT json_group_array(json_array(metric,bucket,n)) FROM
                    (SELECT metric,bucket,SUM(n) n FROM hist WHERE metric>? AND metric<? AND hour>=? AND hour<?
                     GROUP BY metric,bucket)''',
                    (parent + '~', parent + '\x7f', lower, until if until > since else lower)).fetchone()[0]
        hists = defaultdict(lambda: defaultdict(int))
        for metric, bucket, n in json.loads(encoded):
            hists[metric[len(parent) + 1:]][bucket] += n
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
        with self._connection() as db:
            # sqlite3_step drops/reacquires the GIL for every returned row.
            # Under CPU contention thousands of histogram rows can therefore
            # take seconds despite milliseconds of reader CPU. Materialize the
            # same triples inside SQLite and cross into Python once; json.loads
            # preserves integer counts (including those above 2**53) exactly.
            min_rows = []
            use_min = False
            if sub_hour:
                min_encoded = db.execute('''SELECT json_group_array(json_array(minute,bucket,n))
                    FROM hist_min WHERE metric=? AND minute>=? AND minute<?''',
                    (metric, lower_min, until if until > since else lower_min)).fetchone()[0]
                min_rows = json.loads(min_encoded)
                if min_rows:
                    use_min = True
                else:
                    oldest_min = db.execute('SELECT MIN(minute) FROM hist_min').fetchone()[0]
                    if oldest_min is not None and oldest_min <= lower_min:
                        use_min = True
            encoded = db.execute('''SELECT json_group_array(json_array(hour,bucket,n))
                FROM hist WHERE metric=? AND hour>=? AND hour<?''',
                (metric, lower, until if until > since else lower)).fetchone()[0]
            rows = json.loads(encoded)
            slow = db.execute('''SELECT sample FROM slow WHERE metric=? AND start>=? AND start<?
                ORDER BY dur DESC,id LIMIT 20''', (metric, since, until)).fetchall()
        total, days, hours, minutes = (
            defaultdict(int),
            defaultdict(lambda: defaultdict(int)),
            defaultdict(lambda: defaultdict(int)),
            defaultdict(lambda: defaultdict(int)),
        )
        if use_min:
            for minute, bucket, n in min_rows:
                hour = math.floor(minute / 3600) * 3600
                total[bucket] += n
                days[datetime.fromtimestamp(minute, zone).date().isoformat()][bucket] += n
                hours[hour][bucket] += n
                minutes[minute][bucket] += n
        else:
            for hour, bucket, n in rows:
                total[bucket] += n
                days[datetime.fromtimestamp(hour, zone).date().isoformat()][bucket] += n
                hours[hour][bucket] += n
        result = {**_stats(total),
                  'series': [{'day': day, **_stats(hist)} for day, hist in sorted(days.items())],
                  'hours': [{'hour': hour, **_stats(hist)} for hour, hist in sorted(hours.items())],
                  'slowest': [json.loads(row[0]) for row in slow]}
        if sub_hour:
            result['minutes'] = [{'minute': minute, **_stats(hist)} for minute, hist in sorted(minutes.items())]
            coverage = self.meta_get('hist_min_since') or 0
            result['minute_coverage'] = {'since': coverage, 'complete': lower_min >= coverage}
        return result

    def hist_rows_since(self, since_hour_end, until):
        with self._connection() as db:
            return db.execute(
                'SELECT metric,host,hour,bucket,n FROM hist WHERE hour+3600>? AND hour<?',
                (since_hour_end, until),
            ).fetchall()

    def ingest_turn_spans(self, admitted, now, retention, max_traces, accepted=None):
        inserted = 0
        with self._connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS turn_spans '
                       '(trace TEXT, span TEXT, start REAL, sample TEXT, PRIMARY KEY(trace,span,sample))')
            for row in admitted:
                added = db.execute('INSERT OR IGNORE INTO turn_spans VALUES (?,?,?,?)',
                                   (row['trace_id'], row['span_id'], row['start'], json.dumps(row, sort_keys=True))).rowcount
                inserted += added
                if added and accepted is not None:
                    accepted.append(row)
            db.execute('DELETE FROM turn_spans WHERE start<?', (now - retention,))
            db.execute('DELETE FROM turn_spans WHERE trace NOT IN '
                       '(SELECT trace FROM turn_spans GROUP BY trace ORDER BY MAX(start) DESC,trace LIMIT ?)', (max_traces,))
            db.execute('DELETE FROM turn_spans WHERE rowid NOT IN '
                       '(SELECT rowid FROM turn_spans ORDER BY start DESC,rowid DESC LIMIT ?)', (max_traces * 10,))
        return inserted

    def canonical_export_snapshot(self, until, now):
        from . import canonical
        db = sqlite3.connect(str(self.path), timeout=0.25)
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT value FROM metadata WHERE key=?', (canonical.METADATA_NAME,)).fetchone()
                coverage = db.execute("SELECT value FROM metadata WHERE key='hist_min_since'").fetchone()
                hist = self._export_budget(db)
                rows = db.execute('SELECT metric,host,bucket,SUM(n) FROM hist_min WHERE minute>=? AND minute<? '
                                  'GROUP BY metric,host,bucket', (until - canonical.WINDOW_SECONDS, until)).fetchall()
                raw, snapshot = canonical.update(row[0] if row else None, rows,
                    json.loads(coverage[0]) if coverage else 0, until, now, 1600 - hist)
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (canonical.METADATA_NAME, raw))
            return snapshot
        finally:
            db.close()

    @staticmethod
    def _export_budget(db, canonical=False):
        from . import canonical as ledger_window, histogram
        key = ledger_window.METADATA_NAME if canonical else histogram.METADATA_NAME
        row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        if not row:
            return 0
        state = json.loads(row[0])
        return 3 + len(state['admitted']) + 3 * len(state['metrics']) if canonical else state['physical']

    def observe_export_histograms(self, observations):
        """Persist bounded shared counters before returning an immutable snapshot."""
        from . import histogram
        # Unlike ordinary ingestion this best-effort path must not wait 30s.
        db = sqlite3.connect(str(self.path), timeout=0.25)
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT value FROM metadata WHERE key=?', (histogram.METADATA_NAME,)).fetchone()
                raw, snapshot = histogram.update(row[0] if row else None, observations, 1600 - self._export_budget(db, canonical=True))
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (histogram.METADATA_NAME, raw))
            return snapshot
        finally:
            db.close()

    @staticmethod
    def _prune_export_claims(db):
        # The host-wide counter DB has no ordinary Ledger sampler/prune owner.
        # Keep replay retention at the same 90d as Ledger identities.
        db.execute("DELETE FROM identities WHERE start<? AND (id GLOB 'otlp.sample:*' OR id GLOB 'otlp.turn-stage:*')",
                   (time.time() - RETENTION_SECONDS,))

    def claim_export_samples(self, samples):
        claimed = []
        with self._connection(timeout=0.25) as db:
            self._prune_export_claims(db)
            for sample in samples:
                if db.execute('INSERT OR IGNORE INTO identities VALUES (?,?)',
                    ('otlp.sample:' + sample['id'], sample['start'])).rowcount:
                    claimed.append(sample)
        return claimed

    def claim_turn_observations(self, observations):
        """Persist replay claims separately from the bounded turn projection."""
        claimed = []
        with self._connection(timeout=0.25) as db:
            self._prune_export_claims(db)
            for trace, stage, host, seconds, start in observations:
                identity = 'otlp.turn-stage:' + trace + ':' + stage
                if db.execute('INSERT OR IGNORE INTO identities VALUES (?,?)', (identity, start)).rowcount:
                    claimed.append((stage, host, seconds))
        return claimed

    def turn_rows(self, traces):
        """Retained rows of the named traces (used to find newly measurable stages)."""
        traces = sorted(set(traces))
        if not traces:
            return []
        with self._connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_spans'").fetchone():
                return []
            marks = ','.join('?' * len(traces))
            return [json.loads(raw) for (raw,) in db.execute(
                f'SELECT sample FROM turn_spans WHERE trace IN ({marks})', traces)]

    def latest_turn_span_rows(self, since, until):
        with self._connection() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_spans'").fetchone()
            if not exists:
                return []
            roots = db.execute('SELECT trace,sample FROM turn_spans WHERE start>=? AND start<=? '
                               'ORDER BY start DESC,trace,span', (since, until))
            trace = next((t for t, raw in roots if json.loads(raw)['metric'] == 'turn.send'), None)
            if trace is None:
                return []
            return [json.loads(raw) for (raw,) in db.execute('SELECT sample FROM turn_spans WHERE trace=?', (trace,))]


_PG_CACHE_LOCK = threading.Lock()
_PG_STORES = {}
_PG_FAILURES = {}
PG_RETRY_SECONDS = 60


class StoreUnavailable(RuntimeError):
    def __init__(self, *, reason=None):
        super().__init__('latency PostgreSQL unavailable')
        self.reason = reason
_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})


def _read_env_file(path):
    values = {}
    try:
        text = Path(path).read_text(encoding='utf-8')
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].strip()
        if '=' not in line:
            continue
        k, v = line.split('=', 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and v:
            values[k] = v
    return values


def resolve_pg_dsn(root=None):
    """Resolve PostgreSQL DSN for latency storage (env first, then root/aurora-cp.env)."""
    guard = _aurora_guard()
    pytest_blocked = guard['pytest_live_aurora_blocked']()
    for key in ('HERMES_LATENCY_DATABASE_URL', 'HERMES_AURORA_DATABASE_URL'):
        val = (os.environ.get(key) or '').strip()
        if val:
            if not val.startswith(('postgres://', 'postgresql://')):
                raise StoreUnavailable()
            if pytest_blocked and guard['is_live_postgres_dsn'](val):
                return None
            return val
    if root is not None:
        allow_env = (
            guard['env_files_allowed_under_pytest'](root, filenames=('aurora-cp.env',))
            if pytest_blocked
            else True
        )
        env_vals = _read_env_file(Path(root) / 'aurora-cp.env') if allow_env else {}
        for key in ('HERMES_LATENCY_DATABASE_URL', 'HERMES_AURORA_DATABASE_URL'):
            val = (env_vals.get(key) or '').strip()
            if val:
                if not val.startswith(('postgres://', 'postgresql://')):
                    raise StoreUnavailable()
                if pytest_blocked and guard['is_live_postgres_dsn'](val):
                    return None
                return val
    if os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in _TRUTHY:
        if pytest_blocked:
            return None
        return 'postgresql://127.0.0.1:5432/hermes_local'
    return None


def open_store(root):
    """Return PgStore when Postgres/Aurora is configured (zero SQLite), else SQLite Store."""
    root = Path(root)
    dsn = resolve_pg_dsn(root)
    if dsn:
        # Single-flight construction. Contending dashboard callers fail promptly;
        # they must not queue behind repeated network connection attempts.
        if not _PG_CACHE_LOCK.acquire(timeout=0.1):
            raise StoreUnavailable()
        try:
            cached = _PG_STORES.get(dsn)
            if cached is not None and not getattr(cached, '_closed', False):
                return cached
            failure = _PG_FAILURES.get(dsn)
            deadline = failure[0] if isinstance(failure, tuple) else (failure or 0)
            if time.monotonic() < deadline:
                reason = failure[1] if isinstance(failure, tuple) else None
                raise StoreUnavailable(reason=reason)
            try:
                from .pg_store import PgStore
                pg = PgStore(dsn, connect_timeout=2)
            except Exception as exc:
                reason = 'missing_driver' if isinstance(exc, ImportError) else None
                _PG_FAILURES[dsn] = (time.monotonic() + PG_RETRY_SECONDS, reason)
                raise StoreUnavailable(reason=reason) from None
            _PG_FAILURES.pop(dsn, None)
            _PG_STORES[dsn] = pg
            return pg
        finally:
            _PG_CACHE_LOCK.release()
    return Store(root / 'cache/latency/series.sqlite')
