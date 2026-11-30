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
        for table, column in [('wake_episode_identity', 'source'), ('kanban_governor_revision', 'incarnation')]:
            # Independent databases must not inherit a template's custody epoch.
            assert ca.execute(f'SELECT {column} FROM {table}').fetchone()[0] != cb.execute(
                f'SELECT {column} FROM {table}').fetchone()[0]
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
    # Independent real initialization creates unique custody UUIDs. Validate
    # their format and compare every other seeded value exactly.
    from uuid import UUID
    for table in ('wake_episode_identity', 'kanban_governor_revision'):
        baseline[table] = [(row[0], str(UUID(row[1])) and '<fresh UUID>', *row[2:])
                           for row in baseline[table]]
    if 'kanban_sync_state' in baseline:
        normalized = []
        for row in baseline['kanban_sync_state']:
            values = list(row)
            for index, prefix in ((0, 'local:'), (2, 'gw_')):
                assert values[index].startswith(prefix)
                UUID(values[index][len(prefix):])
                values[index] = prefix + '<fresh UUID>'
            normalized.append(tuple(values))
        baseline['kanban_sync_state'] = normalized
    return dict(schema=schema,
        columns={name: query(f'PRAGMA table_info("{name}")') for name in tables},
        fks={name: query(f'PRAGMA foreign_key_list("{name}")') for name in tables},
        baseline=baseline,
        pragmas={name: query(f'PRAGMA {name}') for name in
                 ('foreign_keys', 'journal_mode', 'synchronous', 'busy_timeout', 'user_version')})


@pytest.mark.parametrize('synced', [False, True])
def test_template_real_connect_matches_fresh_schema_and_mode(tmp_path, monkeypatch, synced):
    from hermes_cli import kanban_db_sync as sync, kanban_db
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    # Seed built before replica configuration, matching graph fixture ordering.
    template = conftest.EmptyBoardTemplate(tmp_path / 'seed.db')
    monkeypatch.setattr(sync, 'sync_config', lambda: dict(
        enabled=synced, links_reader='replica', gateway='template-test'))
    fresh = core.connect(tmp_path / 'fresh.db')
    clone = template(tmp_path / 'clone.db')
    try:
        assert _shape(fresh) == _shape(clone)
        for c in (fresh, clone):
            assert c.execute('SELECT count(*) FROM tasks').fetchone()[0] == 0
            before = c.execute('SELECT * FROM kanban_activity_revision').fetchall()
            task = kanban_db.create_task(c, title='revision changes', session_id='owned-S')
            c.execute('UPDATE tasks SET title=? WHERE id=?', ('visible commit', task))
            c.commit()
            after = c.execute('SELECT * FROM kanban_activity_revision').fetchall()
            assert before != after
            assert c.execute('SELECT title FROM tasks WHERE id=?', (task,)).fetchone()[0] == 'visible commit'
    finally:
        fresh.close(); clone.close()


def test_synced_template_keeps_fresh_capture_custody_and_commit_visibility(
        tmp_path, monkeypatch, empty_synced_board_template):
    from hermes_cli import kanban_db_sync as sync, kanban_db
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setattr(sync, 'sync_config', lambda: dict(
        enabled=True, links_reader='replica', gateway='clone-test'))
    template = empty_synced_board_template
    digest = hashlib.sha256(template.path.read_bytes()).hexdigest()
    paths = [tmp_path / f'{name}.db' for name in ('fresh', 'a', 'b')]
    fresh, a, b = core.connect(paths[0]), template(paths[1]), template(paths[2])
    try:
        assert _shape(fresh) == _shape(a) == _shape(b)
        for sql in ('SELECT source FROM wake_episode_identity',
                    'SELECT incarnation FROM kanban_governor_revision',
                    'SELECT board_id FROM kanban_sync_state',
                    'SELECT gateway_id FROM kanban_sync_state'):
            assert len({c.execute(sql).fetchone()[0] for c in (fresh, a, b)}) == 3
        assert a.execute("SELECT count(*) FROM sqlite_schema WHERE type='trigger' "
                         "AND name LIKE 'kanban_sync_%'").fetchone()[0] > 0
        ta = kanban_db.create_task(a, title='clone a', session_id='A')
        tb = kanban_db.create_task(b, title='clone b', session_id='B')
        a.execute('BEGIN')
        a.execute('UPDATE tasks SET title=? WHERE id=?', ('rollback', ta))
        a.rollback()
        a.execute('BEGIN')
        a.execute('UPDATE tasks SET title=? WHERE id=?', ('committed a', ta))
        a.commit()
        with contextlib.closing(core.connect(paths[1])) as reader:
            assert reader.execute('SELECT title FROM tasks WHERE id=?', (ta,)).fetchone()[0] == 'committed a'
            assert reader.execute('SELECT id FROM tasks WHERE id=?', (tb,)).fetchone() is None
        assert b.execute('SELECT title FROM tasks WHERE id=?', (tb,)).fetchone()[0] == 'clone b'
        assert b.execute('SELECT id FROM tasks WHERE id=?', (ta,)).fetchone() is None
    finally:
        fresh.close(); a.close(); b.close()
    assert hashlib.sha256(template.path.read_bytes()).hexdigest() == digest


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
