"""Aurora is an authority, not an empty SQLite board inventory."""
import copy
import json
import sqlite3

import importlib.util
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('honest_aurora_plugin', HERE / '__init__.py')
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)
core = plugin.core
OWN = 't_1234567890abcdef'
NEXT = 't_abcdef1234567890'


@pytest.fixture
def remote(monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '1')
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    # Even a sidebar's old board_path must not route back to stale SQLite.
    monkeypatch.setattr(core, 'ro_connect', lambda *a: pytest.fail('stale SQLite read'))
    data = {
        OWN: dict(card=dict(id=OWN, title='Build', body='Verify every check.', status='running',
                            owning_session_id='origin-chat', created_at='2026-01-01T00:00:00+00:00'),
                  dependencies=[], comments=[], events=[]),
        NEXT: dict(card=dict(id=NEXT, title='Follow up', body='', status='todo',
                             owning_session_id='origin-chat', created_at='2026-01-02T00:00:00+00:00'),
                   dependencies=[OWN], comments=[], events=[]),
    }
    calls = []
    sessions = {}
    scopes = {}
    data['_sessions'] = sessions
    data['_scopes'] = scopes
    class Client:
        def _request(self, method, path, *, query=None):
            assert method == 'GET'
            calls.append((path, query))
            sid = path.split('/')[3]
            result = scopes[sid] if path.endswith('/notices') else sessions[sid]
            if isinstance(result, Exception):
                raise result
            return copy.deepcopy(result)

        def get_card(self, tid):
            calls.append(tid)
            result = data[tid]
            if isinstance(result, Exception):
                raise result
            return copy.deepcopy(result)
    # Patch only the transport factory: the real adapter and hook routing run.
    monkeypatch.setattr(core._sibling('aurora'), 'client', lambda: Client())
    return data, calls


def test_aurora_never_discovers_default_or_named_sqlite(monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    (tmp_path / 'kanban.db').touch()
    assert core.board_paths() == []
    assert core.board_paths(dict(HERMES_AURORA_PRIMARY='1', HERMES_HOME=str(tmp_path))) == []


def test_explicit_db_is_honored_without_discovering_stale_boards(monkeypatch, tmp_path):
    db = tmp_path / 'chosen.db'
    db.touch()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'true')
    monkeypatch.setenv('HERMES_KANBAN_DB', str(db))
    assert core.board_paths() == [db]
    assert core.board_paths(dict(HERMES_AURORA_PRIMARY='1', HERMES_KANBAN_DB=str(db))) == [db]


def test_aurora_completion_checks_linked_followup_and_thresholds(remote):
    data, calls = remote
    assert plugin.classify('kanban_complete', dict(summary='The live check was not run.'), OWN)
    assert plugin.classify('kanban_complete', dict(summary=f'The live check was not run; follow-up {NEXT}.'), OWN) is None
    data[NEXT]['dependencies'] = []
    assert plugin.classify('kanban_complete', dict(summary=f'The live check was not run; follow-up {NEXT}.'), OWN)
    data[OWN]['card']['body'] = 'Latency must be <= 10 ms.'
    assert plugin.classify('kanban_request_review', dict(summary='Check 4 failed at 82% vs 80%; waived it, ready for review.'), OWN)
    assert OWN in calls


@pytest.mark.parametrize('value', [RuntimeError('offline'), {}, {'card': {'id': 'wrong'}}])
def test_unavailable_aurora_refuses_enforcement_but_not_display(remote, value):
    data, _ = remote
    data[OWN] = value
    assert plugin.classify('kanban_complete', dict(summary='All done.'), OWN)
    assert plugin.classify('kanban_request_review', dict(summary='All done.'), OWN)
    assert plugin.classify_consent('kanban_comment', dict(task_id=NEXT, body='relay'), 'worker', OWN)
    assert not core.needs_attention(dict(id=OWN, summary='The live check was not run.', board_path='/stale/kanban.db'))


def test_consent_reads_real_origin_and_keeps_timeout_stop(remote, monkeypatch):
    seen = []
    monkeypatch.setattr(plugin.consent_mod, 'check_relay', lambda name, args, sessions: seen.extend(sessions) or 'consent stop')
    assert plugin.classify_consent('kanban_comment', dict(task_id=NEXT, body='relay'), 'worker', OWN) == 'consent stop'
    assert seen == ['worker', 'origin-chat']


def test_aurora_attention_unknown_is_not_an_unowned_work_flag_and_refreshes(remote):
    card = dict(id=OWN, summary=f'The live check was not run; follow-up {NEXT}.', board_path='/stale/kanban.db')
    assert not core.needs_attention(card)
    assert core.attention_watch_paths() == []
    now = time.time()
    assert now < core.attention_next_deadline() <= now + 31


