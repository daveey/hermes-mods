"""Aurora authority regressions: fake CP, real installed core fork classifier."""
import copy
import sqlite3
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from core_path import use_core


@pytest.fixture
def selection():
    name = 'account_usage_aurora_contract'
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / 'selection.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(name, None)


@pytest.fixture
def cp(monkeypatch, selection):
    module = ModuleType('hermes_cli.aurora_sessions')
    module.is_aurora_primary_enabled = Mock(return_value=True)
    module.profile_name_for_state_path = Mock(return_value='fixture-profile')
    module.rows = {
        'P': {'id': 'P', 'end_reason': 'compression'},
        'A': {'id': 'A', 'parent_session_id': 'P'},
    }
    module.get_session = Mock(side_effect=lambda sid, **kw: copy.deepcopy(module.rows.get(sid)))
    module.list_child_sessions = Mock(side_effect=lambda sid, **kw: [copy.deepcopy(row)
        for row in module.rows.values() if row.get('parent_session_id') == sid])
    monkeypatch.setitem(sys.modules, module.__name__, module)
    try:
        import hermes_cli
    except ImportError:
        hermes_cli = ModuleType('hermes_cli')
        monkeypatch.setitem(sys.modules, 'hermes_cli', hermes_cli)
    monkeypatch.setattr(hermes_cli, 'aurora_sessions', module, raising=False)
    # A stale legacy database must never be consulted in primary mode.
    module.sqlite_open = Mock(side_effect=AssertionError('legacy read'))
    monkeypatch.setattr(sqlite3, 'connect', module.sqlite_open)
    return module


@pytest.fixture
def projected_cp(cp):
    # Load the actual core converter; replace only its CP transport below.
    use_core()
    import importlib
    spec = importlib.util.find_spec('hermes_cli')
    converter_path = Path(next(iter(spec.submodule_search_locations))) / 'aurora_sessions.py'
    if not converter_path.exists():
        pytest.skip('Aurora converter unavailable on this core')
    converter_spec = importlib.util.spec_from_file_location('real_aurora_projection', converter_path)
    converter = importlib.util.module_from_spec(converter_spec)
    converter_spec.loader.exec_module(converter)
    def project(row):
        return converter.aurora_session_to_desktop_row(copy.deepcopy(row), full=True)
    cp.get_session.side_effect = lambda sid, **kw: project(cp.rows[sid]) if sid in cp.rows else None
    cp.list_child_sessions.side_effect = lambda sid, **kw: [project(row)
        for row in cp.rows.values() if row.get('parent_session_id') == sid]
    return cp


@pytest.mark.parametrize('marker', ['_branched_from', '_reset_from', '_delegate_from'])
@pytest.mark.parametrize('encoding', ['object', 'string', 'metadata'])
@pytest.mark.parametrize('target', ['P', 'older'])
def test_real_projection_marker_binding(selection, projected_cp, tmp_path, marker, encoding, target):
    import json
    cfg = {marker: target}
    projected_cp.rows['A']['metadata'] = ({marker: target} if encoding == 'metadata' else {
        'model_config': json.dumps(cfg) if encoding == 'string' else cfg})
    if marker == '_delegate_from' and encoding == 'metadata':
        # The desktop projection loses the binding. Reject, never invent one
        # from is_internal_child (which also describes inherited delegates).
        with pytest.raises(selection.SelectionRejected, match='delegate binding'):
            selection._continuation_chains(tmp_path, ['A'])
    else:
        expected = ['A'] if target == 'P' else ['A', 'P']
        assert selection._continuation_chains(tmp_path, ['A']) == {'A': expected}


@pytest.mark.parametrize('marker', ['_branched_from', '_reset_from'])
def test_real_projection_fork_owner(selection, projected_cp, tmp_path, marker):
    import json
    import threading
    from types import SimpleNamespace
    projected_cp.rows['A']['metadata'] = {'model_config': json.dumps({marker: 'P'})}
    agent = SimpleNamespace(session_id='A', provider='fixture', model='fixture', base_url='https://example.com')
    record = {'agent': agent, 'session_key': 'A', 'source': 'desktop', 'profile_home': tmp_path}
    server = SimpleNamespace(_sessions={'runtime': record}, _sessions_lock=threading.RLock(), _hermes_home=tmp_path)
    assert selection.resolve_owner('runtime', profile_home=tmp_path, server=server).conversation_id == 'A'


def test_real_delegate_insert_rejects_lost_binding(selection, projected_cp, tmp_path):
    _session_insert_metadata = pytest.importorskip("hermes_state_sessions_aurora")._session_insert_metadata
    metadata = _session_insert_metadata(git_repo_root=None, user_id=None, session_key=None,
        chat_id=None, chat_type=None, thread_id=None, display_name=None, model_config={'_delegate_from': 'P'})
    assert metadata == {'_delegate_from': 'P'}
    projected_cp.rows['A'].update(source='subagent', metadata=metadata)
    with pytest.raises(selection.SelectionRejected, match='delegate binding'):
        selection._continuation_chains(tmp_path, ['A'])


def test_top_level_marker_does_not_erase_config_binding(selection, cp, tmp_path):
    cp.rows['A'].update(model_config={'_branched_from': 'P'}, _branched_from='older')
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A']}


def test_unique_continuation(selection, cp, tmp_path):
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A', 'P']}
    cp.list_child_sessions.assert_called_once()
    assert cp.get_session.call_args.kwargs['profile_name'] == 'fixture-profile'


