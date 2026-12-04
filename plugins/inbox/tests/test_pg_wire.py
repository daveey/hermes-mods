"""Optional real CP/PG regression; only an explicit disposable loopback endpoint."""
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import urlparse
import pytest

spec = importlib.util.spec_from_file_location('_inbox_wire_migration', Path(__file__).resolve().parents[1] / 'migrate_to_pg.py')
migration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = migration
spec.loader.exec_module(migration)


@pytest.fixture
def source(tmp_path, monkeypatch):
    url = os.environ.get('HERMES_TEST_INBOX_CP_URL')
    if not url:
        pytest.skip('set HERMES_TEST_INBOX_CP_URL for disposable loopback CP integration')
    parsed=urlparse(url)
    assert parsed.hostname in ('127.0.0.1','localhost','::1') and parsed.port not in (None,8780)
    home=tmp_path / 'home'
    monkeypatch.setenv('HERMES_HOME',str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY','0')
    monkeypatch.setenv('HERMES_AURORA_CP_URL',url)
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN','fixture-token')
    c=migration.store.Inbox(home=home)._side()
    sql='INSERT INTO items(session_id,key,title,accept_prompt,created_at,updated_at) VALUES (?,?,?,?,?,?)'
    c.executemany(sql,[('one','same','first','prompt',1,1),('two','same','second','prompt',1,1)])
    c.commit(); c.close()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY','1')
    return home


def test_wire_frozen_backfill_dry_apply_retry_and_changed_source_rejection(source):
    before=(source/'inbox/inbox.db').stat().st_mtime_ns
    dry=migration.backfill(source)
    assert dry['tables']['items']['readback']==0
    applied=migration.backfill(source,apply=True)
    assert applied['tables']['items']['readback']==2
    assert migration.backfill(source,apply=True)['tables']['items']['inserted']==0
    assert (source/'inbox/inbox.db').stat().st_mtime_ns==before
    c=sqlite3.connect(source/'inbox/inbox.db')
    c.execute("UPDATE items SET title='revised',state='resolved',outcome='posted' WHERE session_id='one'")
    c.commit(); c.close()
    with pytest.raises(RuntimeError,match='differs in content or ordering'):
        migration.backfill(source,apply=True)
    remote=migration.bridge.open_connection(source)
    try:
        assert tuple(remote.execute("SELECT title,state,outcome FROM items WHERE session_id='one'").fetchone())==('first','open',None)
        assert remote.execute('SELECT session_id FROM items ORDER BY created_at DESC,rowid DESC').fetchone()[0]=='two'
    finally:
        remote.close()


@pytest.mark.parametrize('table', list(migration.TABLE_KEYS))
def test_wire_nonempty_namespace_never_resurrects_deleted_table(source, table):
    # Make every source table nonempty using the actual published source schema.
    db = sqlite3.connect(source/'inbox/inbox.db')
    db.execute("INSERT INTO unmutes(poster,unmuted_at) VALUES ('p',1)")
    db.execute("INSERT INTO junk_mutes(family,key_prefix,muted_at,session_id) VALUES ('f','k',1,'s')")
    db.execute("INSERT INTO key_releases(key,released_at) VALUES ('k',1)")
    db.execute("INSERT INTO handled_archives(session_id,key,poster,outcome,handled_at) VALUES ('s','k','p','vetoed',1)")
    db.execute("INSERT INTO discussions(target_key,session_id,title,created_at,updated_at,pending_action_json) VALUES ('d','ds','discussion',1,1,'{}')")
    db.execute("INSERT INTO meta(key,value) VALUES ('m','value')")
    db.commit(); db.close()
    migration.backfill(source, apply=True)
    remote = migration.bridge.open_connection(source)
    try:
        remote.execute(f'DELETE FROM {table}')
        remote.commit()
        with pytest.raises(RuntimeError, match='differs in content or ordering'):
            migration.backfill(source, apply=True)
        assert remote.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    finally:
        remote.close()


def test_wire_online_catchup_discussions_and_meta(source):
    dry = migration.backfill(source, online=True, quiet_seconds=0)
    assert all(s['readback'] == 0 for s in dry['tables'].values())
    migration.backfill(source, apply=True, online=True, quiet_seconds=0)
    db = sqlite3.connect(source / 'inbox/inbox.db')
    db.execute("INSERT INTO discussions VALUES ('discuss','discussion-session','title',1.25,2.5,'{}')")
    db.execute("INSERT INTO meta VALUES ('view','quiet')")
    db.commit(); db.close()
    applied = migration.backfill(source, apply=True, online=True, quiet_seconds=0)
    assert applied['tables']['discussions']['inserted'] == 1
    assert applied['tables']['meta']['inserted'] == 1
    assert all(s['inserted'] == 0 for s in migration.backfill(source, apply=True, online=True, quiet_seconds=0)['tables'].values())
    conn = migration.bridge.open_connection(source)
    try:
        assert tuple(conn.execute('SELECT title,pending_action_json FROM discussions').fetchone()) == ('title','{}')
        assert conn.execute("SELECT value FROM meta WHERE key='view'").fetchone()[0] == 'quiet'
    finally:
        conn.close()


def test_wire_partial_target_tie_order_is_refused(source):
    remote=migration.bridge.open_connection(source)
    try:
        remote.execute('INSERT INTO items(session_id,key,title,accept_prompt,created_at,updated_at) VALUES (?,?,?,?,?,?)',('two','same','second','prompt',1,1))
        remote.commit()
        with pytest.raises(RuntimeError,match='differs in content or ordering'):
            migration.backfill(source,apply=True)
        assert remote.execute('SELECT session_id FROM items ORDER BY rowid').fetchall()==[('two',)]
    finally:
        remote.close()
