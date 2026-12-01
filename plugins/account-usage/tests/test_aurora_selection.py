"""Aurora authority regressions: fake CP, real installed core fork classifier."""
import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from core_path import use_core

use_core()
from hermes_state_messages import SessionMessagesMixin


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
    import hermes_cli
    monkeypatch.setattr(hermes_cli, 'aurora_sessions', module, raising=False)
    # A stale legacy database must never be consulted in primary mode.
    monkeypatch.setattr(selection, '_ro_connect', Mock(side_effect=AssertionError('legacy read')))
    return module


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


@pytest.mark.parametrize('operation', ['get_session', 'list_child_sessions'])
def test_cp_outage_never_uses_legacy(selection, cp, tmp_path, operation):
    (tmp_path / 'state.db').touch()
    getattr(cp, operation).side_effect = RuntimeError('CP offline')
    with pytest.raises(selection.SelectionRejected, match='metadata is unavailable'):
        selection._continuation_chains(tmp_path, ['A'])
    selection._ro_connect.assert_not_called()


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
    selection._ro_connect.assert_not_called()


def test_mirror_outage_never_uses_legacy(selection, cp, tmp_path):
    (tmp_path / 'state.db').touch()
    cp.get_session.side_effect = RuntimeError('CP offline')
    with pytest.raises(selection.SelectionRejected, match='metadata is unavailable'):
        selection._mirror_route(tmp_path, mirror_session())
    selection._ro_connect.assert_not_called()


def test_cycle_rejected(selection, cp, tmp_path):
    cp.rows['P'].update(parent_session_id='A')
    cp.rows['A']['end_reason'] = 'compression'
    with pytest.raises(selection.SelectionRejected, match='ambiguous'):
        selection._continuation_chains(tmp_path, ['A'])


def test_primary_disabled_retains_sqlite_free_behavior(selection, cp, tmp_path):
    cp.is_aurora_primary_enabled.return_value = False
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A']}
    cp.get_session.assert_not_called()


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


def test_old_core_without_aurora(selection, monkeypatch, tmp_path):
    import hermes_cli
    monkeypatch.delattr(hermes_cli, 'aurora_sessions', raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', None)
    assert selection._continuation_chains(tmp_path, ['A']) == {'A': ['A']}