@pytest.mark.parametrize('marker', ['_branched_from', '_reset_from', '_delegate_from'])
def test_desktop_top_level_fork_stays_distinct(selection, cp, tmp_path, marker):
    cp.rows['B'] = {'id': 'B', 'parent_session_id': 'P', marker: 'P'}
    assert selection._continuation_chains(tmp_path, ['A', 'B']) == {
        'A': ['A', 'P'], 'B': ['B']}


def test_inherited_marker_is_not_a_fork(selection, cp, tmp_path):
    cp.rows['A']['_branched_from'] = 'older-ancestor'
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A', 'P']}


def test_ambiguous_siblings_rejected(selection, cp, tmp_path):
    cp.rows['B'] = {'id': 'B', 'parent_session_id': 'P'}
    with pytest.raises(selection.SelectionRejected, match='ambiguous compression'):
        selection._continuation_chains(tmp_path, ['A'])


@pytest.mark.parametrize('operation', ['is_aurora_primary_enabled', 'profile_name_for_state_path',
                                      'get_session', 'list_child_sessions'])
def test_cp_outage_never_uses_legacy(selection, cp, tmp_path, operation):
    (tmp_path / 'state.db').touch()
    getattr(cp, operation).side_effect = RuntimeError('CP offline')
    with pytest.raises(selection.SelectionRejected, match='metadata is unavailable'):
        selection._continuation_chains(tmp_path, ['A'])
    cp.sqlite_open.assert_not_called()


@pytest.mark.parametrize('config', ['{bad', '[]', 'null', 'false', 42])
def test_bad_continuation_config_rejected(selection, cp, tmp_path, config):
    cp.rows['A']['model_config'] = config
    with pytest.raises(selection.SelectionRejected, match='metadata is unreadable'):
        selection._continuation_chains(tmp_path, ['A'])


def test_sibling_config_must_be_readable(selection, cp, tmp_path):
    cp.rows['B'] = {'id': 'B', 'parent_session_id': 'P', 'model_config': '{bad'}
    with pytest.raises(selection.SelectionRejected, match='metadata is unreadable'):
        selection._continuation_chains(tmp_path, ['A'])


def mirror_session():
    return {'session_key': 'A', '_metadata_mirror': {'provider': 'fixture', 'model': 'model'}}


def test_mirror_success(selection, cp, tmp_path):
    cp.rows['A'].update(model='model', model_config={
        'provider': 'fixture', 'base_url': 'https://example.com'})
    agent = selection._mirror_route(tmp_path, mirror_session())
    assert (agent.session_id, agent.provider, agent.base_url) == ('A', 'fixture', 'https://example.com')


@pytest.mark.parametrize('bad', ['{bad', '[]', 'null', False, 42])
def test_mirror_malformed_config_is_rejected(selection, cp, tmp_path, bad):
    (tmp_path / 'state.db').touch()
    cp.rows['A'].update(model='model', model_config=bad)
    with pytest.raises(selection.SelectionRejected):
        selection._mirror_route(tmp_path, mirror_session())
    cp.sqlite_open.assert_not_called()


@pytest.mark.parametrize('operation', ['is_aurora_primary_enabled', 'profile_name_for_state_path', 'get_session'])
def test_mirror_outage_never_uses_legacy(selection, cp, tmp_path, operation):
    (tmp_path / 'state.db').touch()
    getattr(cp, operation).side_effect = RuntimeError('CP offline')
    with pytest.raises(selection.SelectionRejected, match='metadata is unavailable'):
        selection._mirror_route(tmp_path, mirror_session())
    cp.sqlite_open.assert_not_called()


def test_cycle_rejected(selection, cp, tmp_path):
    cp.rows['P'].update(parent_session_id='A')
    cp.rows['A']['end_reason'] = 'compression'
    with pytest.raises(selection.SelectionRejected, match='ambiguous'):
        selection._continuation_chains(tmp_path, ['A'])


def test_primary_disabled_retains_sqlite_free_behavior(selection, cp, tmp_path):
    cp.is_aurora_primary_enabled.return_value = False
    with pytest.raises(selection.SelectionRejected, match='Aurora session metadata is required'):
        selection._continuation_chains(tmp_path, ['A'])
    cp.get_session.assert_not_called()
    cp.sqlite_open.assert_not_called()


def test_full_sibling_page_rejected(selection, cp, tmp_path):
    for i in range(99):
        cp.rows[str(i)] = {'id': str(i), 'parent_session_id': 'P', '_branched_from': 'P'}
    with pytest.raises(selection.SelectionRejected, match='ambiguous compression'):
        selection._continuation_chains(tmp_path, ['A'])


def test_noncompression_parent_is_not_an_alias(selection, cp, tmp_path):
    cp.rows['P']['end_reason'] = 'reset'
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A']}
    cp.list_child_sessions.assert_not_called()


def test_tool_child_is_distinct(selection, cp, tmp_path):
    cp.rows['A']['source'] = 'tool'
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A']}


def test_mirror_mismatch_rejected(selection, cp, tmp_path):
    cp.rows['A'].update(model='other', model_config={
        'provider': 'fixture', 'base_url': 'https://example.com'})
    with pytest.raises(selection.SelectionRejected, match='route is changing'):
        selection._mirror_route(tmp_path, mirror_session())


def test_old_core_without_aurora(selection, cp, monkeypatch, tmp_path):
    import hermes_cli
    monkeypatch.delattr(hermes_cli, 'aurora_sessions', raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', None)
    with pytest.raises(selection.SelectionRejected, match='Aurora session metadata is required'):
        selection._continuation_chains(tmp_path, ['A'])
    cp.sqlite_open.assert_not_called()
