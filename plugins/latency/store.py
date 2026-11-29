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
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

RETENTION_SECONDS = 90 * 86400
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
                CREATE TABLE IF NOT EXISTS slow(id TEXT PRIMARY KEY, metric TEXT, day INTEGER,
                    start REAL, dur REAL, sample TEXT);
                CREATE INDEX IF NOT EXISTS slow_group ON slow(metric,day,dur);
                CREATE TABLE IF NOT EXISTS cursors(source TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS contributions(id TEXT PRIMARY KEY,
                    metric TEXT, host TEXT, start REAL, dur REAL, sample TEXT);
                CREATE INDEX IF NOT EXISTS contributions_day ON contributions(metric,start,dur);
            ''')

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, samples, source=None, cursor=None):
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
                hour = math.floor(sample['start'] / 3600) * 3600
                day = math.floor(sample['start'] / 86400) * 86400
                db.execute('''INSERT INTO hist VALUES (?,?,?,?,1)
                    ON CONFLICT(metric,host,hour,bucket) DO UPDATE SET n=n+1''',
                           (sample['metric'], sample['host'], hour, _bucket(sample['dur_ms'])))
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

    def reconcile(self, samples, metrics, source, cursor, observed_ids):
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
        changed, groups = 0, set()
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS contributions(id TEXT PRIMARY KEY,
                metric TEXT, host TEXT, start REAL, dur REAL, sample TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS contributions_day ON contributions(metric,start,dur)')
            for metric in metrics:
                marker = 'event-semantics-v2:' + metric
                if db.execute('SELECT 1 FROM metadata WHERE key=?', (marker,)).fetchone() is None:
                    for table in ('hist', 'slow', 'contributions'):
                        db.execute(f'DELETE FROM {table} WHERE metric=?', (metric,))
                    db.execute('INSERT INTO metadata VALUES (?,?)', (marker, 'true'))
            def adjust(s, delta):
                hour = math.floor(s['start']/3600)*3600
                key = (s['metric'], s['host'], hour, _bucket(s['dur_ms']))
                if delta < 0:
                    db.execute('UPDATE hist SET n=n-1 WHERE metric=? AND host=? AND hour=? AND bucket=?', key)
                    db.execute('DELETE FROM hist WHERE metric=? AND host=? AND hour=? AND bucket=? AND n=0', key)
                else:
                    db.execute('''INSERT INTO hist VALUES (?,?,?,?,1)
                        ON CONFLICT(metric,host,hour,bucket) DO UPDATE SET n=n+1''', key)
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
            for metric in metrics:
                expected = defaultdict(int)
                days = set()
                for host, start, dur in db.execute(
                        'SELECT host,start,dur FROM contributions WHERE metric=?', (metric,)):
                    expected[(host,math.floor(start/3600)*3600,_bucket(dur))] += 1
                    days.add(math.floor(start/86400)*86400)
                actual = {(host,hour,bucket):n for host,hour,bucket,n in db.execute(
                    'SELECT host,hour,bucket,n FROM hist WHERE metric=?', (metric,))}
                if actual != expected:
                    days.update(row[0] for row in db.execute('SELECT DISTINCT day FROM slow WHERE metric=?', (metric,)))
                    db.execute('DELETE FROM hist WHERE metric=?', (metric,))
                    db.executemany('INSERT INTO hist VALUES (?,?,?,?,?)',
                                   [(metric,host,hour,bucket,n) for (host,hour,bucket),n in expected.items()])
                    groups.update((metric,day) for day in days)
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
        cutoff = _number(now, 'now') - RETENTION_SECONDS
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            for table, field in (('identities', 'start'), ('slow', 'start'), ('contributions', 'start')):
                db.execute(f'DELETE FROM {table} WHERE {field} < ?', (cutoff,))
            # Keep the boundary hour: it can contain observations newer than cutoff.
            db.execute('DELETE FROM hist WHERE hour + 3600 <= ?', (cutoff,))

    def components(self, parent, since, until):
        """Per-turn parts of `parent` (metrics named `parent~part`) for [since, until).

        Returns model, tools, then individual tools by total time, each with
        n, p50, p90 and its share of the summed parent time (bucket upper
        edges, so shares carry the same 0.5% bound as quantiles).
        """
        since, until = _number(since, 'since'), _number(until, 'until')
        lower = math.floor(since / 3600) * 3600
        with self._connection() as db:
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
        lower = math.floor(since / 3600) * 3600
        with self._connection() as db:
            # sqlite3_step drops/reacquires the GIL for every returned row.
            # Under CPU contention thousands of histogram rows can therefore
            # take seconds despite milliseconds of reader CPU. Materialize the
            # same triples inside SQLite and cross into Python once; json.loads
            # preserves integer counts (including those above 2**53) exactly.
            encoded = db.execute('''SELECT json_group_array(json_array(hour,bucket,n))
                FROM hist WHERE metric=? AND hour>=? AND hour<?''',
                (metric, lower, until if until > since else lower)).fetchone()[0]
            rows = json.loads(encoded)
            slow = db.execute('''SELECT sample FROM slow WHERE metric=? AND start>=? AND start<?
                ORDER BY dur DESC,id LIMIT 20''', (metric, since, until)).fetchall()
        total, days, hours = defaultdict(int), defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
        for hour, bucket, n in rows:
            total[bucket] += n
            days[datetime.fromtimestamp(hour, zone).date().isoformat()][bucket] += n
            hours[hour][bucket] += n
        return {**_stats(total),
                'series': [{'day': day, **_stats(hist)} for day, hist in sorted(days.items())],
                'hours': [{'hour': hour, **_stats(hist)} for hour, hist in sorted(hours.items())],
                'slowest': [json.loads(row[0]) for row in slow]}
