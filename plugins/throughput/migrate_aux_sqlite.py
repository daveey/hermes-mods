"""Backfill B5 auxiliary stores; dry-run rolls back the actual inserts by default.

Never moves or deletes SQLite. Run only after CP migration + deployment, then
repeat after writer cutover and verify 24 h inactivity before quarantine.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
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


def migrate(path, store, pg, *, commit=False, source='default'):
    """Insert missing keys from one stable SQLite snapshot; return parity proof.

    pg must be the CP connection for STORES[store]'s schema. Existing Aurora
    rows always win; a retry does not overwrite a live update or duplicate a
    sample. Historical pacing rowids preserve duplicate readings and NULLs.
    """
    tables = STORES[store][3]
    reports = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        pg.begin()
        try:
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
