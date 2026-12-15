"""Bounded history: minute snapshots, merged PRs and completed job timings, pruned to 7 days.

Range views (6h / 24h / 7d) read only the store: they never cost a GitHub call. The latest full collector snapshot is
kept too, so any process on the Hermes root (not only the collecting one) can serve GET /v1/status.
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
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

try:
    from .pg_bridge import CPConnection, aurora_config
except ImportError:  # standalone plugin imports
    from pg_bridge import CPConnection, aurora_config

RETENTION_S = 7 * 86400
SEEN_RETENTION_S = 14 * 86400
RANGES = {'6h': 6 * 3600, '24h': 86400, '7d': 7 * 86400}
MAX_GROUPS = 8
_TRAIN_PR_COUNT_RE = re.compile(r'\b(\d+)\s+PRs?\b', re.IGNORECASE)


def _train_pr_count(title: Optional[str]) -> int:
    """Count constituent PRs represented by a merged train PR title (e.g. 'merge train abc: 3 PRs')."""
    if title:
        m = _TRAIN_PR_COUNT_RE.search(title)
        if m:
            n = int(m.group(1))
            if n > 0:
                return n
    return 1

SCHEMA = '''
CREATE TABLE IF NOT EXISTS snapshots (minute INTEGER NOT NULL, repo TEXT NOT NULL, depth INTEGER NOT NULL,
  oldest_wait_s INTEGER, main_ok INTEGER, runner_queued INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (minute, repo));
CREATE TABLE IF NOT EXISTS latest (id INTEGER PRIMARY KEY CHECK (id = 1), at REAL NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS merged (repo TEXT NOT NULL, number INTEGER NOT NULL, created_at REAL, merged_at REAL NOT NULL,
  title TEXT, train INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (repo, number));
CREATE INDEX IF NOT EXISTS merged_at ON merged (merged_at);
CREATE TABLE IF NOT EXISTS queue_seen (repo TEXT NOT NULL, number INTEGER NOT NULL, enqueued_at REAL NOT NULL,
  PRIMARY KEY (repo, number));
CREATE TABLE IF NOT EXISTS jobs (repo TEXT NOT NULL, job_id INTEGER NOT NULL, run_id INTEGER, workflow TEXT, name TEXT,
  pool TEXT, queue_s INTEGER, run_s INTEGER, conclusion TEXT, completed_at REAL NOT NULL, PRIMARY KEY (repo, job_id));
CREATE INDEX IF NOT EXISTS jobs_at ON jobs (completed_at);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
'''


def pct(values: List[float], q: float) -> Optional[int]:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return int(round(v[lo] + (v[hi] - v[lo]) * (k - lo)))


class Store:
    def __init__(self, path: Path, clock=time.time, *, connection_factory=None):
        self.path, self.clock = Path(path), clock
        # Explicit dependency injection for isolated tests; production has no local backend.
        self._connection_factory = connection_factory
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        cfg = aurora_config(self.path)
        if cfg is not None:
            return CPConnection(*cfg)
        if self._connection_factory is not None:
            return self._connection_factory(self.path)
        raise storage.OperationalError('merge-queues Aurora configuration required; SQLite runtime backend removed')

    # -- writes ----------------------------------------------------------------------------------------------
    def record(self, snap: Dict) -> None:
        """One collector snapshot: latest body, the minute's per-repo depth, merged PRs, queue entries, done jobs."""
        now = snap.get('generated_at') or self.clock()
        minute = int(now // 60) * 60
        body = {k: v for k, v in snap.items() if k not in ('merged', 'jobs_done')}
        with self._lock, self._conn() as c:
            c.execute('INSERT OR REPLACE INTO latest (id, at, body) VALUES (1, ?, ?)', (now, json.dumps(body)))
            for r in snap.get('repos') or []:
                mh = r.get('main_health') or {}
                c.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?, ?)',
                          (minute, r['repo'], int(r.get('depth') or 0), r.get('oldest_wait_s'),
                           None if not mh else int(mh.get('state') == 'success'),
                           sum(int(w.get('queued') or 0) for w in (r.get('runner_wait') or {}).values())))
                for e in r.get('entries') or []:
                    enqueued_at = e.get('enqueued_at')
                    if e.get('number'):
                        if enqueued_at is not None:
                            c.execute('INSERT OR REPLACE INTO queue_seen VALUES (?, ?, ?)',
                                      (r['repo'], int(e['number']), enqueued_at))
                        else:
                            c.execute('INSERT OR IGNORE INTO queue_seen VALUES (?, ?, ?)',
                                      (r['repo'], int(e['number']), now))
                    for n in e.get('candidates') or []:
                        c.execute('INSERT OR IGNORE INTO queue_seen VALUES (?, ?, ?)',
                                  (r['repo'], int(n), enqueued_at or now))
            for m in snap.get('merged') or []:
                if m.get('number') is None or not m.get('merged_at'):
                    continue
                c.execute('INSERT OR REPLACE INTO merged VALUES (?, ?, ?, ?, ?, ?)',
                          (m['repo'], int(m['number']), m.get('created_at'), m['merged_at'], m.get('title'),
                           int(bool(m.get('train')))))
            for j in snap.get('jobs_done') or []:
                if j.get('job_id') is None:
                    continue
                c.execute('INSERT OR REPLACE INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                          (j['repo'], int(j['job_id']), j.get('run_id'), j.get('workflow'), j.get('name'), j.get('pool'),
                           j.get('queue_s'), j.get('run_s'), j.get('conclusion'), j.get('completed_at') or now))
        self.prune(now)

    def prune(self, now: Optional[float] = None) -> None:
        now = now or self.clock()
        cut = now - RETENTION_S
        with self._lock, self._conn() as c:
            c.execute('DELETE FROM snapshots WHERE minute < ?', (cut,))
            c.execute('DELETE FROM merged WHERE merged_at < ?', (cut,))
            c.execute('DELETE FROM jobs WHERE completed_at < ?', (cut,))
            c.execute('DELETE FROM queue_seen WHERE enqueued_at < ?', (now - SEEN_RETENTION_S,))

    def set_meta(self, key: str, value) -> None:
        with self._lock, self._conn() as c:
            c.execute('INSERT OR REPLACE INTO meta VALUES (?, ?)', (key, json.dumps(value)))

    def get_meta(self, key: str, default=None):
        with self._conn() as c:
            row = c.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def _throughput_query(range_s, now):
        return ('SELECT m.repo, m.merged_at, COALESCE(q.enqueued_at, m.created_at), m.title, m.train FROM merged m '
                'LEFT JOIN queue_seen q ON q.repo = m.repo AND q.number = m.number '
                'WHERE m.merged_at >= ?', (now - max(range_s, 86400),))

    @staticmethod
    def _jobs_query(range_s, now):
        return ('SELECT repo, workflow, name, pool, queue_s, run_s FROM jobs WHERE completed_at >= ?', (now - range_s,))

    @staticmethod
    def _peaks_query(range_s, now):
        return ('SELECT repo, MAX(depth), MAX(oldest_wait_s), CAST(AVG(depth) AS DOUBLE PRECISION), COUNT(*) FROM snapshots '
                'WHERE minute >= ? GROUP BY repo', (now - range_s,))

    def status_rows(self, range_s, now):
        queries = [('SELECT at, body FROM latest WHERE id = 1', ()),
                   self._throughput_query(range_s, now), self._jobs_query(range_s, now),
                   self._peaks_query(range_s, now), ('SELECT value FROM meta WHERE key = ?', ('last_error',))]
        with self._conn() as c:
            if isinstance(c, CPConnection):
                return c.read_batch([{'sql': sql, 'params': list(params)} for sql, params in queries])
            # Explicitly injected test backends share the same query/formatting path.
            return [c.execute(sql, params).fetchall() for sql, params in queries]

    # -- reads -----------------------------------------------------------------------------------------------
    def latest(self, *, rows=None) -> Optional[Dict]:
        if rows is None:
            with self._conn() as c:
                rows = c.execute('SELECT at, body FROM latest WHERE id = 1').fetchall()
        row = rows[0] if rows else None
        if not row:
            return None
        body = json.loads(row[1])
        body['generated_at'] = row[0]
        return body

    def throughput(self, repos: Iterable[str], range_s: int, now: Optional[float] = None, *,
                   train_repos: Optional[Iterable[str]] = None, rows=None) -> Dict[str, Dict]:
        """Per repo: merged in range / 6h / 24h, merges per hour, cycle median + p90 (queue entry, else creation, to merge)."""
        now = now or self.clock()
        repos = list(repos)
        train_repo_set = set(train_repos or ())
        out: Dict[str, Dict[str, Any]] = {r: dict(merged=0, merged_6h=0, merged_24h=0, merges_per_hour=0.0, cycle_median_s=None,
                       cycle_p90_s=None, cycle_n=0) for r in repos}
        if rows is None:
            with self._conn() as c:
                rows = c.execute(*self._throughput_query(range_s, now)).fetchall()
        non_train_by_repo: Dict[str, List[tuple]] = {r: [] for r in repos}
        train_by_repo: Dict[str, List[tuple]] = {r: [] for r in repos}
        for repo, merged_at, start, title, is_train in rows:
            if repo not in out:
                continue
            if is_train:
                train_by_repo[repo].append((merged_at, start, title))
            else:
                non_train_by_repo[repo].append((merged_at, start, title))
        cycles: Dict[str, List[float]] = {r: [] for r in repos}
        everything: List[float] = []
        for repo, o in out.items():
            non_train = non_train_by_repo[repo]
            train = train_by_repo[repo]
            if repo in train_repo_set:
                counted = [(m_at, st, 1) for m_at, st, _ in non_train] + [
                    (m_at, st, _train_pr_count(title)) for m_at, st, title in train
                ]
            elif non_train:
                counted = [(m_at, st, 1) for m_at, st, _ in non_train]
            else:
                counted = [(m_at, st, _train_pr_count(title)) for m_at, st, title in train]
            for merged_at, start, count in counted:
                age = now - merged_at
                if age <= 6 * 3600:
                    o['merged_6h'] += count
                if age <= 86400:
                    o['merged_24h'] += count
                if age <= range_s:
                    o['merged'] += count
                    if start and merged_at >= start:
                        cycles[repo].append(merged_at - start)
                        everything.append(merged_at - start)
            o['merges_per_hour'] = round(o['merged'] / (range_s / 3600), 2)
            o['cycle_median_s'], o['cycle_p90_s'] = pct(cycles[repo], .5), pct(cycles[repo], .9)
            o['cycle_n'] = len(cycles[repo])
        out['*'] = dict(merged=sum(o['merged'] for o in out.values()),
                        merged_6h=sum(o['merged_6h'] for o in out.values()),
                        merged_24h=sum(o['merged_24h'] for o in out.values()),
                        merges_per_hour=round(sum(o['merged'] for o in out.values()) / (range_s / 3600), 2),
                        cycle_median_s=pct(everything, .5), cycle_p90_s=pct(everything, .9), cycle_n=len(everything))
        return out

    def time_breakdown(self, repos: Iterable[str], range_s: int, now: Optional[float] = None, *, rows=None) -> Dict[str, Dict]:
        """Per repo: median/p90 run time by workflow/job, queue wait by runner pool, and queue's share of the total."""
        now = now or self.clock()
        repos = list(repos)
        if rows is None:
            with self._conn() as c:
                rows = c.execute(*self._jobs_query(range_s, now)).fetchall()
        groups: Dict[str, Dict] = {r: {} for r in repos}
        pools: Dict[str, Dict] = {r: {} for r in repos}
        totals = {r: [0, 0] for r in repos}
        for repo, wf, name, pool, q, run in rows:
            if repo not in groups:
                continue
            g = groups[repo].setdefault((wf or '', name or ''), dict(runs=[], queues=[], pools=set()))
            g['runs'].append(run)
            g['queues'].append(q)
            if pool:
                g['pools'].add(pool)
                pools[repo].setdefault(pool, []).append(q)
            totals[repo][0] += q or 0
            totals[repo][1] += run or 0
        out = {}
        for repo in repos:
            jobs = [dict(workflow=wf or None, job=name, n=len(g['runs']), median_run_s=pct(g['runs'], .5),
                         p90_run_s=pct(g['runs'], .9), median_queue_s=pct(g['queues'], .5),
                         pool=sorted(g['pools'])[0] if g['pools'] else None)
                    for (wf, name), g in groups[repo].items()]
            jobs.sort(key=lambda j: -(j['median_run_s'] or 0) - (j['median_queue_s'] or 0))
            q, run = totals[repo]
            out[repo] = dict(
                jobs=jobs[:MAX_GROUPS], job_groups=len(jobs),
                pools=sorted((dict(pool=p, n=len(v), median_queue_s=pct(v, .5), p90_queue_s=pct(v, .9))
                              for p, v in pools[repo].items()), key=lambda x: -(x['median_queue_s'] or 0)),
                queue_s=int(q), run_s=int(run), queue_share=round(q / (q + run), 3) if q + run else None)
        return out

    def peaks(self, repos: Iterable[str], range_s: int, now: Optional[float] = None, *, rows=None) -> Dict[str, Dict]:
        now = now or self.clock()
        if rows is None:
            with self._conn() as c:
                rows = c.execute(*self._peaks_query(range_s, now)).fetchall()
        got = {r[0]: dict(peak_depth=r[1], peak_wait_s=r[2], avg_depth=round(r[3] or 0, 2), samples=r[4]) for r in rows}
        return {r: got.get(r, dict(peak_depth=0, peak_wait_s=None, avg_depth=0, samples=0)) for r in repos}
