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
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("storage_errors.py")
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
import math
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location('_slack_workspace_migration_bridge', Path(__file__).with_name('pg_bridge.py'))
bridge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge
spec.loader.exec_module(bridge)
TABLE_KEYS = {'eng_bot_turns': ('channel', 'thread'), 'eng_mbp_queue': ('id',), 'eng_replies': ('channel', 'reply_to'), 'eng_turn_failures': ('engagement',), 'engagements': ('id',), 'events': ('id',), 'kv': ('key',), 'messages': ('channel', 'ts'), 'names': ('id',), 'watermarks': ('key',)}


def source_connection(path):
    raise storage.OperationalError("SQLite migration readers are retired; use an Aurora export")


def data_fence(path):
    """Main/WAL/journal identity, nanosecond mtime and size (SHM is reader churn)."""
    out = {}
    for suffix in ('', '-wal', '-journal'):
        candidate = Path(str(path) + suffix)
        try:
            st = candidate.stat()
            out[suffix or 'main'] = [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]
        except FileNotFoundError:
            out[suffix or 'main'] = None
    return out


def online_backfill(home, *, apply=False, quiet_seconds=2.0):
    """Additive online catch-up; mutable overlaps fail closed before any DML.

    Does not activate a writer. The deployer must atomically activate the reviewed
    caller and run this again, then verify no old writer remains. A quiet fence
    proves the copied interval only, not exclusion after this function returns.
    """
    if not math.isfinite(quiet_seconds) or quiet_seconds < 0:
        raise ValueError('quiet_seconds must be finite and nonnegative')
    home = Path(home).expanduser().resolve()
    source = home / 'slack-workspace' / 'observed.sqlite'
    # Capture pathname identity before retaining any SQLite inode or waiting for CP.
    before_fence = data_fence(source)
    db = source_connection(source)
    remote = None
    try:
        remote = bridge.open_connection(home)
        if remote is None:
            raise RuntimeError('Aurora primary is not selected for this canonical home')
        remote.begin()  # same namespace advisory lock as live read/check/write calls
        db.execute('BEGIN')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if data_fence(source) != before_fence:
            raise RuntimeError('source changed during connection/snapshot setup; retry online')
        if set(TABLE_KEYS) - tables:
            raise RuntimeError('missing source tables: ' + ', '.join(sorted(set(TABLE_KEYS) - tables)))
        plans = {}
        report = {'apply': apply, 'online': True, 'namespace': remote.namespace, 'tables': {}}
        # Preflight ALL tables before DML. An overlapping key with changed data
        # cannot be reconciled by DO NOTHING: report it, never silently skip it.
        for table, keys in TABLE_KEYS.items():
            cols = [r[1] for r in db.execute(f'PRAGMA table_info({table})')]
            names = ','.join('"' + c + '"' for c in cols)
            key_sql = ','.join('"' + k + '"' for k in keys)
            query = f'SELECT {names} FROM {table} ORDER BY {key_sql}'
            rows = [tuple(r) for r in db.execute(query)]
            existing = [tuple(r) for r in remote.execute(query)]
            indices = [cols.index(k) for k in keys]
            key = lambda row: tuple(row[i] for i in indices)
            wanted = {key(row): row for row in rows}
            found = {key(row): row for row in existing}
            if len(wanted) != len(rows) or len(found) != len(existing):
                raise RuntimeError(f'{table}: duplicate source or target keys')
            if found.keys() - wanted.keys():
                raise RuntimeError(f'{table}: target contains keys absent from source; stop catch-up')
            if any(wanted[k] != row for k, row in found.items()):
                raise RuntimeError(f'{table}: overlapping key differs; mutable conflict requires reconciliation')
            missing = [row for row in rows if key(row) not in found]
            plans[table] = (names, query, rows, missing)
            report['tables'][table] = {'source': len(rows), 'before': len(existing),
                                      'inserted': len(missing), 'missing_keys': 0}
        for table, (names, query, rows, missing) in plans.items():
            sql = f'INSERT INTO {table} ({names}) VALUES ({",".join("?" for _ in names.split(","))}) ON CONFLICT DO NOTHING'
            for offset in range(0, len(missing), 500):
                remote.executemany(sql, missing[offset:offset+500])
            actual = [tuple(r) for r in remote.execute(query)]
            if actual != rows:
                raise RuntimeError(f'{table}: full-row/key/count parity failed')
            report['tables'][table]['after'] = len(actual)
        if data_fence(source) != before_fence:
            raise RuntimeError('source changed during copy; transaction rolled back, retry online')
        time.sleep(quiet_seconds)
        if data_fence(source) != before_fence:
            raise RuntimeError('source changed during quiet window; transaction rolled back, retry online')
        report['data_fence'] = {'before': before_fence, 'after': data_fence(source),
                                'stable': True, 'quiet_seconds': quiet_seconds}
        if apply:
            remote.commit()
        else:
            remote.rollback()
        report['committed'] = apply
        for table, stats in report['tables'].items():
            stats['readback'] = int(remote.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
            if stats['readback'] != (stats['after'] if apply else stats['before']):
                raise RuntimeError(f'{table}: committed/rollback readback differs; inspect concurrent writers')
        return report
    except BaseException:
        if remote is not None:
            remote.rollback()
        raise
    finally:
        if remote is not None:
            remote.close()
        db.close()


def backfill(home, *, apply=False, online=False, quiet_seconds=2.0):
    if online:
        return online_backfill(home, apply=apply, quiet_seconds=quiet_seconds)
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
    parser.add_argument('--online', action='store_true', help='add missing keys with a main/WAL/journal quiet-window data fence')
    parser.add_argument('--quiet-seconds', type=float, default=2.0)
    args = parser.parse_args()
    print(json.dumps(backfill(args.home, apply=args.apply, online=args.online, quiet_seconds=args.quiet_seconds), indent=2))
