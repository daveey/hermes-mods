"""Backfill B5 auxiliary stores; dry-run rolls back the actual inserts by default.

Never moves or deletes SQLite. Run only after CP migration + deployment, then
repeat after writer cutover and verify 24 h inactivity before quarantine.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import sqlite_cp
else:
    import sqlite_cp

STORES = {
    'value': ('cache/throughput/value.sqlite', 'throughput_value', 'HERMES_AURORA_VALUE', {
        'value_items': ('item_id',), 'value_events': ('event_id',),
        'calibration_examples': ('item_id',), 'value_meta': ('key',)}),
    'selection': ('account_usage_selection.sqlite3', 'account_usage', 'HERMES_AURORA_ACCOUNT_USAGE', {
        'selection': ('profile', 'session', 'provider')}),
    'pacing': ('llm_pacing_history.sqlite', 'llm_pacing', 'HERMES_AURORA_ACCOUNT_USAGE', {
        'samples': ('rowid',), 'tokens': ('rowid',), 'events': ('rowid',),
        'machine_counters': ('provider', 'machine')}),
}


def _fingerprint(path):
    """Detect replacement or writes while copying, ignoring read-only atime changes."""
    try:
        before = path.stat()
        with path.open('rb') as fh:
            digest = hashlib.file_digest(fh, 'sha256').hexdigest()
        after = path.stat()
    except FileNotFoundError:
        return None
    signature = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if signature(before) != signature(after):
        raise RuntimeError('Source changed while snapshotting; retry during a quiet window')
    return signature(after), digest


@contextmanager
def frozen_source(path):
    """Open only an isolated DB + WAL copy, never the original with SQLite.

    Require a stable source over fingerprint/copy/revalidation; a concurrent
    write aborts before any destination transaction. WAL is copied, not ignored
    with immutable=1. SHM is rebuilt only in the private temporary directory.
    No writer is paused by this helper: retry busy sources during a quiet window.
    """
    path = Path(path).resolve(strict=True)
    sources = [path.with_name(path.name + suffix) for suffix in ('', '-wal', '-journal')]
    before = [_fingerprint(p) for p in sources]
    with tempfile.TemporaryDirectory(prefix='aux-sqlite-snapshot-') as directory:
        snapshot = Path(directory) / path.name
        for src, info in zip(sources, before):
            if info is not None:
                dest = Path(directory) / src.name
                shutil.copyfile(src, dest)
                if _fingerprint(dest)[1] != info[1]:
                    raise RuntimeError('Source changed while snapshotting; retry during a quiet window')
        if [_fingerprint(p) for p in sources] != before:
            raise RuntimeError('Source changed while snapshotting; retry during a quiet window')
        # Recovery/checkpoint/sidecars are allowed on this disposable copy only.
        with closing(sqlite3.connect(snapshot.as_uri() + '?mode=rw', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            yield db


def _value_catchup_guard(db, pg):
    """Never append legacy deltas to a divergent, already-authoritative CP item.

    INSERT DO NOTHING preserves individual keys, not causal item/event lineage.
    A legacy override between prefill and activation can otherwise add its delta
    to a newer CP override. Refuse that catch-up atomically; keep the original
    SQLite archive for reconciliation instead of reporting false parity.
    """
    events = db.execute('SELECT event_id,item_id FROM value_events').fetchall()
    existing_events = set()
    for i in range(0, len(events), 500):
        ids = [r[0] for r in events[i:i + 500]]
        existing_events.update(r[0] for r in pg.execute(
            'SELECT event_id FROM value_events WHERE event_id IN (' + ','.join('?' for _ in ids) + ')', ids))
    affected = sorted({item for event, item in events if event not in existing_events})
    columns = [r[1] for r in db.execute('PRAGMA table_info(value_items)')]
    if not columns or any(not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', c) for c in columns):
        raise ValueError('Invalid source value_items columns')
    fields = ','.join('"' + c + '"' for c in columns)
    for i in range(0, len(affected), 500):
        ids = affected[i:i + 500]
        query = 'SELECT ' + fields + ' FROM value_items WHERE item_id IN (' + ','.join('?' for _ in ids) + ')'
        pos = columns.index('item_id')
        local = {r[pos]: tuple(r) for r in db.execute(query, ids)}
        for row in pg.execute(query, ids):
            if local.get(row[pos]) != tuple(row):
                raise RuntimeError('Value catch-up conflict: new legacy events target a divergent CP item')


def migrate(path, store, pg, *, commit=False, source='default'):
    """Insert missing keys from one stable SQLite snapshot; return parity proof.

    pg must be the CP connection for STORES[store]'s schema. Existing Aurora
    rows always win; a retry does not overwrite a live update or duplicate a
    sample. Historical pacing rowids preserve duplicate readings and NULLs.
    """
    tables = STORES[store][3]
    reports = {}
    path = Path(path).resolve(strict=True)
    files = [path.with_name(path.name + suffix) for suffix in ('', '-wal', '-journal')]
    source_fence = [_fingerprint(p) for p in files]
    with frozen_source(path) as db:
        db.execute('BEGIN')
        pg.begin()
        try:
            if store == 'value':
                _value_catchup_guard(db, pg)
            for table, keys in tables.items():
                columns = [r[1] for r in db.execute(f'PRAGMA table_info({table})')]
                if not columns:
                    raise ValueError('Missing source table: ' + table)
                if any(not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', c) for c in columns):
                    raise ValueError('Invalid source column name')
                if store == 'pacing' and keys == ('rowid',):
                    columns = ['rowid'] + columns
                query = 'SELECT ' + ','.join('"' + c + '"' for c in columns) + ' FROM ' + table
                rows = db.execute(query).fetchall()
                local_keys = {tuple(r[columns.index(k)] for k in keys) for r in rows}
                if len(local_keys) != len(rows):
                    raise ValueError('Nonunique source keys: ' + table)
                where = ' WHERE source=?' if store == 'pacing' else ''
                params = (source,) if store == 'pacing' else ()
                before = pg.execute('SELECT COUNT(*) FROM ' + table + where, params).fetchone()[0]
                if store == 'pacing':
                    columns += ['source']
                    rows = [(*row, source) for row in rows]
                sql = ('INSERT INTO ' + table + '(' + ','.join('"' + c + '"' for c in columns) + ') VALUES ('
                       + ','.join('?' for _ in columns) + ') ON CONFLICT DO NOTHING')
                for i in range(0, len(rows), 500):
                    pg.executemany(sql, rows[i:i + 500])
                remote_keys = {tuple(r) for r in pg.execute('SELECT ' + ','.join(keys) + ' FROM ' + table + where, params)}
                after = pg.execute('SELECT COUNT(*) FROM ' + table + where, params).fetchone()[0]
                missing = local_keys - remote_keys
                if missing or after != len(remote_keys):
                    raise RuntimeError('Key/count parity failed: ' + table)
                reports[table] = dict(source_count=len(rows), destination_before=before,
                                      destination_after=after, matching_source_keys=len(local_keys & remote_keys),
                                      missing_keys=len(missing), extra_destination_keys=len(remote_keys - local_keys))
            if [_fingerprint(p) for p in files] != source_fence:
                raise RuntimeError('Source changed during destination transaction; retry during a quiet window')
            if commit:
                pg.commit()
            else:
                pg.rollback()
        except BaseException:
            pg.rollback()
            raise
    return dict(committed=commit, source=source, tables=reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--store', choices=STORES, required=True)
    parser.add_argument('--commit', action='store_true', help='commit, instead of rolling back the dry-run')
    args = parser.parse_args()
    relative, schema, feature, _ = STORES[args.store]
    path = args.home / relative
    pg = sqlite_cp.open_store(path, relative, feature, schema, timeout=30)
    if pg is None:
        parser.error('Aurora primary must be selected for this live home (no local fallback)')
    with closing(pg):
        print(json.dumps(migrate(path, args.store, pg, commit=args.commit,
                                 source=sqlite_cp.namespace(path, relative)), sort_keys=True))


if __name__ == '__main__':
    main()
