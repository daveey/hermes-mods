"""Canonical explicit-home remote writer over real ledger and owner SQLite stores."""
from contextlib import closing
import json
import sqlite3
import time

import pytest

from test_panel_explicit_reconcile import world
from test_withdrawal import ROOT, load_module


@pytest.fixture
def remote_world(world):
    home, _, ask, api = world
    ledger = pytest.importorskip('hermes_cli.kanban_origin_ledger')
    now = time.time()
    paths = {'hub_db': str(home / 'courier.db'), 'mail_config': str(home / 'mail.json'),
             'key_file': str(home / 'gateway.key')}
    binding = dict(binding_id='bound-remote-0001', version=1, publication_version=1,
        owner=dict(gateway='remote', profile='worker', board='other', task_id='t_remote'),
        origin=dict(gateway='source', profile='named', session='session-a'),
        task_record_key='worker/other/t_remote')
    task = dict(id='t_remote', gateway='remote', profile='worker', board='other', status='blocked',
        title='Choose remotely', human_request=ask, card_answer_generation='a' * 64,
        origin_bindings=[binding], created_at=1000)
    with closing(sqlite3.connect(paths['hub_db'])) as c, c:
        c.execute('CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT)')
        c.executemany('INSERT INTO meta VALUES (?,?)', [('gateway','source'), ('last_ok',str(now)),
                                                       ('offline_since','')])
        c.execute('CREATE TABLE replica(gw TEXT,coll TEXT,key TEXT,version INTEGER,data TEXT,updated_at INTEGER)')
        c.execute('CREATE TABLE sent(id TEXT PRIMARY KEY,body TEXT,state TEXT,created_at INTEGER)')
        c.execute('INSERT INTO replica VALUES (?,?,?,?,?,?)',
                  ('remote','tasks',binding['task_record_key'],1,json.dumps(task),int(now*1000)))
        info = {'task_scopes':[dict(profile='worker',board='other',state='ok',observed_at=now)]}
        c.execute('INSERT INTO replica VALUES (?,?,?,?,?,?)',
                  ('remote','gateway','info',1,json.dumps(info),int(now*1000)))
    ledger_path = home / 'kanban/origin-ledger.db'
    ledger.accept_binding(path=ledger_path, replica=home / 'courier.db', binding=binding,
        request_id='remote-bind-0001', sender='gw:remote', gateway='source', profile='named',
        resolve_session=lambda sid: sid)
    (home / 'config.yaml').write_text(json.dumps({'kanban':{'sync':{'enabled':True,'gateway':'source'}}}))
    owner = api._load('core').server_owner('session-a',install_id='a'*32,profile='named')
    def reconcile():
        return api.panel_reconcile(home, 'session-a', [], install_id='a'*32, profile='named',
                                   bound=True, remote_sources=paths, memo_scope=('life','auth'))
    def requests():
        return api.panel_requests(home, 'session-a', [], install_id='a'*32, profile='named',
                                  bound=True, reconcile=False)
    return home, api, paths, task, owner, reconcile, requests


def publish(w, **fields):
    _, _, paths, task, *_ = w
    task.update(fields)
    with closing(sqlite3.connect(paths['hub_db'])) as c, c:
        c.execute("UPDATE replica SET data=?,version=version+1 WHERE coll='tasks'",
                  (json.dumps(task),))


def remote_rows(w):
    return [r for r in w[6]() if 'remote' in r['requestId'] or
            any('remote' in str(ref) for ref in r['scope']['sourceRefs'])]


def test_bound_remote_create_update_withdraw_and_complete_bytes(remote_world, monkeypatch):
    w = remote_world
    home, api, paths, task, owner, reconcile, requests = w
    core, module = api._load('core'), api._load('kanban_mirror')
    frozen = time.time()
    monkeypatch.setattr(core.time,'time',lambda:frozen)
    assert reconcile() == []
    actual = remote_rows(w)
    assert len(actual) == 1 and actual[0]['state'] == 'open'
    # Same canonical Remote reducer and identical owner/clock/captured input,
    # but an independent store. No fields deleted for wire equality.
    control = module.Mirror(core, core.ActionStore(home/'control.sqlite3'), boards={},
                            state_path=home/'state.db')
    control.remote.cards = lambda own: [dict(task,session='session-a')]
    control.remote.gateway = lambda: 'source'
    assert control.remote.reconcile(owner)
    expected = control.views([owner],include_withdrawn=True)
    assert json.dumps(actual,sort_keys=True) == json.dumps(expected,sort_keys=True)
    publish(w, card_answer_generation='b'*64, title='Changed remote ask')
    assert reconcile() == []
    rows = remote_rows(w)
    assert len([r for r in rows if r['state']=='open']) == 1
    assert any(r['requestId']==actual[0]['requestId'] and r['state']=='withdrawn' for r in rows)
    publish(w, status='done', human_request=None)
    assert reconcile() == []
    assert all(r['state']=='withdrawn' for r in remote_rows(w))


@pytest.mark.parametrize('mutation', ['missing-owner','stale','offline','wrong-gateway','bad-generation'])
def test_unknown_remote_source_never_withdraws_or_remints(remote_world, mutation):
    w = remote_world
    assert w[5]() == []
    before = remote_rows(w)
    assert len(before)==1
    with closing(sqlite3.connect(w[2]['hub_db'])) as c, c:
        if mutation=='missing-owner':
            c.execute("DELETE FROM replica WHERE coll='tasks'")
        elif mutation=='bad-generation':
            task = dict(w[3],card_answer_generation=None)
            c.execute("UPDATE replica SET data=? WHERE coll='tasks'",(json.dumps(task),))
        else:
            key,value = {'stale':('last_ok','1'),'offline':('offline_since','1'),
                         'wrong-gateway':('gateway','foreign')}[mutation]
            c.execute('UPDATE meta SET v=? WHERE k=?',(value,key))
    assert w[5]()
    assert remote_rows(w)==before


