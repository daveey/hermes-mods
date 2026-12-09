import json
import sqlite3
from datetime import datetime, timezone
from unittest.mock import Mock
import pytest
from throughput_under_test import sampler as S, store as ST

M=1800000000

def setup(tmp_path, monkeypatch):
    st=ST.Store(tmp_path/'series.sqlite')
    sampler=S.Sampler(tmp_path, store=st, registry=lambda:{'me':'owner'}, clock=lambda:M+2)
    (tmp_path/'throughput-aurora-source.json').write_text(json.dumps({'gateway':'owner','scope':'aurora_sessions'}))
    monkeypatch.setattr(ST, '_aurora_throughput_config', lambda path:('http://example.invalid','test','default'))
    data={'at':datetime.fromtimestamp(M+2,timezone.utc).isoformat(),'scope':'aurora_sessions','profile_name':None,'tokens_io_total':100,'tokens_cache_total':20,'sessions_started_total':5,'sessions_ended_total':2,'tokens_by_model':{'model-a':[100,20]}}
    request=Mock(return_value=data)
    monkeypatch.setattr(ST,'_cp_request',request)
    return sampler,st,data,request

def test_primary_tick_uses_cp_not_retired_sqlite(tmp_path,monkeypatch):
    sampler,st,data,request=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(S,'_aurora_primary_enabled_for',lambda root:True)
    sampler.sample_local_tokens=Mock(side_effect=AssertionError('retired SQLite'))
    sampler.sample_local_sessions=Mock(side_effect=AssertionError('retired SQLite'))
    sampler.sample_slots=Mock();sampler.write_fleet_limit=Mock()
    sampler.tick()
    with sqlite3.connect(st.path) as c:
        assert c.execute('SELECT count(*) FROM minutes').fetchone()[0]==0
    data.update(at=datetime.fromtimestamp(M+62,timezone.utc).isoformat(),tokens_io_total=160,tokens_cache_total=25,tokens_by_model={'model-a':[160,25]},sessions_started_total=6)
    sampler.clock=lambda:M+62
    sampler.tick()
    with sqlite3.connect(st.path) as c:
        rows=dict(c.execute("SELECT metric,value FROM minutes WHERE gateway='owner' AND minute=?",(M,)))
    assert rows['tokens_io']==60 and rows['tokens_cache']==5
    assert rows['tokens_io:model-a']==60 and rows['tokens_cache:model-a']==5
    assert rows['sess_in']==1 and rows['sess_out']==0
    assert request.call_count==2
    assert not (tmp_path/'state.db').exists()
    sampler.sample_local_tokens.assert_not_called();sampler.sample_local_sessions.assert_not_called()

def test_ownership_required_and_exact(tmp_path,monkeypatch):
    sampler,st,data,request=setup(tmp_path,monkeypatch)
    (tmp_path/'throughput-aurora-source.json').unlink()
    sampler.sample_aurora('owner',M)
    request.assert_not_called()
    (tmp_path/'throughput-aurora-source.json').write_text('{"gateway":"another","scope":"aurora_sessions"}')
    with pytest.raises(ValueError,match='ownership'):sampler.sample_aurora('owner',M)
    request.assert_not_called()

@pytest.mark.parametrize('change',[{'at':None},{'at':'2000-01-01T00:00:00+00:00'},{'at':'2027-01-15T08:00:02'},{'scope':'fleet'},{'profile_name':'partial'},{'tokens_io_total':False},{'tokens_io_total':-1},{'tokens_cache_total':float('nan')},{'tokens_by_model':None},{'tokens_by_model':{'bad':[100]}},{'tokens_by_model':{'bad':[101,20]}}])
def test_invalid_cp_response_writes_nothing(tmp_path,monkeypatch,change):
    sampler,st,data,request=setup(tmp_path,monkeypatch)
    data.update(change)
    st.observe_counter=Mock();st.observe_token_counter=Mock()
    with pytest.raises(ValueError):sampler.sample_aurora('owner',M)
    st.observe_counter.assert_not_called();st.observe_token_counter.assert_not_called()

def test_cp_outage_is_not_zero_sample(tmp_path,monkeypatch):
    sampler,st,data,request=setup(tmp_path,monkeypatch)
    request.side_effect=OSError('unavailable')
    st.observe_counter=Mock();st.observe_token_counter=Mock()
    with pytest.raises(OSError):sampler.sample_aurora('owner',M)
    st.observe_counter.assert_not_called();st.observe_token_counter.assert_not_called()


def test_deployed_cp_contract_without_optional_scope(tmp_path,monkeypatch):
    sampler,st,data,request=setup(tmp_path,monkeypatch)
    del data['scope'];del data['profile_name']
    sampler.sample_aurora('owner',M)
    request.assert_called_once_with('http://example.invalid','test','GET','/v1/usage/counters')


