"""Exercise production readers, with local engines guarded, not injected readers."""
import builtins
import sqlite3

import pytest

from test_event_recovery import api_module


@pytest.fixture
def no_local_engine(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ('state.db', 'kanban.db', 'hub.db')]
    for path in paths:
        path.write_bytes(b'retired local source')
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        if (name.split('.')[0] in {'persistence_assembly', 'hermes_state', 'tui_gateway'}
                or name == 'persistence.sqlite' or name.startswith('persistence.sqlite.')):
            pytest.fail(f'local engine import: {name}')
        return original_import(name, *args, **kwargs)

    def connect(*args, **kwargs):
        pytest.fail('local database opened')

    monkeypatch.setattr(builtins, '__import__', checked_import)
    monkeypatch.setattr(sqlite3, 'connect', connect)
    yield api_module().CoreReaders(state_db=paths[0])
    assert all(path.read_bytes() == b'retired local source' for path in paths)


def assert_session_refusal(reader, error):
    for read in (
        lambda: reader.lineage('chat'),
        lambda: reader._core_lineages({'chat': ['chat']}),
        lambda: reader.panel_stamps(['chat']),
        lambda: reader.decision_inputs('chat', ['chat']),
        lambda: reader.decision_inputs_many({'chat': ['chat']}),
        lambda: reader.runtime_inputs('chat', ['chat']),
    ):
        with pytest.raises(RuntimeError, match=error):
            read()


def test_opt_out_refuses_without_discovering_or_opening_local_sources(no_local_engine, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '0')
    reader = no_local_engine
    assert_session_refusal(reader, 'Aurora CP session')
    for read in (reader.linked, reader.done):
        with pytest.raises(RuntimeError, match='Aurora CP card membership'):
            read(['chat'])
    with pytest.raises(RuntimeError, match='Aurora CP card detail'):
        reader.card('card', 'default')
    assert reader.board_paths() == []
    assert reader.state_db() not in reader.watch_paths()


def test_no_session_engine_refuses_with_primary_enabled(no_local_engine, monkeypatch):
    import sys
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    parent = sys.modules.get('hermes_cli')
    if parent is not None:
        monkeypatch.delattr(parent, 'aurora_sessions', raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', None)
    assert_session_refusal(no_local_engine, 'Aurora CP session reader is unavailable')


def test_card_transport_outage_is_not_empty_membership_or_missing_card(no_local_engine, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'loopback-test')
    # Port 0 is never a listening service. Exercise the real client's transport,
    # also accepting policy denial when the test sandbox disallows sockets.
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:0')
    for read in (lambda: no_local_engine.linked(['chat']),
                 lambda: no_local_engine.done(['chat']),
                 lambda: no_local_engine.card('card', 'default')):
        with pytest.raises((OSError, RuntimeError), match=r'(?i)refused|connect|not permitted'):
            read()


def test_session_transport_outage_is_not_empty_lineage_or_membership(no_local_engine, monkeypatch):
    core = pytest.importorskip('hermes_cli.aurora_sessions')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'loopback-test')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:0')
    core.close_client()
    try:
        assert_session_refusal(no_local_engine, 'POST /v1/sessions/batch failed')
    finally:
        core.close_client()
