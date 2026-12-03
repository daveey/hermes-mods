"""Current-core readers reject authority from retired sources."""

import pytest

from test_event_recovery import api_module
from test_feed import feedmod
from test_model import NOW, bundle, model


def test_retired_board_replica_has_no_inventory_or_writes(tmp_path):
    api = api_module()
    home = tmp_path / 'authorized'
    shadow = home / 'kanban' / 'sync-shadow' / 'default.db'
    ledger = home / 'kanban' / 'origin-ledger.db'
    shadow.parent.mkdir(parents=True)
    original = {shadow: b'old board artifact', ledger: b'old ledger artifact'}
    for path, contents in original.items():
        path.write_bytes(contents)
    context = api._home_context_mod().PanelHomeContext.from_authorized_home(
        home, lifecycle_generation='current', authorization_generation='current')
    reader = api.CoreReaders(home_context=context)
    assert reader.external_capture({'chat': {}}, include_inventory=True) == ({'chat': ()}, {})
    assert reader.snapshot_select_external({}, ['chat'], observed_at=NOW) == {'linked': [], 'done': []}
    assert reader.card('old-card', 'default') is None
    assert not set(original).intersection(reader.watch_paths())
    assert reader.publication_paths() == set()
    assert {p: p.read_bytes() for p in original} == original
    assert set(p for p in home.rglob('*') if p.is_file()) == set(original)


def test_retired_runtime_has_no_outcome_and_refuses_explicit_probing(tmp_path):
    api = api_module()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    assert reader.runtime_inputs('chat', ['chat']) == {'outcome_json': None, 'processes': []}
    assert reader.runtime_fingerprints({'chat': ['chat']}) == {'chat': None}
    assert not list(tmp_path.iterdir())

    context = api._home_context_mod().PanelHomeContext.from_authorized_home(
        tmp_path, lifecycle_generation='current', authorization_generation='current')
    reader = api.CoreReaders(home_context=context)
    with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter, match='panel_runtime_inputs'):
        reader.runtime_inputs('chat', ['chat'])


def test_session_state_snapshot_from_before_retirement_is_refused():
    feed = feedmod.Feed(None, emit=lambda _: None)
    with pytest.raises(ValueError, match='snapshot of this version'):
        feed.restore({'version': 1, 'epoch': 'old-session-state'})


def test_local_unverified_status_cannot_produce_an_ask_or_success():
    base = {'source': 'local-board', 'board': 'default', 'gateway': 'fixture',
            'profile': 'default', 'session': 'chat', 'title': 'Local card'}
    blocked = dict(base, id='blocked', status='blocked', block_kind='needs_input',
                   human_request={'question': 'Approve the operation?'})
    done = dict(base, id='done', status='done', completed_at=NOW)
    result = model.reduce_panel(bundle(blocked, done=[done], outcome_json=None), now=NOW)
    assert result['sections']['needs_you'] == result['sections']['done'] == []
    assert result['sections']['waiting'][0]['evidence_state'] == 'unknown'


def test_unqualified_refusal_cannot_assert_current_authority():
    row = {'id': 'card', 'status': 'ready', 'gateway': 'fixture', 'profile': 'default', 'board': 'default',
           'execution_observations': [
               {'version': 1, 'identity': {'kind': 'card', 'work_id': 'card', 'gateway': 'fixture',
                                          'profile': 'default', 'board': 'default'},
                'state': 'unknown', 'observed_at': NOW, 'valid_until': NOW + 30,
                'non_running_reason': {'disposition': 'blocked', 'freshness': 'current'}}]}
    assert model.diagnostic(row, NOW) is None


def test_qualified_refusal_uses_current_core_freshness_and_owner():
    pytest.importorskip('hermes_cli.execution_observations')
    coordinates = {'gateway': 'fixture', 'profile': 'default', 'board': 'default'}
    refusal = {'code': 'capacity', 'family': 'capacity', 'disposition': 'waiting',
               'actor': 'dispatcher', 'summary': 'Capacity pending', 'next_action': 'Wait for admission',
               'source_revision': 'v1', 'evidence_ref': 'hold:1', 'freshness': 'current',
               'observed_at': NOW - 5, 'valid_until': NOW + 10}
    observation = {'version': 1, 'state': 'unknown',
                   'identity': {**coordinates, 'kind': 'card', 'work_id': 'card', 'generation': 1},
                   'owner': {'gateway': 'fixture', 'profile': 'default'},
                   'source': 'kanban.card', 'source_revision': 'v1', 'evidence_refs': ['hold:1'],
                   'observed_at': NOW - 5, 'valid_until': NOW + 10, 'non_running_reason': refusal}
    row = {**coordinates, 'id': 'card', 'status': 'ready', 'execution_observations': [observation]}
    assert model.diagnostic(row, NOW) == refusal
    assert model.diagnostic(row, NOW + 11) is None
    assert model.diagnostic({**row, 'status': 'triage'}, NOW) is None
    observation['owner'] = {'gateway': 'foreign', 'profile': 'default'}
    assert model.diagnostic(row, NOW) is None


def test_retired_inputs_do_not_carry_across_in_process_reload(tmp_path):
    from test_feed import make

    old, _, _, _ = make()
    old.changes(['S1'])
    assert 'S1' in old.bundles
    api = api_module()
    current = feedmod.Feed(api.CoreReaders(state_db=tmp_path / 'state.db'), emit=lambda _: None)
    current.resume(old)
    assert current.epoch == old.epoch
    assert 'S1' in current.interest and 'S1' in current._retry
    assert 'S1' not in current.bundles
