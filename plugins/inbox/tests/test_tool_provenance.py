"""Registered tool provenance branch; real storage with only filing isolated."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1]
ASK = {'interaction': 'approval', 'why_human': 'Publication changes owner policy', 'action': 'Approve publication'}
PAYLOAD = {'title': 'Review publication', 'body': 'Evidence', 'accept_prompt': 'Publish', 'ask': ASK}


def entry(monkeypatch):
    spec = importlib.util.spec_from_file_location('_inbox_provenance_test', HERE / '__init__.py')
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    handlers = {}
    plugin.register(SimpleNamespace(register_tool=lambda **kw: handlers.update({kw['name']: kw['handler']}),
                                    register_hook=lambda *a: None, register_cli_command=lambda *a, **kw: None))
    monkeypatch.setattr(plugin.store_module(), 'kanban_task_creator', lambda **kw: 'fixture-refusal-owner')
    return plugin, handlers['inbox_post']


@pytest.mark.needs_core
@pytest.mark.parametrize('row_state', ['missing', 'unreadable'])
def test_unknown_session_without_poster_refuses_before_storage(tmp_path, monkeypatch, row_state):
    plugin, handle = entry(monkeypatch)
    from hermes_state import SessionDB
    if row_state == 'unreadable':
        def unreadable(self, sid):
            raise OSError('fixture unreadable session')
        monkeypatch.setattr(SessionDB, 'get_session', unreadable)
    result = json.loads(handle(PAYLOAD, session_id='no-session-row'))
    assert result['posted'] is False
    assert result['reason'] == 'poster_unknown', result
    assert 'session row' in result['error'] and 'registered poster' in result['error']
    assert not (tmp_path / 'inbox' / 'inbox.db').exists()
    [event] = [json.loads(line) for line in (tmp_path / 'inbox' / 'refusals.jsonl').read_text().splitlines()]
    assert event['reason'] == 'poster_unknown'
    assert not (event['poster'] or '').startswith('agent')


@pytest.mark.needs_core
@pytest.mark.parametrize('case', ['isolation', 'junk', 'empty'])
def test_unknown_provenance_preserves_earlier_side_effect_free_guards(tmp_path, monkeypatch, case):
    plugin, handle = entry(monkeypatch)
    monkeypatch.setattr(plugin, '_poster_for', lambda sid: (None, None))
    calls = []
    monkeypatch.setattr(plugin.store_module(), 'kanban_task_creator', lambda **kw: calls.append(kw))
    home = tmp_path
    payload = dict(PAYLOAD)
    if case == 'isolation':
        # This is a fixture HOME, never the runner's actual home.
        monkeypatch.setenv('HOME', str(tmp_path))
        home = tmp_path / '.hermes'
        monkeypatch.setenv('HERMES_HOME', str(home))
    elif case == 'junk':
        payload['title'] = 'TEST: e2e routing probe'
    else:
        payload['title'] = '  '
    result = json.loads(handle(payload, session_id='no-session-row'))
    assert result['posted'] is False
    if case == 'isolation':
        assert result['reason'] == 'test_isolation', result
    elif case == 'junk':
        assert result['error'].startswith('JunkPost:'), result
    else:
        assert result['error'] == 'ValueError: title is required', result
    assert calls == []
    assert not (home / 'inbox' / 'refusals.jsonl').exists()
    assert not (home / 'inbox' / 'inbox.db').exists()


@pytest.mark.needs_core
def test_unknown_provenance_refusal_uses_normalized_bounded_fields(tmp_path, monkeypatch):
    plugin, handle = entry(monkeypatch)
    calls = []
    monkeypatch.setattr(plugin, '_poster_for', lambda sid: (None, None))
    monkeypatch.setattr(plugin.store_module(), 'kanban_task_creator', lambda **kw: calls.append(kw))
    st = plugin.store_module()
    result = json.loads(handle({**PAYLOAD, 'title': '  Review   publication  ',
                               'body': 'x' * 500_000, 'accept_prompt': 'p' * 500_000},
                              session_id='no-session-row'))
    assert result['reason'] == 'poster_unknown', result
    [event] = [json.loads(line) for line in (tmp_path / 'inbox/refusals.jsonl').read_text().splitlines()]
    assert event['title'] == 'Review publication'
    assert event['body'] == 'x' * st.MAX_BODY
    assert event['accept_prompt'] == 'p' * st.MAX_PROMPT
    assert len(calls) == 1
    assert len(calls[0]['body']) < st.MAX_BODY + st.MAX_PROMPT + 500
    assert not (tmp_path / 'inbox/inbox.db').exists()


@pytest.mark.needs_core
@pytest.mark.parametrize('known', [False, True])
@pytest.mark.parametrize('poster', [None, 'cli', 'cron', 'unknown'])
@pytest.mark.parametrize('runtime', ['ordinary', 'cron', 'kanban'])
@pytest.mark.parametrize('ask', [None, ASK], ids=['no-ask', 'ask'])
def test_admission_matrix(tmp_path, monkeypatch, known, poster, runtime, ask):
    import os
    plugin, handle = entry(monkeypatch)
    monkeypatch.setattr(plugin, '_poster_for', lambda sid: ('cli', None) if known else (None, None))
    if runtime == 'cron':
        monkeypatch.setenv('HERMES_CRON_SESSION', '1')
    elif runtime == 'kanban':
        monkeypatch.setenv('HERMES_KANBAN_WORKER_TASK', 't_fixture')
    result = json.loads(handle({**PAYLOAD, 'poster': poster, 'ask': ask}, session_id='fixture-session'))
    expected = runtime == 'ordinary' and bool(ask) and (poster == 'cli' or (poster is None and known))
    assert result['posted'] is expected, result
    report = os.environ.get('INBOX_MATRIX_REPORT')
    if report:
        with open(report, 'a') as stream:
            stream.write(json.dumps({'case': [known, poster, runtime, bool(ask)], 'posted': result['posted'],
                                     'reason': result.get('reason')}) + '\n')


@pytest.mark.needs_core
@pytest.mark.parametrize('runtime', ['cron', 'kanban'])
def test_registered_runtime_bound_decision_poster_still_posts(tmp_path, monkeypatch, runtime):
    plugin, handle = entry(monkeypatch)
    if runtime == 'cron':
        monkeypatch.setenv('HERMES_CRON_SESSION', '1')
    else:
        monkeypatch.setenv('HERMES_KANBAN_WORKER_TASK', 't_fixture')
    reg = plugin.store_module().types_module().Registry(tmp_path, skill_dirs=[])
    reg.define('x-post', {'actions': [{'id': 'approve', 'kind': 'resolve'}]})
    result = json.loads(handle({'title': 'Choose publication wording', 'type': 'x-post', 'poster': 'cli'},
                               session_id='no-session-row'))
    assert result['posted'], result
    item = plugin.store_module().Inbox().get(result['session_id'])
    assert item['poster'] == runtime + ' · cli'

