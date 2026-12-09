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
    """Legacy import has been retired; do not reopen retained SQLite files."""
    raise RuntimeError("SQLite backfill is retired; use Aurora and retained archival receipts")
    yield  # preserve the context-manager interface without touching the source





def migrate(path, store, pg, *, commit=False, source='default'):
    """Retired offline migration entry point; does not read source or destination."""
    raise RuntimeError("SQLite backfill is retired; use Aurora and retained archival receipts")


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
