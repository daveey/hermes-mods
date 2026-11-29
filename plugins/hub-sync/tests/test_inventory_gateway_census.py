"""Independent lifecycle membership cannot silently vanish with a publisher."""
import json,sqlite3
from pathlib import Path
import pytest
from conftest import NOW
from test_session_inventory_contract import install,record


def configure(hv, monkeypatch, tmp_path, value):
    client=hv.load_client()
    monkeypatch.setattr(client,'load_config',lambda:{'session_inventory_census':value})


def test_checkpointed_wal_ledger_uses_query_only_reader(hub,monkeypatch,tmp_path):
    hv,state=hub
    path=tmp_path/'checkpointed.db'
    db=sqlite3.connect(path)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE slot(k TEXT,v TEXT)')
    db.execute('INSERT INTO slot VALUES(?,?)',('slot',json.dumps({'version':2,'last_tick':NOW,'slots':{'new-worker':{'step':'ACTIVE'}}})))
    db.commit();db.close()
    assert not Path(str(path)+'-wal').exists()
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini'],'worker_ledger':str(path)})
    connect=hv.ro_connect
    calls=[]
    def checked(p):
        calls.append(p)
        c=connect(p)
        assert c.execute('PRAGMA query_only').fetchone()[0]==1
        with pytest.raises(sqlite3.OperationalError):c.execute('DELETE FROM slot')
        return c
    monkeypatch.setattr(hv,'ro_connect',checked)
    assert hv._inventory_gateway_census(NOW)==({'mini','new-worker'},None)
    assert calls == [path]
    missing = tmp_path / 'missing.db'
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini'],'worker_ledger':str(missing)})
    assert hv._inventory_gateway_census(NOW)[1] == 'gateway_census_unavailable'
    assert not missing.exists()


def test_never_published_expected_gateway_is_unknown(hub,monkeypatch,tmp_path):
    hv,state=hub;install(state,[record()])
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini','new-worker']})
    data=hv.sessions(projection='orchestrator')
    assert data['partial'] is True
    assert any(s.get('gateway')=='new-worker' and s['state']=='unknown' for s in data['session_inventory']['scopes'])


def test_lifecycle_ledger_dynamic_active_and_retired(hub,monkeypatch,tmp_path):
    hv,state=hub;install(state,[record()])
    ledger=tmp_path/'registry.db'
    with sqlite3.connect(ledger) as db:db.execute('CREATE TABLE slot(k TEXT,v TEXT)')
    def put(step,stamp=NOW):
        with sqlite3.connect(ledger) as db:
            db.execute('DELETE FROM slot')
            db.execute('INSERT INTO slot VALUES(?,?)',('slot',json.dumps({'version':2,'last_tick':stamp,'slots':{'new-worker':{'step':step,'iid':'instance'}}})))
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini'],'worker_ledger':str(ledger)})
    put('ACTIVE')
    data=hv.sessions(projection='orchestrator')
    assert any(s.get('gateway')=='new-worker' and s['state']=='unknown' for s in data['session_inventory']['scopes'])
    put('FREE')
    # Existing fixture has other known gateways; direct census asserts retirement,
    # not global health of those unrelated source scopes.
    assert hv._inventory_gateway_census(NOW)==({'mini'},None)
    put('ACTIVE',NOW-181)
    assert hv._inventory_gateway_census(NOW)[1]=='gateway_census_stale'
    put('ACTIVE',NOW+6)
    assert hv._inventory_gateway_census(NOW)[1]=='gateway_census_stale'


@pytest.mark.parametrize('value',[None,{}, {'gateways':[]},{'gateways':'mini'}, {'gateways':['mini',3]}, {'gateways':['mini'],'worker_ledger':'/nonexistent/registry.db'}])
def test_absent_malformed_or_unreadable_authority_is_unknown(hub,monkeypatch,tmp_path,value):
    hv,state=hub;configure(hv,monkeypatch,tmp_path,value)
    names,reason=hv._inventory_gateway_census(NOW)
    assert reason is not None


@pytest.mark.parametrize('mutation',['phase','version','empty_slots','deep_json','missing_step','pending_launch'])
def test_real_ledger_boundary_family_through_consumer(hub,monkeypatch,tmp_path,mutation):
    hv,state=hub;install(state,[record()])
    path=tmp_path/'lifecycle.db'
    value={'version':2,'last_tick':NOW,'slots':{'new-worker':{'step':'FREE'}}}
    if mutation=='phase':value['slots']['new-worker']['step']='UNKNOWN_PHASE'
    if mutation=='version':value['version']=1
    if mutation=='empty_slots':value['slots']={}
    if mutation=='missing_step':value['slots']['new-worker']={}
    if mutation=='pending_launch':value['slots']['new-worker']['pending']={'step':'SCALEUP'}
    raw=('['*200000+'0'+']'*200000) if mutation=='deep_json' else json.dumps(value)
    db=sqlite3.connect(path);db.execute('CREATE TABLE slot(k TEXT,v TEXT)')
    db.execute('INSERT INTO slot VALUES(?,?)',('slot',raw));db.commit();db.close()
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini'],'worker_ledger':str(path)})
    data=hv.sessions(gateway=None if mutation=='pending_launch' else 'mini',projection='orchestrator')
    assert data['available'] is True and data['sessions']
    if mutation=='missing_step':
        assert data['partial'] is False
    elif mutation=='pending_launch':
        assert any(s.get('gateway')=='new-worker' and s['state']=='unknown' for s in data['session_inventory']['scopes'])
    else:
        assert data['partial'] is True
        assert any(s.get('reason')=='gateway_census_unavailable' for s in data['session_inventory']['scopes'])


@pytest.mark.parametrize('step', ['FREE', 'ACTIVE', 'SCALEUP'])
@pytest.mark.parametrize('pending', [True, 'bad', ['bad'], {'step':'BOGUS'}, {'step':None}, {'step':'active'}])
def test_malformed_pending_is_unknown_through_consumer(hub,monkeypatch,tmp_path,step,pending):
    hv,state=hub;install(state,[record()])
    path=tmp_path/'pending.db'
    value={'version':2,'last_tick':NOW,'slots':{'new-worker':{'step':step,'pending':pending}}}
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE slot(k TEXT,v TEXT)')
        db.execute('INSERT INTO slot VALUES(?,?)',('slot',json.dumps(value)))
    configure(hv,monkeypatch,tmp_path,{'gateways':['mini'],'worker_ledger':str(path)})
    data=hv.sessions(gateway='mini',projection='orchestrator')
    assert data['available'] is True and data['sessions'] and data['partial'] is True
    assert any(s.get('reason')=='gateway_census_unavailable' for s in data['session_inventory']['scopes'])


def test_membership_generation_change_is_unknown(hub,monkeypatch):
    hv,state=hub;install(state,[record()])
    reads=iter([({'mini'},None),({'mini','new-worker'},None)])
    monkeypatch.setattr(hv,'_inventory_gateway_census',lambda now:next(reads))
    data=hv.sessions(gateway='mini',projection='orchestrator')
    assert data['partial'] is True
    assert any(s.get('reason')=='gateway_census_generation_changed' for s in data['session_inventory']['scopes'])


def test_unavailable_registry_recovers_without_restart(hub,monkeypatch,tmp_path):
    hv,state=hub;install(state,[record()])
    config={}
    monkeypatch.setattr(hv.load_client(),'load_config',lambda:config)
    assert hv.sessions(gateway='mini',projection='orchestrator')['partial'] is True
    config['session_inventory_census']={'gateways':['mini']}
    assert hv.sessions(gateway='mini',projection='orchestrator')['partial'] is False
