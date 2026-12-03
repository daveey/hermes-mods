"""Backfill Slack workspace state through CP, preserving existing target keys.

Default is a real transaction rolled back after key/count verification. Run
again with --apply only after reviewing the dry-run report. Never modifies,
renames, or deletes the source SQLite database.
"""
from __future__ import annotations
import argparse
import importlib.util
import json
import sys
import sqlite3
from pathlib import Path

spec = importlib.util.spec_from_file_location('_slack_workspace_migration_bridge', Path(__file__).with_name('pg_bridge.py'))
bridge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge
spec.loader.exec_module(bridge)
TABLE_KEYS = {'eng_bot_turns': ('channel', 'thread'), 'eng_mbp_queue': ('id',), 'eng_replies': ('channel', 'reply_to'), 'eng_turn_failures': ('engagement',), 'engagements': ('id',), 'events': ('id',), 'kv': ('key',), 'messages': ('channel', 'ts'), 'names': ('id',), 'watermarks': ('key',)}


def source_connection(path):
    conn = None
    try:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        conn.execute('SELECT 1 FROM sqlite_master LIMIT 1')
        return conn
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        conn = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
        conn.execute('PRAGMA query_only=ON')
        return conn


def backfill(home, *, apply=False):
    home = Path(home).expanduser().resolve()
    source = home / 'slack-workspace' / 'observed.sqlite'
    # Existing helper handles missing WAL sidecars with mode=rw + query_only;
    # neither mode creates a missing source or permits application data writes.
    db = source_connection(source)
    remote = bridge.open_connection(home)
    if remote is None:
        db.close()
        raise RuntimeError('Aurora primary is not selected for this canonical home')
    report = {'apply': apply, 'namespace': remote.namespace, 'tables': {}}
    try:
        db.execute('BEGIN')
        remote.begin()
        source_tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing_tables = set(TABLE_KEYS) - source_tables
        if missing_tables:
            raise RuntimeError('missing source tables: ' + ', '.join(sorted(missing_tables)))
        # A snapshot is namespace-wide: an empty table within a nonempty
        # namespace is divergence, NOT permission to resurrect deleted rows.
        counts = {table: int(remote.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
                  for table in TABLE_KEYS}
        namespace_nonempty = any(counts.values())
        for table, keys in TABLE_KEYS.items():
            cols = [r[1] for r in db.execute(f'PRAGMA table_info({table})')]
            names = ','.join('"' + c + '"' for c in cols)
            key_sql = ','.join('"' + k + '"' for k in keys)
            ordering = key_sql
            rows = db.execute(f'SELECT {names} FROM {table} ORDER BY {ordering}').fetchall()
            source_keys = {tuple(r) for r in db.execute(f'SELECT {key_sql} FROM {table}')}
            before = counts[table]
            if namespace_nonempty:
                existing = [tuple(r) for r in remote.execute(f'SELECT {names} FROM {table} ORDER BY {ordering}')]
                if existing != [tuple(r) for r in rows]:
                    raise RuntimeError(f'{table}: nonempty target differs in content or ordering; stop cutover and reconcile the fenced source snapshot')
            sql = f'INSERT INTO {table} ({names}) VALUES ({",".join("?" for _ in cols)}) ON CONFLICT DO NOTHING'
            for offset in range(0, 0 if namespace_nonempty else len(rows), 500):
                remote.executemany(sql, rows[offset:offset+500])
            actual = [tuple(r) for r in remote.execute(f'SELECT {names} FROM {table} ORDER BY {ordering}')]
            if actual != [tuple(r) for r in rows]:
                raise RuntimeError(f'{table}: full-row/order parity failed; stop cutover')
            target_keys = {tuple(r) for r in remote.execute(f'SELECT {key_sql} FROM {table}')}
            after = int(remote.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
            missing = source_keys - target_keys
            report['tables'][table] = {'source': len(rows), 'before': before, 'after': after,
                                      'inserted': after-before, 'missing_keys': len(missing)}
            if missing or len(source_keys) != len(rows) or len(target_keys) != after:
                raise RuntimeError(f'{table}: key/count parity failed')
        if apply:
            remote.commit()
        else:
            remote.rollback()
        report['committed'] = apply
        # Read the exact namespace back after commit/rollback.
        for table, stats in report['tables'].items():
            count = int(remote.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
            stats['readback'] = count
            if not apply and count != stats['before']:
                raise RuntimeError(f'{table}: rollback readback changed (or concurrent writer)')
        return report
    finally:
        remote.close()
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(backfill(args.home, apply=args.apply), indent=2))
