"""Source DB/WAL/SHM must remain byte- and mtime-identical during backfill."""
from contextlib import closing
import hashlib
import sqlite3

import pytest
from throughput_under_test import migrate_aux_sqlite as migration


class Destination:
    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE selection(profile,session,provider,revision,model,account_id,state, '
                        'PRIMARY KEY(profile,session,provider))')

    def begin(self):
        self.db.execute('BEGIN')

    def close(self):
        self.db.close()

    def __getattr__(self, name):
        return getattr(self.db, name)


def footprint(path):
    return {suffix: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for suffix in ('', '-wal', '-shm', '-journal')
            if (p := path.with_name(path.name + suffix)).exists()}


@pytest.mark.parametrize('active_wal', [False, True])
def test_migrate_preserves_full_source_footprint(tmp_path, active_wal):
    path = tmp_path / 'selection.sqlite'
    writer = sqlite3.connect(path)
    try:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE selection(profile,session,provider,revision,model,account_id,state, '
                       'PRIMARY KEY(profile,session,provider))')
        writer.commit()
        writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        writer.execute("INSERT INTO selection VALUES('example','example','example',1,'model','account','pending')")
        writer.commit()
        if active_wal:
            assert path.with_name(path.name + '-wal').stat().st_size > 0
        else:
            writer.close()
        before = footprint(path)
        with closing(Destination()) as pg:
            report = migration.migrate(path, 'selection', pg)
            assert report['tables']['selection']['source_count'] == 1
            assert pg.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 0
            assert footprint(path) == before
            migration.migrate(path, 'selection', pg, commit=True)
            assert pg.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 1
            assert footprint(path) == before
            if active_wal:
                # A DB-only immutable open cannot see the just-committed WAL row.
                with closing(sqlite3.connect(path.as_uri() + '?immutable=1', uri=True)) as main_only:
                    assert main_only.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 0
            migration.migrate(path, 'selection', pg, commit=True)
            assert pg.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 1
            assert footprint(path) == before
    finally:
        writer.close()


def test_snapshot_detects_source_change_before_destination_begin(tmp_path, monkeypatch):
    path = tmp_path / 'selection.sqlite'
    with closing(sqlite3.connect(path)) as writer:
        writer.execute('CREATE TABLE selection(profile,session,provider,revision,model,account_id,state)')
        writer.commit()
        original_copy = migration.shutil.copyfile
        snapshots = []

        def concurrent_write(src, dest):
            result = original_copy(src, dest)
            snapshots.append(dest)
            writer.execute("INSERT INTO selection VALUES('new','session','provider',1,'m','a','pending')")
            writer.commit()
            return result

        monkeypatch.setattr(migration.shutil, 'copyfile', concurrent_write)
        with closing(Destination()) as pg:
            began = []
            monkeypatch.setattr(pg, 'begin', lambda: began.append(True))
            with pytest.raises(RuntimeError, match='Source changed'):
                migration.migrate(path, 'selection', pg, commit=True)
            assert not began
            assert snapshots and all(not p.parent.exists() for p in snapshots)
            assert pg.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 0


def test_source_change_during_destination_work_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / 'selection.sqlite'
    with closing(sqlite3.connect(path)) as writer, closing(Destination()) as pg:
        writer.execute('CREATE TABLE selection(profile,session,provider,revision,model,account_id,state)')
        writer.execute("INSERT INTO selection VALUES('p','s','v',1,'m','a','pending')")
        writer.commit()
        original = pg.executemany
        def change_after_insert(sql, rows):
            result = original(sql, rows)
            writer.execute('UPDATE selection SET revision=2')
            writer.commit()
            return result
        monkeypatch.setattr(pg, 'executemany', change_after_insert)
        with pytest.raises(RuntimeError, match='Source changed'):
            migration.migrate(path, 'selection', pg, commit=True)
        assert pg.execute('SELECT COUNT(*) FROM selection').fetchone()[0] == 0
