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
    sampler.sample_workers=Mock()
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


def worker_body(at=M+2):
    return {'at': datetime.fromtimestamp(at, timezone.utc).isoformat(), 'workers': [{
        'worker_id': 'worker-test', 'status': 'online',
        'last_seen_at': datetime.fromtimestamp(at, timezone.utc).isoformat(),
        'runs_reporting_usage': 1, 'tokens_io_total': 100, 'tokens_cache_total': 20,
        'tokens_by_model': {'model-a': [90, 20]}}]}


def test_worker_counters_delta_and_models_without_legacy_registry(tmp_path, monkeypatch):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    body = worker_body()
    request.return_value = body
    sampler.sample_workers('owner', M)
    body['at'] = datetime.fromtimestamp(M+62, timezone.utc).isoformat()
    body['workers'][0].update(tokens_io_total=160, tokens_cache_total=25,
                              tokens_by_model={'model-a': [140, 25]})
    sampler.clock = lambda: M+62
    sampler.sample_workers('owner', M+60)
    with sqlite3.connect(st.path) as c:
        rows = dict(c.execute("SELECT metric,value FROM minutes WHERE gateway='worker-test' AND minute=?", (M,)))
    assert rows == {'tokens_io': 60, 'tokens_cache': 5,
                    'tokens_io:model-a': 50, 'tokens_io:unreported': 10,
                    'tokens_cache:model-a': 5, 'tokens_cache:unreported': 0}
    assert request.call_count == 2
    assert request.call_args.args[-1] == '/v1/workers/usage'
    assert not (tmp_path/'state.db').exists()


@pytest.mark.parametrize('change', [
    {'status': 'offline'}, {'last_seen_at': '2000-01-01T00:00:00+00:00'},
    {'runs_reporting_usage': 0}, {'runs_reporting_usage': False}])
def test_unmeasured_workers_remain_missing(tmp_path, monkeypatch, change):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    body = worker_body(); body['workers'][0].update(change)
    request.return_value = body
    st.observe_token_counter = Mock()
    sampler.sample_workers('owner', M)
    st.observe_token_counter.assert_not_called()


@pytest.mark.parametrize('change', [
    {'tokens_io_total': -1}, {'tokens_cache_total': float('nan')},
    {'tokens_io_total': True}, {'tokens_by_model': None},
    {'tokens_by_model': {'bad': [1]}}, {'worker_id': ''}])
def test_malformed_worker_counters_write_nothing(tmp_path, monkeypatch, change):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    body = worker_body(); body['workers'][0].update(change)
    request.return_value = body
    st.observe_token_counter = Mock()
    with pytest.raises(ValueError): sampler.sample_workers('owner', M)
    st.observe_token_counter.assert_not_called()


@pytest.mark.parametrize('body', [worker_body(M-1000), {'at': '2027-01-15T08:00:02', 'workers': []},
                                  {'at': datetime.fromtimestamp(M+2, timezone.utc).isoformat()}])
def test_worker_stale_or_malformed_response_writes_nothing(tmp_path, monkeypatch, body):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    request.return_value = body
    st.observe_token_counter = Mock()
    with pytest.raises(ValueError): sampler.sample_workers('owner', M)
    st.observe_token_counter.assert_not_called()


def test_worker_outage_and_assignment_required(tmp_path, monkeypatch):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    request.side_effect = OSError('unavailable')
    st.observe_token_counter = Mock()
    with pytest.raises(OSError): sampler.sample_workers('owner', M)
    st.observe_token_counter.assert_not_called()
    request.reset_mock()
    (tmp_path/'throughput-aurora-source.json').unlink()
    sampler.sample_workers('owner', M)
    request.assert_not_called()


def test_tick_worker_sampling_survives_session_read_failure(tmp_path, monkeypatch):
    sampler, st, _, request = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(S, '_aurora_primary_enabled_for', lambda root: True)
    sampler.sample_aurora = Mock(side_effect=OSError('sessions unavailable'))
    sampler.sample_workers = Mock()
    sampler.sample_slots = Mock(); sampler.write_fleet_limit = Mock()
    sampler.tick()
    sampler.sample_workers.assert_called_once_with('owner', M)
