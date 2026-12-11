"""Routed retries use bounded read-only supported APIs, and no producer write.

The removed inline-ingress equivalence oracle is retained in the baseline evidence;
current core has no inline admission implementation against which to run it.
"""
import json
from uuid import uuid4
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable
from test_closed_asks import ut

comp = ut._completion_module()
SID_ROUTED = 'fixture-session'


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


@pytest.fixture
def routed_store(home, monkeypatch):
    """In-process CP observations at the assembly boundary, no local writer."""
    import persistence_assembly as assembly
    from hermes_cli import plugin_completions as api
    from persistence import AuthorityRefusal
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_PHYSICAL_OWNER', '1')
    routed, local = uuid4().hex, uuid4().hex
    scope = assembly.profile_scope(home=home)
    rows = {
        routed: SimpleNamespace(session_key='agent:main:telegram:dm:1'),
        local: SimpleNamespace(session_key=None),
    }
    completions = SimpleNamespace(
        capabilities=lambda: SimpleNamespace(producer_completions_v1=True),
        admit=Mock(side_effect=AuthorityRefusal('store_inline_owner_missing_or_expired')),
        get=Mock(side_effect=AssertionError('no receipt after refused admission')),
    )
    view = SimpleNamespace(scope=scope, read_only=True,
        sessions=SimpleNamespace(get=rows.get),
        lineage=SimpleNamespace(lineage=lambda sid: (sid,), tip=lambda sid: sid,
                                conversation_root=lambda sid: sid),
        bindings=SimpleNamespace(lineage_owner=lambda sid: sid, receipt=Mock(side_effect=AuthorityRefusal('not_found'))),
        admissions=SimpleNamespace(list=lambda **kwargs: []),
        completions=completions)

    @contextmanager
    def reader(target):
        assert target == home
        yield view

    @contextmanager
    def writer(target, *, physical):
        assert target == scope and physical
        yield SimpleNamespace(scope=scope, completions=completions)

    monkeypatch.setattr(assembly, 'store_location', lambda target: None if target == scope else pytest.fail('foreign scope'))
    monkeypatch.setattr(assembly, 'open_persistence_reader', reader)
    monkeypatch.setattr(api, 'open_persistence_reader', reader)
    monkeypatch.setattr(assembly, 'open_persistence', writer)
    return routed, local, completions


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
def test_routed_retry_bounds_supported_store_reads_per_attempt(home, routed_store, monkeypatch, entry):
    routed, _, completions = routed_store
    job = ut.create_job('true', 'routed fixture', str(home), owner={'kind': 'session', 'session_id': routed})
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
    completions.admit.assert_not_called()
    assert not (home / 'state.db').exists()



@pytest.mark.parametrize('kind', ['routed', 'missing', 'local'])
def test_profile_classification_is_read_only_and_exact(home, routed_store, monkeypatch, kind):
    routed, local, completions = routed_store
    sid = {'routed': routed, 'local': local, 'missing': uuid4().hex}[kind]

    opens = count_opens(monkeypatch)
    payload = {'session_id': sid, 'identity': json.dumps(['user-terminal', uuid4().hex, 'final']),
               'text': 'result'}
    if kind == 'local':
        from persistence import AuthorityRefusal
        with pytest.raises(AuthorityRefusal, match='store_inline_owner_missing_or_expired'):
            comp.admit_producer(payload, home)
    else:
        result = comp.admit_producer(payload, home)
        assert result is None if kind == 'routed' else result == {'status': 'missing', 'session_id': sid}
    assert completions.admit.call_count == (1 if kind == 'local' else 0)
    completions.get.assert_not_called()
    assert opens == [str(home)] * (1 if kind == 'missing' else 2)
    assert not (home / 'state.db').exists()


def test_disabled_store_is_not_missing_and_does_not_create(home, monkeypatch):
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    monkeypatch.delenv('HERMES_AURORA_SESSIONS', raising=False)
    (home / 'config.yaml').write_text('persistence:\n  provider: sqlite\n')
    from hermes_cli import plugin_completions as api
    def forbidden(**kwargs):
        pytest.fail('disabled backend must refuse before routed readback')
    monkeypatch.setattr(api, 'read_routed_completion', forbidden)
    payload = {'session_id': 'absent', 'identity': '["user-terminal","j","final"]', 'text': 'result'}
    with pytest.raises(comp.Blocked, match='producer_ingress_unavailable'):
        comp.admit_producer(payload, home)
    assert not (home / 'state.db').exists()
