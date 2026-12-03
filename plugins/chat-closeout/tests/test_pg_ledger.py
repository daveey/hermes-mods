"""Selected-primary ledger failures never fall back to SQLite."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

spec=importlib.util.spec_from_file_location('_chat_closeout_pg_tests',Path(__file__).resolve().parents[1]/'core.py')
core=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=core
spec.loader.exec_module(core)

@pytest.mark.parametrize('profile',[False,True])
def test_primary_from_root_envfile_refuses_sqlite_fallback(tmp_path,monkeypatch,profile):
    root=tmp_path/'home'
    root.mkdir()
    monkeypatch.setenv('HERMES_HOME',str(root))
    monkeypatch.delenv('HERMES_AURORA_PRIMARY',raising=False)
    monkeypatch.setenv('HERMES_AURORA_CP_URL','http://127.0.0.1:1')
    (root/'aurora-cp.env').write_text('export HERMES_AURORA_PRIMARY=1\n')
    home=root/'profiles/example' if profile else root
    path=home/'cache/chat-closeout/ledger.db'
    with pytest.raises(sqlite3.OperationalError):
        core.Ledger(path).write('fixture',batch={'t_fixture'})
    assert not path.exists()


def test_disposable_ledger_remains_sqlite(tmp_path,monkeypatch):
    monkeypatch.setenv('HERMES_HOME',str(tmp_path/'real-home'))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY','1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL','http://127.0.0.1:1')
    led=core.Ledger(tmp_path/'fixture.db')
    led.write('fixture',batch={'t_fixture'})
    assert led.get('fixture')['batch']==['t_fixture']


def test_pending_cache_never_uses_frozen_sqlite_revision_for_cp():
    import ast
    import threading
    import types
    path=Path(__file__).resolve().parents[1]/'__init__.py'
    function=next(n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='_pending_rows')
    rows=[{'session_id':'first'}]
    led=types.SimpleNamespace(uses_postgres=lambda:True,pending=lambda:list(rows),path=Path('frozen.sqlite'))
    def refuse(*args):
        raise AssertionError('CP pending reads must not inspect SQLite revision')
    ns={'ledger':lambda:led,'core':types.SimpleNamespace(revision_token=refuse),'_wi_lock':threading.Lock(),'_wi':{}}
    exec(compile(ast.Module(body=[function],type_ignores=[]),str(path),'exec'),ns)
    assert ns['_pending_rows']()==[{'session_id':'first'}]
    rows[:]=[{'session_id':'second'}]
    assert ns['_pending_rows']()==[{'session_id':'second'}]

