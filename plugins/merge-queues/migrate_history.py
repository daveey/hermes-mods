"""Explicit B4 history backfill. Default: rolled-back dry run; never edits SQLite.

Run on the store host after the CP schema deploy, before enabling the new writer.
Use --commit for the identical idempotent insertion transaction, then --verify
for a read-only parity check. Source snapshot keys must all exist at destination;
extra destination keys are reported (a live collector can append new minutes).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

try:
    from .pg_bridge import CPConnection, TABLES, aurora_config
except ImportError:
    from pg_bridge import CPConnection, TABLES, aurora_config

KEYS = {'snapshots': ('minute', 'repo'), 'latest': ('id',), 'merged': ('repo', 'number'),
        'queue_seen': ('repo', 'number'), 'jobs': ('repo', 'job_id'), 'meta': ('key',)}


def transfer(source, target, *, commit=False, verify=False):
    report = {}
    source.execute('BEGIN')  # all tables from one consistent read-only snapshot
    try:
        with target as dest:
            for table in TABLES:
                columns = [r[1] for r in source.execute(f'PRAGMA table_info({table})')]
                if not columns:
                    raise RuntimeError(f'missing source table: {table}')
                if not verify:
                    insert = f'INSERT INTO {table} ({", ".join(columns)}) VALUES ({", ".join("?" for _ in columns)}) ON CONFLICT DO NOTHING'
                    rows = source.execute(f'SELECT * FROM {table}')
                    while batch := rows.fetchmany(200):
                        dest.executemany(insert, batch)
                keys = ', '.join(KEYS[table])
                local = set(source.execute(f'SELECT {keys} FROM {table}').fetchall())
                remote = set(dest.execute(f'SELECT {keys} FROM {table}').fetchall())
                report[table] = {'sqlite_count': len(local), 'postgres_count': len(remote),
                                 'missing_keys': len(local - remote), 'extra_keys': len(remote - local)}
                if local - remote:
                    raise RuntimeError(f'{table}: {len(local - remote)} missing keys')
            if not commit:
                dest.rollback()
        return report
    finally:
        source.rollback()


def _ro_connect(path):
    """Read an existing WAL database even when SQLite needs to recreate sidecars."""
    uri = Path(path).resolve().as_uri()
    conn = None
    try:
        conn = sqlite3.connect(uri + '?mode=ro', uri=True)
        conn.execute('SELECT 1 FROM sqlite_master LIMIT 1')
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        conn = sqlite3.connect(uri + '?mode=rw', uri=True)  # never create a missing file
    try:
        conn.execute('PRAGMA query_only=ON')
        return conn
    except Exception:
        conn.close()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--commit', action='store_true')
    mode.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    cfg = aurora_config(args.sqlite)
    if cfg is None:
        parser.error('source must be the live history path with Aurora primary configured')
    with closing(_ro_connect(args.sqlite)) as source:
        report = transfer(source, CPConnection(*cfg, read_only=args.verify), commit=args.commit, verify=args.verify)
    print(json.dumps({'mode': 'verify' if args.verify else 'commit' if args.commit else 'dry-run-rolled-back',
                      'tables': report}, indent=2))


if __name__ == '__main__':
    main()
