"""Idempotent SQLite -> PostgreSQL migration for plugins/latency series.sqlite.

Uses PostgreSQL COPY into temporary staging tables followed by
``INSERT ... ON CONFLICT DO NOTHING``, so 200k+ historical rows migrate in a
few seconds and can be re-run safely at any time.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parent


def _load_pkg():
    import importlib.util
    name = 'hermes_latency_migrate'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / '__init__.py', submodule_search_locations=[str(ROOT)]
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def migrate(sqlite_path: Path, dsn: str, *, now: float | None = None) -> dict[str, dict[str, int]]:
    pkg = _load_pkg()
    import importlib
    pg_mod = importlib.import_module(pkg.__name__ + '.pg_store')
    store_mod = importlib.import_module(pkg.__name__ + '.store')

    now = time.time() if now is None else float(now)
    min_cutoff = math.floor((now - store_mod.MIN_RETENTION_SECONDS) / 60) * 60
    pg = pg_mod.PgStore(dsn)
    sqlite_path = Path(sqlite_path)
    sdb = sqlite3.connect(sqlite_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    sdb.execute('PRAGMA query_only=ON')

    existing_tables = {
        r[0] for r in sdb.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }

    specs = [
        ('identities', 'latency_identities', ('id', 'start'), None, None),
        ('hist', 'latency_hist', ('metric', 'host', 'hour', 'bucket', 'n'), None, None),
        ('hist_min', 'latency_hist_min', ('metric', 'host', 'minute', 'bucket', 'n'), 'minute >= ?', (min_cutoff,)),
        ('slow', 'latency_slow', ('id', 'metric', 'day', 'start', 'dur', 'sample'), None, None),
        ('cursors', 'latency_cursors', ('source', 'value'), None, None),
        ('metadata', 'latency_metadata', ('key', 'value'), None, None),
        ('contributions', 'latency_contributions', ('id', 'metric', 'host', 'start', 'dur', 'sample'), None, None),
        ('turn_spans', 'latency_turn_spans', ('trace', 'span', 'start', 'sample'), None, None),
    ]

    summary: dict[str, dict[str, int]] = {}
    try:
        with pg._connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', (pg_mod._RECONCILE_LOCK_KEY,))
                # Offline COPY / staging INSERT can legitimately exceed the
                # online 2s query budget. Keep lock waits bounded, and scope
                # this bulk budget to this transaction (commit or rollback).
                cur.execute("SET LOCAL statement_timeout = '5min'")
                for src_table, dst_table, cols, where_sql, params in specs:
                    if src_table not in existing_tables:
                        summary[dst_table] = {'source': 0, 'inserted': 0, 'pg_total': 0}
                        continue
                    col_list = ', '.join(cols)
                    select_sql = f'SELECT {col_list} FROM {src_table}'
                    if where_sql:
                        select_sql += f' WHERE {where_sql}'
                    rows = sdb.execute(select_sql, params or ()).fetchall()
                    cur.execute(f'CREATE TEMP TABLE _stage_{src_table} (LIKE {dst_table}) ON COMMIT DROP')
                    if rows:
                        with cur.copy(f'COPY _stage_{src_table} ({col_list}) FROM STDIN') as copy:
                            for row in rows:
                                copy.write_row(row)
                        cur.execute(
                            f'INSERT INTO {dst_table} ({col_list}) SELECT {col_list} FROM _stage_{src_table} ON CONFLICT DO NOTHING'
                        )
                        inserted = cur.rowcount
                    else:
                        inserted = 0
                    cur.execute(f'SELECT COUNT(*) FROM {dst_table}')
                    pg_total = int(cur.fetchone()[0])
                    summary[dst_table] = {'source': len(rows), 'inserted': inserted, 'pg_total': pg_total}
                # Constructor's empty-target marker must not hide an older
                # source's incomplete minute coverage. Missing legacy metadata
                # is unknown coverage, never an invented complete history.
                marker = now
                if 'metadata' in existing_tables:
                    row = sdb.execute("SELECT value FROM metadata WHERE key='hist_min_since'").fetchone()
                    if row:
                        marker = max(0, float(json.loads(row[0])))
                cur.execute("SELECT value FROM latency_metadata WHERE key='hist_min_since'")
                row = cur.fetchone()
                marker = max(marker, float(json.loads(row[0])) if row else 0)
                cur.execute('INSERT INTO latency_metadata (key,value) VALUES (%s,%s) '
                            'ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value',
                            ('hist_min_since', json.dumps(marker)))
    finally:
        sdb.close()
        pg.close()
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description='Migrate plugins/latency series.sqlite into PostgreSQL.')
    parser.add_argument('--sqlite', required=True, help='Path to series.sqlite')
    parser.add_argument('--dsn', default=None, help='Postgres DSN (defaults to resolve_pg_dsn)')
    parser.add_argument('--home', default=None, help='Hermes home directory (for aurora-cp.env lookup)')
    args = parser.parse_args(argv)

    pkg = _load_pkg()
    import importlib
    store_mod = importlib.import_module(pkg.__name__ + '.store')
    dsn = args.dsn or store_mod.resolve_pg_dsn(args.home or os.environ.get('HERMES_HOME'))
    if not dsn:
        raise SystemExit('No Postgres DSN found (--dsn or HERMES_AURORA_DATABASE_URL / aurora-cp.env)')
    t0 = time.monotonic()
    summary = migrate(Path(args.sqlite), dsn)
    elapsed = time.monotonic() - t0
    print(f'Migrated {args.sqlite} -> Postgres in {elapsed:.2f}s:')
    for table, counts in summary.items():
        print(f"  {table:24s} source={counts['source']:6d} inserted={counts['inserted']:6d} pg_total={counts['pg_total']:6d}")


if __name__ == '__main__':
    main()
