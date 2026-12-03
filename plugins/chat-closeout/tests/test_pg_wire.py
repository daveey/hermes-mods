"""Explicit disposable CP integration; never live Aurora."""
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import urlparse
import pytest

HERE=Path(__file__).resolve().parents[1]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    return module


def test_closeout_real_cp_backfill_autocommit_transactions_and_profile_isolation(tmp_path,monkeypatch):
    url=os.environ.get('HERMES_TEST_CLOSEOUT_CP_URL')
    if not url:
        pytest.skip('set HERMES_TEST_CLOSEOUT_CP_URL for disposable loopback CP integration')
    parsed=urlparse(url)
    assert parsed.hostname in ('127.0.0.1','localhost','::1') and parsed.port not in (None,8780)
    core=load('_wire_chat_core',HERE/'core.py')
    routing=load('_wire_chat_routing',HERE/'routing.py')
    migration=load('_wire_chat_migration',HERE/'migrate_to_pg.py')
    home=tmp_path/'home'
    monkeypatch.setenv('HERMES_HOME',str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY','0')
    monkeypatch.setenv('HERMES_AURORA_CP_URL',url)
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN','fixture-token')
    path=home/'cache/chat-closeout/ledger.db'
    led=core.Ledger(path)
    led.write('chat',batch={'t_fixture'},open={'t_fixture'})
    assert led.flag_once('flag',1)
    led.resolution('flag',1,'fixture evidence')
    assert led.lease('lease',60,1)
    led.stuck_since(['chat'],1)
    led.unseen_since({'chat':1},1)
    c=routing._conn(led)
    c.execute('INSERT INTO handoffs VALUES (?,?,?,?,?)',('intent','chat','sig',1,'{}'))
    c.close()
    before=path.stat().st_mtime_ns
    monkeypatch.setenv('HERMES_AURORA_PRIMARY','1')
    dry=migration.backfill(home)
    assert len(dry['tables'])==7 and all(t['readback']==0 for t in dry['tables'].values())
    applied=migration.backfill(home,apply=True)
    assert all(t['missing_keys']==0 for t in applied['tables'].values())
    assert sum(t['inserted'] for t in migration.backfill(home,apply=True)['tables'].values())==0
    assert path.stat().st_mtime_ns==before
    # Ledger closes every connection without commit for ordinary writes: preserve AUTOCOMMIT.
    led.write('new',batch={'t_new'})
    assert led.get('new')['batch']==['t_new']
    assert 'store_namespace' not in led.get('new')
    assert led.claim('chat','sig',10)
    assert not led.claim('chat','sig',10)
    led.release('chat','sig','refused',now=10,backoff=60)
    assert not led.claim('chat','next',11)
    assert led.lease('new-lease',60,100)
    assert not led.lease('new-lease',60,101)
    assert led.flag_once('new-flag',1)
    assert not led.flag_once('new-flag',1)
    assert led.resolution('flag',2,'different evidence')['at']==1
    led.clear_flag('flag')
    assert not led.has_flag('flag')
    c=led._conn()
    try:
        c.execute('BEGIN IMMEDIATE')
        c.execute("INSERT INTO flags VALUES ('rolled-back',1)")
        with pytest.raises(sqlite3.OperationalError):
            c.execute('INSERT INTO missing_table VALUES (1)')
    finally:
        c.close()
    assert not led.has_flag('rolled-back')
    other=core.Ledger(home/'profiles/example/cache/chat-closeout/ledger.db')
    assert other.get('chat') is None and other.flags()==[]
    assert path.stat().st_mtime_ns==before