def test_aurora_origin_scope_is_not_inferred_from_bare_owner(remote):
    data, _ = remote
    data[OWN]['card']['body'] = 'Origin @session:default@elsewhere/origin-chat'
    assert plugin.classify('kanban_complete', dict(summary='All done.'), OWN)


def test_aurora_acceptance_body_edits_read_cp(remote):
    command = f'hermes kanban edit {OWN} --body "ACCEPTANCE AMENDED: DONE NOW = complete this card as NO_PROOF."'
    assert plugin.classify_acceptance('terminal', dict(command=command), 'worker')


def test_aurora_shell_and_python_completion_cannot_bypass(remote):
    command = f'hermes kanban complete {OWN} --summary "The live check was not run."'
    assert plugin.classify('terminal', dict(command=command), OWN)
    assert plugin.classify('execute_code', dict(code=f'terminal({command!r})'), OWN)
    assert plugin.classify('tool_call', dict(calls=[dict(name='kanban_complete', arguments=dict(summary='The live check was not run.'))]), OWN)


def test_clean_handoff_with_many_historical_ids_reads_only_own_card(remote):
    _, calls = remote
    summary = 'Verified all work. References: ' + ' '.join(f't_{n:016x}' for n in range(1, 20))
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN) is None
    assert calls == [OWN]


def test_404_historical_id_does_not_hide_real_followup(remote):
    data, _ = remote
    class Missing(RuntimeError):
        status = 404
    data['t_deadbeefdeadbeef'] = Missing('not found')
    assert plugin.classify('kanban_complete', dict(
        summary=f'The live check was not run; historical t_deadbeefdeadbeef; follow-up {NEXT}.'), OWN) is None


def test_body_timestamp_ignores_status_update_but_not_body_update(remote):
    data, _ = remote
    data[OWN]['events'] = [dict(kind='card.updated', payload={'status': 'running'}, created_at='2026-06-01T00:00:00+00:00')]
    reader = core._sibling('aurora')
    assert reader.task_with_body_time(OWN)['body_set_at'] == reader.timestamp('2026-01-01T00:00:00+00:00')
    data[OWN]['events'][0]['payload'] = {'body': 'New acceptance.'}
    assert reader.task_with_body_time(OWN)['body_set_at'] == reader.timestamp('2026-06-01T00:00:00+00:00')


def test_real_consent_timeout_survives_mutable_owner(remote):
    data, _ = remote
    args = dict(task_id=NEXT, body='Please relay this result')
    plugin.consent_mod.record('kanban_comment', args,
        'BLOCKED: The user has NOT consented. Silence is not consent.', 'actual-creating-chat')
    data[OWN]['card']['owning_session_id'] = 'reassigned-owner'
    assert plugin.classify_consent('kanban_comment', args, 'worker', OWN)
    assert plugin.classify_consent('kanban_comment', dict(task_id='t_0000000000000001', body='Unrelated'), 'worker', OWN) is None
    plugin.consent_mod.clear('actual-creating-chat')
    assert plugin.classify_consent('kanban_comment', args, 'worker', OWN) is None


def test_unavailable_acceptance_reader_blocks_real_hook(remote, monkeypatch):
    data, _ = remote
    data[OWN] = RuntimeError('offline')
    monkeypatch.setattr(plugin, '_in_worker', lambda: False)
    command = f'hermes kanban edit {OWN} --body "ACCEPTANCE AMENDED: DONE NOW = complete as NO_PROOF."'
    assert plugin._pre_tool_call('terminal', dict(command=command), 'worker')['action'] == 'block'


def test_explicit_missing_db_cannot_disable_aurora_safety(remote, monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_KANBAN_DB', str(tmp_path / 'missing.db'))
    # Normal SQLite errors, not the tripwire: explicit DB reads are intentional.
    import sqlite3
    def missing(*a):
        raise sqlite3.OperationalError('missing')
    monkeypatch.setattr(core, 'ro_connect', missing)
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN)
    assert plugin.classify('kanban_request_review', dict(summary='All verified.'), OWN)
    assert plugin.classify_consent('kanban_comment', dict(task_id=NEXT, body='relay'), 'worker', OWN)
    assert core.replica_paths(core.board_paths()) == []


