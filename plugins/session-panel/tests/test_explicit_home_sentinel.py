"""Paired explicit-home readers fail closed with a poisoned process home."""
from __future__ import annotations

import json

import pytest

import test_explicit_home_acquisition as helpers

api, worlds, tripwires = helpers.api, helpers.worlds, helpers.tripwires
ctx_for = helpers.ctx_for


def test_paired_readers_ignore_unreadable_process_home(api, worlds, tripwires, monkeypatch, tmp_path):
    home = worlds['explicit']
    reader = api.CoreReaders(home_context=ctx_for(home))
    sentinel = tmp_path / 'not-a-home'
    sentinel.write_text('Not a directory: any ambient store lookup must fail')
    monkeypatch.setenv('HERMES_HOME', str(sentinel))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(sentinel))
    monkeypatch.setenv('HERMES_HUB_STATE', str(sentinel))
    try:
        refusal = api._home_context_mod().UnsupportedHomeAdapter
        with pytest.raises(refusal, match='user_steps'):
            reader.user_step_requests('chat', ['chat'])
        assert reader.linked(['chat'])
        detail = reader.card(worlds['task_id'], 'default')['detail']
        assert detail['queue_unavailable']['state'] == 'unavailable'
        assert detail['task']['title'] == 'EXPLICIT-DATA'
        with pytest.raises(refusal, match='user_steps'):
            reader.decision_inputs('chat', ['chat'])
        partial = reader.panel_inputs('chat', ['chat'])
        assert partial['requests'] == [] and partial['outcome_json'] is None
        assert 'aurora asks unavailable: explicit-home user_steps adapter unavailable' in partial['input_errors']
        assert reader.unavailable_seen() == frozenset({'user_steps'})
        assert 'chat' in reader.reconcile_sources(['chat'])
        assert tripwires == []
    finally:
        reader.release()


@pytest.mark.parametrize('config', ['[1,2]', 'kanban: [unterminated', '{"kanban": []}',
                                    '{"kanban":{"sync":[]}}', '{"kanban":{"sync":{"enabled":"yes"}}}',
                                    '{"kanban":{"sync":{"interval_seconds":-1}}}'])
def test_malformed_explicit_config_never_disables_sources(api, worlds, config):
    home = worlds['explicit']
    (home / 'config.yaml').write_text(config)
    with pytest.raises(Exception):
        api._explicit_home_mod().parse_home_sync_config(home)


def test_missing_config_is_optional_but_unreadable_is_not(api, worlds):
    home = worlds['explicit']
    config = home / 'config.yaml'
    config.unlink(missing_ok=True)
    assert api._explicit_home_mod().parse_home_sync_config(home) == {}
    config.mkdir()
    with pytest.raises(OSError):
        api._explicit_home_mod().parse_home_sync_config(home)


def test_explicit_board_selection_and_outside_store_refusal(api, worlds):
    home = worlds['explicit']
    (home / 'config.yaml').write_text(json.dumps({'kanban': {'sync': {'boards': []}}}))
    reader = api.CoreReaders(home_context=ctx_for(home))
    try:
        assert reader.boards() == [('default', home / 'kanban.db')]
        with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter):
            reader.conn(worlds['ambient'] / 'state.db')
    finally:
        reader.release()
