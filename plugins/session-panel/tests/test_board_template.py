"""Pristine schema copies are setup only; every reader/writer stays real."""
import contextlib
import hashlib
from pathlib import Path
import pytest

core = pytest.importorskip('hermes_cli.kanban_db_connect')
import conftest


def test_template_reuses_closed_schema_without_sharing_test_state(tmp_path, monkeypatch):
    factory = getattr(conftest, 'EmptyBoardTemplate', None)
    assert factory is not None, 'fresh panel fixtures must reuse a closed pristine schema'
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    seed = tmp_path / 'seed.db'
    template = factory(seed)
    digest = hashlib.sha256(seed.read_bytes()).hexdigest()
    a, b = tmp_path / 'a.db', tmp_path / 'b.db'
    ca, cb = template(a), template(b)
    try:
        from hermes_cli import kanban_db
        task = kanban_db.create_task(ca, title='one clone only', session_id='fixture-S')
        assert ca.execute('SELECT id FROM tasks').fetchone()[0] == task
        assert cb.execute('SELECT count(*) FROM tasks').fetchone()[0] == 0
        assert len({seed.stat().st_ino, a.stat().st_ino, b.stat().st_ino}) == 3
    finally:
        ca.close(); cb.close()
    assert hashlib.sha256(seed.read_bytes()).hexdigest() == digest
    with pytest.raises(FileExistsError):
        template(a)
    check = core.connect(a)
    try:
        assert check.execute('SELECT id FROM tasks').fetchone()[0] == task
    finally:
        check.close()


def _shape(conn):
    schema = [tuple(row) for row in conn.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name')]
    tables = [row[1] for row in schema if row[0] == 'table']
    def query(sql): return [tuple(row) for row in conn.execute(sql)]
    baseline = {name: query(f'SELECT * FROM "{name}"') for name in tables}
    return dict(schema=schema,
        columns={name: query(f'PRAGMA table_info("{name}")') for name in tables},
        fks={name: query(f'PRAGMA foreign_key_list("{name}")') for name in tables},
        baseline=baseline,
        pragmas={name: query(f'PRAGMA {name}') for name in
                 ('foreign_keys', 'journal_mode', 'synchronous', 'busy_timeout', 'user_version')})


def test_template_real_connect_matches_fresh_schema(tmp_path):
    template = conftest.EmptyBoardTemplate(tmp_path / 'seed.db')
    with contextlib.closing(core.connect(tmp_path / 'fresh.db')) as fresh, \
            contextlib.closing(template(tmp_path / 'clone.db')) as clone:
        assert _shape(fresh) == _shape(clone)


def test_template_replaced_destination_reenters_real_schema_guard(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    template = conftest.EmptyBoardTemplate(tmp_path / 'seed.db')
    dest = tmp_path / 'replace.db'
    conn = template(dest)
    expected = _shape(conn)
    conn.execute('CREATE TABLE disposable_only (n INTEGER)'); conn.commit(); conn.close()
    dest.unlink()
    # A template is only for never-used destinations, not core's cached paths.
    with pytest.raises(FileExistsError):
        template(dest)
    # Empty replacement exercises core's cached-path lost-schema recovery, not
    # another template copy or an initialized-path cache reset in the fixture.
    sqlite3.connect(dest).close()
    conn = core.connect(dest)
    try:
        assert _shape(conn) == expected
    finally:
        conn.close()