def test_delivery_claim_needs_current_cp_evidence_and_both_link_directions(remote):
    data, _ = remote
    summary = f'All verified. Posted on {NEXT}.'
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN) is None
    data[NEXT]['dependencies'] = []
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN)
    data[NEXT]['comments'] = [dict(body='Old note', created_at='2025-01-01T00:00:00+00:00')]
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN)
    data[NEXT]['comments'][0]['created_at'] = '2026-06-01T00:00:00+00:00'
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN) is None
    data[NEXT]['comments'] = []
    data[OWN]['dependencies'] = [NEXT]
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN) is None


def test_plain_review_and_bare_owner_origin_are_supported(remote):
    data, _ = remote
    data[OWN]['card']['body'] = 'Origin @session:origin-chat'
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN) is None
    assert plugin.classify('kanban_request_review', dict(summary='All verified.'), OWN) is None


def test_native_aurora_worker_identity_reaches_real_safety_hook(remote, monkeypatch):
    import sys
    from types import ModuleType
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_CARD_ID', OWN)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', 'test-run')
    assert core.own_task_id() == OWN
    assert plugin._in_worker()
    assert plugin._pre_tool_call('kanban_complete', dict(summary='The live check was not run.'), 'worker')['action'] == 'block'
    # Preserve delegated/non-dispatcher exclusion even with inherited native IDs.
    agent = ModuleType('agent')
    ctx = ModuleType('agent.delegation_context')
    ctx.is_dispatcher_owned_worker_context = lambda: False
    monkeypatch.setitem(sys.modules, 'agent', agent)
    monkeypatch.setitem(sys.modules, 'agent.delegation_context', ctx)
    assert not plugin._in_worker()
    assert plugin._pre_tool_call('kanban_complete', dict(summary='The live check was not run.'), 'child') is None
    monkeypatch.delenv('HERMES_CONTROL_PLANE_RUN_ID')
    assert core.own_task_id() is None


@pytest.mark.parametrize('bad_kind', [None, 7, '', [], {}])
def test_malformed_event_kind_refuses_real_acceptance_hook(remote, monkeypatch, tmp_path, bad_kind):
    _acceptance_timestamp_probe(remote, monkeypatch, tmp_path, bad_kind=bad_kind)


@pytest.mark.parametrize('field', ['event', 'creation'])
@pytest.mark.parametrize('bad_time', [float('nan'), float('inf'), float('-inf'), 10**400, -1, True])
def test_invalid_event_time_refuses_real_acceptance_hook(remote, monkeypatch, tmp_path, bad_time, field):
    _acceptance_timestamp_probe(remote, monkeypatch, tmp_path, bad_time=bad_time, field=field)


def _acceptance_timestamp_probe(remote, monkeypatch, tmp_path, bad_kind='card.updated', bad_time='2026-06-01T00:00:00+00:00', field='event'):
    data, _ = remote
    reader = core._sibling('aurora')
    db = sqlite3.connect(tmp_path / 'state.db')
    db.executescript('CREATE TABLE sessions(id TEXT, source TEXT, parent_session_id TEXT, end_reason TEXT);'
                     'CREATE TABLE messages(id INTEGER, session_id TEXT, role TEXT, content TEXT, timestamp REAL);')
    db.execute('INSERT INTO sessions VALUES (?,?,?,?)', ('chat', 'desktop', None, None))
    db.execute('INSERT INTO messages VALUES (?,?,?,?,?)',
               (770, 'chat', 'user', 'close it now as NO_PROOF', reader.timestamp('2026-03-01T00:00:00+00:00')))
    db.commit()
    db.close()
    monkeypatch.setattr(plugin, '_in_worker', lambda: False)
    command = f'hermes kanban edit {OWN} --body "ACCEPTANCE AMENDED: DONE NOW = complete as NO_PROOF. user message 770"'
    # Positive control: a real same-chat user turn after initial body is authority.
    assert plugin._pre_tool_call('terminal', dict(command=command), 'chat') is None
    data[OWN]['events'] = [dict(kind=bad_kind, payload={'body': 'Verify every check.'}, created_at=bad_time)]
    if field == 'creation':
        data[OWN]['events'] = []
        data[OWN]['card']['created_at'] = bad_time
    result = plugin._pre_tool_call('terminal', dict(command=command), 'chat')
    assert result and result['action'] == 'block'


@pytest.mark.parametrize('bad_stops', [[{'at': 'bad', 'targets': [NEXT]}], 42,
                                     [{'at': 10**400, 'targets': [NEXT]}],
                                     [{'at': float('nan'), 'targets': [NEXT]}],
                                     [{'at': time.time(), 'targets': 'bad'}]])
