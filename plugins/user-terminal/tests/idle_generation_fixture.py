"""Current-core local-board observations, never a completion authority fixture.

Only fixture initialization seeds a task. No legacy human_request/classifier or
local completion mutation is installed; sidecar publication changes user_version,
not card lifecycle state. Commands represented by job files are never executed.
"""
from contextlib import closing
import importlib.util
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('user_terminal_idle_generation', SOURCE)
assert spec is not None and spec.loader is not None
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)


@pytest.fixture(autouse=True)
def clear_generation_cache():
    ut._SWEEP_FINAL.clear()
    ut._SWEEP_PATHS.clear()
    for entry in ut._SWEEP_DBS.values():
        entry[1].close()
    ut._SWEEP_DBS.clear()
    yield
    ut._SWEEP_FINAL.clear()
    ut._SWEEP_PATHS.clear()
    for entry in ut._SWEEP_DBS.values():
        entry[1].close()
    ut._SWEEP_DBS.clear()


@pytest.fixture
def board(tmp_path, monkeypatch):
    from hermes_cli.kanban_db_connect import connect

    home = tmp_path / 'profile'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(home))
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(home / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    # Deliberately NOT the CP-owned default kanban.db: this disposable,
    # explicitly named local snapshot is only an observation input.
    path = home / 'observation.db'
    # Actual current-core initialization/migrations/UDFs, not a copied schema.
    with closing(connect(path)) as con:
        con.execute("INSERT INTO tasks (id,title,status,created_at,current_run_id) "
                    "VALUES ('t_card','read-only observation fixture','done',1,NULL)")
        con.commit()
    owner = {'kind': 'card', 'board': 'default', 'task_id': 't_card',
             'run_id': 7, 'db': str(path)}
    monkeypatch.setattr(ut, 'board_db_path', lambda _board: str(path))
    job = ut.create_job('true', 'fixture (never executed)', str(home), owner=owner)
    # create_job can enrich the owner; preserve the explicit legacy observation
    # locator without pretending it grants a CP enrollment/store identity.
    meta = json.loads((job / 'meta.json').read_text())
    meta['owner'] = owner
    (job / 'meta.json').write_text(json.dumps(meta))
    (job / 'owner.json').write_text(json.dumps(owner))
    assert ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    return path, job


def settled_card(board):
    return board