def test_default_registry_ingests_aurora_workers_usage_when_legacy_module_absent(tmp_path, monkeypatch):
    import builtins
    real_import = builtins.__import__

    def _no_legacy_worker_node(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'hermes_cli' and fromlist and 'kanban_worker_node' in fromlist:
            raise ImportError('kanban_worker_node retired')
        if name == 'hermes_cli.kanban_worker_node':
            raise ImportError('kanban_worker_node retired')
        return real_import(name, globals, locals, fromlist, level)

    st = ST.Store(tmp_path / 'series.sqlite')
    monkeypatch.setattr(builtins, '__import__', _no_legacy_worker_node)
    monkeypatch.setattr(S, '_aurora_primary_enabled_for', lambda root: True)
    monkeypatch.setattr(ST, '_aurora_throughput_config', lambda path: ('http://example.invalid', 'test', 'default'))

    # Non-owner host without throughput-aurora-source.json does not poll /v1/workers/usage.
    assert S.default_registry(tmp_path) is None

    (tmp_path / 'throughput-aurora-source.json').write_text(
        json.dumps({'gateway': 'hub', 'scope': 'aurora_sessions'})
    )
    counters_state = {
        'at': datetime.fromtimestamp(M + 2, timezone.utc).isoformat(),
        'scope': 'aurora_sessions',
        'tokens_io_total': 100,
        'tokens_cache_total': 10,
        'sessions_started_total': 1,
        'sessions_ended_total': 1,
        'tokens_by_model': {'gpt-5.4': [100, 10]},
    }
    workers_state = {
        'workers': [
            {
                'worker_id': 'worker-a1',
                'status': 'busy',
                'last_seen_at': datetime.fromtimestamp(M + 2, timezone.utc).isoformat().replace('+00:00', 'Z'),
                'tokens_io_total': 1000,
                'tokens_cache_total': 250,
                'tokens_by_model': {'gpt-5.4': [1000, 250]},
                'runs_started_total': 4,
                'runs_ended_total': 3,
            },
            {
                'worker_id': 'worker-dead',
                'status': 'offline',
                'last_seen_at': datetime.fromtimestamp(M + 2, timezone.utc).isoformat(),
                'tokens_io_total': 999,
                'tokens_cache_total': 0,
                'tokens_by_model': {},
                'runs_started_total': 1,
                'runs_ended_total': 1,
            },
            {
                'worker_id': 'hub',
                'status': 'idle',
                'last_seen_at': datetime.fromtimestamp(M + 2, timezone.utc).isoformat(),
                'tokens_io_total': 500,
                'tokens_cache_total': 0,
                'tokens_by_model': {},
                'runs_started_total': 1,
                'runs_ended_total': 1,
            },
        ]
    }

    def _fake_cp(url, token, method, path, payload=None, **kwargs):
        if path == '/v1/workers/usage':
            return workers_state
        if path == '/v1/usage/counters':
            return counters_state
        raise AssertionError(f'unexpected CP path: {path}')

    monkeypatch.setattr(ST, '_cp_request', _fake_cp)
    sampler = S.Sampler(tmp_path, store=st, clock=lambda: M + 2)
    sampler.sample_slots = Mock()
    sampler.write_fleet_limit = Mock()

    sampler.tick()
    counters_state.update(
        at=datetime.fromtimestamp(M + 62, timezone.utc).isoformat(),
        tokens_io_total=140,
        tokens_cache_total=15,
        tokens_by_model={'gpt-5.4': [140, 15]},
    )
    workers_state['workers'][0].update(
        last_seen_at=datetime.fromtimestamp(M + 62, timezone.utc).isoformat().replace('+00:00', 'Z'),
        tokens_io_total=1750,
        tokens_cache_total=300,
        tokens_by_model={'gpt-5.4': [1750, 300]},
        runs_started_total=6,
        runs_ended_total=5,
    )
    sampler.clock = lambda: M + 62
    sampler.tick()

    with sqlite3.connect(st.path) as c:
        w_rows = dict(c.execute("SELECT metric, value FROM minutes WHERE gateway='worker-a1' AND minute=?", (M,)))
        dead_cnt = c.execute("SELECT count(*) FROM minutes WHERE gateway='worker-dead'").fetchone()[0]
    assert dead_cnt == 0
    assert w_rows['tokens_io'] == 750
    assert w_rows['tokens_cache'] == 50
    assert w_rows['tokens_io:gpt-5.4'] == 750
    assert w_rows['tokens_cache:gpt-5.4'] == 50
    assert w_rows['sess_in'] == 2
    assert w_rows['sess_out'] == 2

# Explicit test-only CP reference backend.
import pytest as _pytest
pytestmark = _pytest.mark.usefixtures("sqlite_stores")
