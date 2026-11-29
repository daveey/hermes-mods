"""Decision lane captures only admitted chats, with bounded source reads."""
import sqlite3
from types import SimpleNamespace

import pytest
from test_request_capture_batch import reader
from test_event_recovery import decision_feed


def test_batch_failure_closes_state_reader(tmp_path):
    r = reader(tmp_path)
    with sqlite3.connect(r.state_db()) as db:
        db.execute('CREATE TABLE unrelated(id TEXT)')
    r.require_scope = lambda name: None
    with pytest.raises(sqlite3.OperationalError):
        r.decision_inputs_many({'left': ['left']})
    assert not r._local.conns


def test_explicit_profile_capture_is_bound_and_errors_stay_per_chat(tmp_path):
    r = reader(tmp_path)
    r.home_context = SimpleNamespace(home=tmp_path)
    r._home_identity = lambda: {'install_id': 'installation', 'profile': 'other'}
    with sqlite3.connect(r.state_db()) as db:
        db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY, outcome_json TEXT)')
        db.executemany('INSERT INTO sessions VALUES (?, ?)', [('left', '{}'), ('right', '{}')])
    calls = []
    error = RuntimeError('unavailable')
    def capture(home, groups, **options):
        calls.append((home, groups, options))
        return {'left': error, 'right': []}
    r._user_step_api = lambda: SimpleNamespace(panel_requests_many=capture)
    result = r.decision_inputs_many({'left': ['left'], 'right': ['right']})
    assert result['left'] is error
    assert result['right'] == {'outcome_json': {}, 'requests': []}
    assert calls[0][2] == {'install_id': 'installation', 'profile': 'other', 'bound': True}


def test_batch_capture_cannot_overwrite_newer_request_decision():
    f, r, state, t = decision_feed()
    def capture(groups):
        state['outcome'] = {'v': 'newer'}
        f.refresh_decision('S1', readers=r)
        return {'S1': {'outcome_json': {'v': 'older'}, 'requests': []}}
    r.decision_inputs_many = capture
    r.stamp += 1
    f.refresh_decisions()
    assert f.bundles['S1']['bundle']['outcome_json'] == {'v': 'newer'}


def test_only_changed_chat_enters_capture():
    f, r, state, t = decision_feed()
    f.watch(['S1', 'S2'])
    f.tick()
    per_chat = {'S0': 1, 'S1': 1, 'S2': 1}
    r.decision_store_stamp = lambda: 1
    r.panel_stamps = lambda ids: {s: per_chat[s] for s in ids}
    f.refresh_decisions()
    calls = []
    def capture(groups):
        calls.append(groups)
        return {s: {'outcome_json': {}, 'requests': []} for s in groups}
    r.decision_inputs_many = capture
    per_chat['S2'] += 1
    r.stamp += 1
    f.refresh_decisions()
    assert calls == [{'S2': ['S2']}]


def test_decision_capture_batches_requests_and_closes_state(tmp_path):
    r = reader(tmp_path)
    with sqlite3.connect(r.state_db()) as db:
        db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY, outcome_json TEXT)')
        db.executemany('INSERT INTO sessions VALUES (?, ?)', [('left', '{"v":1}'), ('right', 'invalid')])
    calls = []

    def capture(home, scopes):
        assert not r._local.conns, 'state reader must close before other sources open'
        calls.append(scopes)
        return {s: [{'title': 'request'}] for s in scopes}

    r._user_step_api = lambda: SimpleNamespace(panel_requests_many=capture)
    r.require_scope = lambda name: None
    groups = {s: [s, 'parent'] for s in ('left', 'right', 'deleted')}
    result = r.decision_inputs_many(groups)
    assert result['left']['outcome_json'] == {'v': 1}
    assert result['right']['outcome_json'] == {}
    assert result['deleted'] == {'outcome_json': {}, 'requests': []}
    assert calls == [{s: groups[s] for s in ('left', 'right')}]
    assert not r._local.conns
    result['left']['requests'][0]['title'] = 'changed'
    assert result['right']['requests'][0]['title'] == 'request'


def test_decision_lane_batches_only_due_chats_and_retries_failures():
    f, r, state, t = decision_feed()
    calls = []
    def capture(groups):
        calls.append(groups)
        return {s: (RuntimeError('unavailable') if state['fail'] else
                    {'outcome_json': {'v': 9}, 'requests': []}) for s in groups}
    r.decision_inputs_many = capture
    f.refresh_decisions()
    assert calls == [], 'unchanged sources do not open a capture'
    state['fail'] = True
    r.stamp += 1
    f.refresh_decisions()
    assert len(calls) == 1
    assert 'S1' in f._decision_failures
    state['fail'] = False
    f.refresh_decisions()
    assert len(calls) == 2
    assert not f._decision_failures
    assert f.bundles['S1']['bundle']['outcome_json'] == {'v': 9}
    f.refresh_decisions()
    assert len(calls) == 2
