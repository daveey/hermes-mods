"""Historical job inputs on an isolated inert SQLite witness.

The board is a read-only no-action witness, never completion authority. Positive
completion tests must use cp_fixture and explicit typed enrollment instead.
"""
import json
import os

import pytest

from test_closed_asks import ut


@pytest.fixture
def board(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith(('HERMES_AURORA', 'HERMES_CP_', 'HERMES_CONTROL_PLANE', 'HERMES_KANBAN')):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    monkeypatch.setattr(ut, 'max_wait_minutes', lambda: 120)
    monkeypatch.setattr(ut, 'reattach_grace_minutes', lambda: 10)
    monkeypatch.setattr(ut, '_kill_command', lambda *a: None)
    # Keep the original rollback-journal baseline through actual core reopens.
    (tmp_path / 'config.yaml').write_text('database:\n  journal_mode: delete\n')
    from sqlite3 import connect
    from contextlib import closing
    path = tmp_path / 'observation.db'
    with closing(connect(path)) as con:
        assert con.execute('PRAGMA journal_mode=DELETE').fetchone()[0] == 'delete'
        con.executescript("""
          CREATE TABLE tasks(id,title,status,created_at,current_run_id);
          CREATE TABLE task_events(id);
          CREATE TABLE task_comments(id);
        """)
        con.execute("INSERT INTO tasks (id,title,status,created_at,current_run_id) "
                    "VALUES ('t_card','read-only observation fixture','blocked',1,NULL)")
        con.commit()
    # Publish a job without consulting retired board APIs, then model historical
    # owner metadata. No schema additions, task writes, or authority adapters.
    job = ut.create_job('true', 'idle fixture (never executed)', str(tmp_path),
                        owner={'kind': 'relayed'})
    meta = json.loads((job / 'meta.json').read_text())
    meta.update(owner={'kind': 'card', 'board': 'default', 'task_id': 't_card', 'run_id': 7},
                board_db=str(path))
    (job / 'meta.json').write_text(json.dumps(meta))
    return path, job, None