def test_binding_does_not_discover_ambient_sources(remote_world, monkeypatch):
    w=remote_world
    from hermes_cli import kanban_sync_client as sync, kanban_session_activity as activity
    def forbidden(*a,**k):
        pytest.fail('ambient source discovery')
    monkeypatch.setattr(sync,'load_identity',forbidden)
    monkeypatch.setattr(activity,'_remote_cards',forbidden)
    module=w[1]._load('kanban_mirror')._remote_module()
    view=module.load_file(ROOT.parent/'hub-sync/hubview.py')
    monkeypatch.setattr(view,'open_view',forbidden)
    monkeypatch.setattr(view,'load_client',forbidden)
    assert w[5]()==[]
    assert len(remote_rows(w))==1


def test_explicit_journal_is_read_only_and_missing_is_not_created(remote_world):
    home,api,paths,_,_,_,_=remote_world
    module=api._load('bound_remote')
    remote=api._load('kanban_mirror')._remote_module()
    sources=module.Sources(api._load('core'),remote,home,
        {'kanban':{'sync':{'enabled':True,'gateway':'source'}}},paths,'named')
    with closing(sqlite3.connect(paths['hub_db'])) as c, c:
        c.execute('INSERT INTO sent VALUES (?,?,?,?)',('op-1','{}','queued',1))
    before=(home/'courier.db').read_bytes()
    assert sources.local_state('op-1')=='queued'
    assert sources.local_state('never') is None
    assert (home/'courier.db').read_bytes()==before
    (home/'courier.db').unlink()
    with pytest.raises(sqlite3.Error):
        sources.local_state('never')
    assert not (home/'courier.db').exists()


def test_legacy_membership_without_ledger_is_home_bound(remote_world, monkeypatch):
    w=remote_world
    home,api,paths,task,*_=w
    (home/'kanban/origin-ledger.db').unlink()
    publish(w,origin_bindings=[],sessions=[{'gw':'source','profile':'named','session':'session-a','rel':'create-task'}])
    from hermes_cli import profiles
    def forbidden():
        pytest.fail('process profile used by explicit replica projection')
    monkeypatch.setattr(profiles,'get_active_profile_name',forbidden)
    assert w[5]()==[]
    assert len(remote_rows(w))==1
    assert not (home/'kanban/origin-ledger.db').exists()
    publish(w,sessions=[{'gw':'source','profile':'foreign','session':'session-a','rel':'create-task'}])
    assert w[5]()==[]
    assert remote_rows(w)[0]['state']=='withdrawn'


@pytest.mark.parametrize('key_style', ['absolute', 'tilde', 'relative', 'named'])
@pytest.mark.parametrize('status,payload',[(200,{'request':{'state':'applied','result':{'ok':True}}}),
                                         (404,{}),(503,{}),(200,{'request':None})])
def test_receipt_get_uses_explicit_synthetic_identity_and_never_posts(remote_world,monkeypatch,status,payload,key_style):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    home,api,paths,*_=remote_world
    captured=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            captured.append((self.command,self.path,self.headers.get('Authorization')))
            body=json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            captured.append(('FORBIDDEN-POST',self.path,None))
            self.send_error(405)
        def log_message(self,*args):
            pass
    for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
        monkeypatch.delenv(key,raising=False)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever)
    (home/'gateway.key').write_text('synthetic-fixture-only-key\n')
    module=api._load('bound_remote')
    remote=api._load('kanban_mirror')._remote_module()
    cfg={'kanban':{'sync':{'enabled':True,'gateway':'source',
                         'url':f'http://127.0.0.1:{server.server_port}'}}}
    if key_style == 'tilde':
        paths['account_home'] = str(home)
        cfg['kanban']['sync']['key_file'] = '~/gateway.key'
        monkeypatch.setenv('HOME', str(home/'poison-ambient-account'))
    if key_style == 'relative':
        paths['working_directory'] = str(home)
        cfg['kanban']['sync']['key_file'] = 'gateway.key'
        monkeypatch.chdir(home.parent)
    if key_style == 'named':
        import pwd
        from types import SimpleNamespace
        def account(name):
            assert name == 'explicit-fixture-account'
            return SimpleNamespace(pw_dir=str(home))
        monkeypatch.setattr(pwd, 'getpwnam', account)
        cfg['kanban']['sync']['key_file'] = '~explicit-fixture-account/gateway.key'
    sources=module.Sources(api._load('core'),remote,home,cfg,paths,'named')
    from hermes_cli import kanban_sync_client
    monkeypatch.setattr(kanban_sync_client,'load_identity',lambda:pytest.fail('ambient identity read'))
    thread.start()
    try:
        envelope={'args':{'source':{'gateway':'source'}}}
        if status==503 or status==200 and payload['request'] is None:
            with pytest.raises(OSError):
                sources.read(envelope,'fixture-remote-0001')
        else:
            assert sources.read(envelope,'fixture-remote-0001')==payload.get('request')
        assert captured==[('GET','/v2/sync/requests/fixture-remote-0001',
                           'Bearer synthetic-fixture-only-key')]
        with pytest.raises(OSError,match='source mismatch'):
            sources.read({'args':{'source':{'gateway':'foreign'}}},'fixture-remote-0001')
        assert len(captured)==1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()
