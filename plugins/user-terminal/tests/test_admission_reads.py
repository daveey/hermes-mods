"""Routed retries use bounded read-only supported APIs, and no producer write.

The removed inline-ingress equivalence oracle is retained in the baseline evidence;
current core has no inline admission implementation against which to run it.
"""
import json
import os
import sqlite3
from pathlib import Path

import pytest

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable
from test_closed_asks import ut

comp = ut._completion_module()
SID_ROUTED, SID_LOCAL = 'routed-session', 'local-session'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    monkeypatch.setattr(ut, 'max_wait_minutes', lambda: 120)
    monkeypatch.setattr(ut, 'reattach_grace_minutes', lambda: 10)
    from hermes_cli import plugins
    monkeypatch.setattr(plugins, '_published_gateway_message_injector', None)
    return tmp_path


def make_store(home):
    from persistence_assembly import open_persistence, profile_scope
    from persistence.conversation.sessions import NewSession
    with open_persistence(profile_scope(home=home)) as db:
        db.sessions.create(NewSession(session_id=SID_ROUTED, source='telegram', session_key='agent:main:telegram:dm:1'))
        db.sessions.create(NewSession(session_id=SID_LOCAL, source='tui'))


def route(home, sid):
    con = sqlite3.connect(home / 'state.db')
    con.execute('UPDATE sessions SET session_key = ? WHERE id = ?', ('agent:main:telegram:dm:9', sid))
    con.commit()
    con.close()


def count_opens(monkeypatch):
    from contextlib import contextmanager
    import persistence_assembly as assembly
    real, opens = assembly.open_persistence_reader, []
    @contextmanager
    def counted(profile_home):
        with real(profile_home) as reader:
            assert reader.read_only
            opens.append(str(profile_home))
            yield reader
    monkeypatch.setattr(assembly, 'open_persistence_reader', counted)
    from hermes_cli import plugin_completions
    monkeypatch.setattr(plugin_completions, 'open_persistence_reader', counted)
    return opens


def expire_backoff(job):
    path = job / 'completion-pending.json'
    state = json.loads(path.read_text())
    state['next_at'] = 0
    path.write_text(json.dumps(state))


@pytest.mark.parametrize('entry', ['sweep', 'watch_once'])
def test_routed_retry_bounds_supported_store_reads_per_attempt(home, monkeypatch, entry):
    make_store(home)
    job = ut.create_job('true', 'routed fixture', str(home), owner={'kind': 'session', 'session_id': SID_ROUTED})
    (job / 'output.log').write_text('routed result')
    ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    opens = count_opens(monkeypatch)
    run = ut.sweep_jobs if entry == 'sweep' else (lambda: ut.watch_once(job, {}))
    for attempt in (1, 2, 3):
        run()
        pending = json.loads((job / 'completion-pending.json').read_text())
        # Every attempt still reaches core and still fails/backs off as before.
        assert pending['attempts'] == attempt
        assert (pending['kind'], pending['reason']) == ('transient', 'gateway_unavailable')
        assert not (job / 'completion-receipt.json').exists()
        # Public readback, inline/routed classification, public admission readback.
        # Each is read-only and explicitly scoped; the plugin cannot borrow owner internals.
        assert len(opens) == 3 * attempt
        run()  # inside the backoff: no core access at all
        assert len(opens) == 3 * attempt
        expire_backoff(job)



@pytest.mark.parametrize('sid, expected', [(SID_ROUTED, None), ('missing-session', 'missing'), (SID_LOCAL, 'blocked')])
def test_profile_classification_is_read_only_and_exact(home, monkeypatch, sid, expected):
    from contextlib import closing
    make_store(home)
    # Independent raw-row oracle catches unexpected writes, including admissions.
    def snapshot():
        with closing(sqlite3.connect(home / 'state.db')) as con:
            return tuple(con.iterdump())
    before = snapshot()
    opens = count_opens(monkeypatch)
    payload = {'session_id': sid, 'identity': '["user-terminal","j","final"]', 'text': 'result'}
    if expected == 'blocked':
        with pytest.raises(comp.Blocked, match='producer_ingress_unavailable'):
            comp.admit_producer(payload, home)
    else:
        result = comp.admit_producer(payload, home)
        assert result is None if expected is None else result['status'] == expected
    assert snapshot() == before
    assert opens == [str(home)] * (1 if expected == 'missing' else 2)

def test_unavailable_store_is_not_missing_and_does_not_create(home):
    from hermes_cli.plugin_completions import RoutedCompletionRefusal
    payload = {'session_id': 'absent', 'identity': '["user-terminal","j","final"]', 'text': 'result'}
    with pytest.raises(RoutedCompletionRefusal, match='storage_unavailable'):
        comp.admit_producer(payload, home)
    assert not (home / 'state.db').exists()