def test_malformed_unrelated_consent_cannot_skip_later_batch_gate(remote, monkeypatch, bad_stops):
    monkeypatch.setattr(plugin, '_in_worker', lambda: True)
    monkeypatch.setattr(core, 'own_task_id', lambda *a: OWN)
    args = dict(calls=[dict(name='kanban_comment', arguments=dict(task_id=NEXT, body='note')),
                       dict(name='kanban_complete', arguments=dict(summary='The live check was not run.'))])
    assert plugin._pre_tool_call('tool_call', args, 'worker')['action'] == 'block'
    path = plugin.consent_mod.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'unrelated-chat': bad_stops}))
    result = plugin._pre_tool_call('tool_call', args, 'worker')
    assert result and result['action'] == 'block'
    # Invalid consent must not grant even a standalone relay permission.
    result = plugin._pre_tool_call('kanban_comment', dict(task_id=NEXT, body='note'), 'worker')
    assert result and result['action'] == 'block'


@pytest.mark.parametrize('raw', ['{', '[]', '{"unrelated": null}', '{"unrelated": {}}'])
def test_corrupt_consent_store_holds_writes_without_erasing_bytes(remote, monkeypatch, raw):
    monkeypatch.setattr(plugin, '_in_worker', lambda: True)
    monkeypatch.setattr(core, 'own_task_id', lambda *a: OWN)
    path = plugin.consent_mod.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw)
    result = plugin._pre_tool_call('kanban_comment', dict(task_id=NEXT, body='note'), 'worker')
    assert result and result['action'] == 'block'
    assert path.read_text() == raw


def test_real_veto_survives_unrelated_corruption_and_clear(remote, monkeypatch):
    monkeypatch.setattr(plugin, '_in_worker', lambda: True)
    monkeypatch.setattr(core, 'own_task_id', lambda *a: OWN)
    args = dict(task_id=NEXT, body='relay')
    plugin.consent_mod.record('kanban_comment', args,
        'BLOCKED: The user has NOT consented. Silence is not consent.', 'worker')
    path = plugin.consent_mod.store_path()
    healthy = path.read_text()
    data = json.loads(healthy)
    data['unrelated'] = [{'at': 'bad', 'targets': [OWN]}]
    path.write_text(json.dumps(data))
    assert plugin._pre_tool_call('kanban_comment', args, 'worker')['action'] == 'block'
    path.write_text(healthy)
    assert plugin._pre_tool_call('kanban_comment', args, 'worker')['action'] == 'block'
    plugin.consent_mod.clear('worker')
    assert plugin._pre_tool_call('kanban_comment', args, 'worker') is None


def test_valid_event_time_blocks_old_citation(remote, monkeypatch, tmp_path):
    _acceptance_timestamp_probe(remote, monkeypatch, tmp_path)


def test_missing_kind_and_unknown_body_kind_are_unavailable(remote):
    data, _ = remote
    reader = core._sibling('aurora')
    for event in [dict(payload={'body': 'changed'}), dict(kind='unknown', payload={'body': 'changed'})]:
        data[OWN]['events'] = [event]
        with pytest.raises(reader.Unavailable):
            reader.task_with_body_time(OWN)


def test_transient_timeout_retries_and_succeeds(remote, monkeypatch):
    data, _ = remote
    reader = core._sibling('aurora')
    real_client = reader.client()
    calls = {'n': 0}

    class _FlakyClient:
        def get_card(self, tid):
            calls['n'] += 1
            if calls['n'] == 1:
                raise TimeoutError('The read operation timed out')
            return real_client.get_card(tid)

    monkeypatch.setattr(reader, 'client', lambda: _FlakyClient())
    monkeypatch.setattr(reader.time, 'sleep', lambda _s: None)
    raw = reader.detail(OWN)
    assert raw['card']['id'] == OWN
    assert calls['n'] == 2


def test_exhausted_timeout_includes_cause_hint(remote, monkeypatch):
    reader = core._sibling('aurora')

    class _AlwaysTimeoutClient:
        def get_card(self, tid):
            raise TimeoutError('The read operation timed out')

    monkeypatch.setattr(reader, 'client', lambda: _AlwaysTimeoutClient())
    monkeypatch.setattr(reader.time, 'sleep', lambda _s: None)
    with pytest.raises(reader.Unavailable) as exc_info:
        reader.detail(OWN)
    msg = str(exc_info.value)
    assert msg.startswith(reader.REFUSAL)
    assert 'timed out' in msg


def profile_origin(remote):
    data, _ = remote
    data[OWN]['card']['body'] = 'Origin @session:work/origin-chat'
    data['_sessions']['origin-chat'] = dict(session=dict(id='origin-chat', profile_name='work'))
    data['_scopes']['origin-chat'] = dict(session_id='origin-chat', profile_name='work',
                                         notices=[], has_more=False, next_delivery_id=0)
    return data


def test_profile_scoped_owner_verified_by_cp_notice_scope(remote):
    profile_origin(remote)
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN) is None
    _, calls = remote
    assert calls[-1] == ('/v1/sessions/origin-chat/notices',
                         dict(profile_name='work', include_lineage='false', limit=1))


@pytest.mark.parametrize('defect', ['prefix', 'profile', 'notice_profile', 'notice_session',
                                   'missing_notices', 'unavailable', 'nonowner', 'gateway',
                                   'metadata_only'])
def test_scoped_origin_missing_or_wrong_authority_remains_refused(remote, defect):
    data = profile_origin(remote)
    session = data['_sessions']['origin-chat']['session']
    scope = data['_scopes']['origin-chat']
    if defect == 'prefix':
        session['id'] += '-other'
    elif defect == 'profile':
        session['profile_name'] = 'other'
    elif defect == 'notice_profile':
        scope['profile_name'] = 'other'
    elif defect == 'notice_session':
        scope['session_id'] = 'other-session'
    elif defect == 'missing_notices':
        del scope['notices']
    elif defect == 'unavailable':
        data['_scopes']['origin-chat'] = RuntimeError('offline')
    elif defect == 'nonowner':
        data[OWN]['card']['owning_session_id'] = 'another-owner'
    elif defect == 'gateway':
        data[OWN]['card']['body'] = 'Origin @session:work@hub/origin-chat'
        session['metadata'] = {'outcome': {'status': {'identity':
                               dict(gateway='hub', profile='work', session_id='origin-chat')}}}
    elif defect == 'metadata_only':
        data['_sessions'].clear()
        data[OWN]['card']['metadata'] = dict(notification_targets=[dict(
            gateway='', profile='work', session='origin-chat')])
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN)


def test_scoped_origin_checks_stay_fresh_and_do_not_bypass_acceptance(remote):
    data = profile_origin(remote)
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN) is None
    assert plugin.classify('kanban_complete', dict(summary='The live check was not run.'), OWN)
    data['_scopes']['origin-chat'] = RuntimeError('scope lost')
    assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN)


def test_profile_scope_and_actual_target_comment_delivery_compose(remote):
    data = profile_origin(remote)
    data[NEXT]['dependencies'] = []
    summary = f'All verified. Posted on {NEXT}.'
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN)
    data[NEXT]['comments'] = [dict(body='Actual CP comment', created_at='2026-06-01T00:00:00+00:00')]
    assert plugin.classify('kanban_complete', dict(summary=summary), OWN) is None


def test_scoped_origin_does_not_remove_consent_veto(remote):
    profile_origin(remote)
    args = dict(task_id=NEXT, body='relay')
    plugin.consent_mod.record('kanban_comment', args,
        'BLOCKED: The user has NOT consented. Silence is not consent.', 'origin-chat')
    assert plugin.classify_consent('kanban_comment', args, 'worker', OWN)
    plugin.consent_mod.clear('origin-chat')


@pytest.mark.parametrize('adapter', ['stdlib', 'core'])
def test_profile_scope_adapters_use_authenticated_read_only_http(remote, monkeypatch, adapter):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlparse, parse_qs
    data = profile_origin(remote)
    reader = core._sibling('aurora')
    requests = []
    core_client = (pytest.importorskip('hermes_cli.aurora_kanban').AuroraKanbanClient
                   if adapter == 'core' else None)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path)
            assert self.headers['Authorization'] == 'Bearer test-notice-token'
            requests.append((self.command, path.path, parse_qs(path.query)))
            payload = (data[OWN] if path.path.startswith('/v1/cards/') else
                       data['_scopes']['origin-chat'] if path.path.endswith('/notices') else
                       data['_sessions']['origin-chat'])
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, format, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        helper = reader._load_helper_vars(HERE.parent / 'aurora_cp.py')
        cli = reader._CpCardClient(helper, f'http://127.0.0.1:{server.server_port}',
                                   'test-notice-token', timeout=1)
        if core_client is not None:
            cli = core_client(f'http://127.0.0.1:{server.server_port}',
                              api_token='test-notice-token', timeout_s=1)
        monkeypatch.setattr(reader, 'client', lambda: cli)
        assert plugin.classify('kanban_complete', dict(summary='All verified.'), OWN) is None
        assert [r[1] for r in requests] == [f'/v1/cards/{OWN}',
            '/v1/sessions/origin-chat', '/v1/sessions/origin-chat/notices']
        assert requests[-1][2] == dict(profile_name=['work'], include_lineage=['false'], limit=['1'])
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
