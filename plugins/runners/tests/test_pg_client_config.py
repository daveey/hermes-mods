"""Aurora enablement for runners follows the shared plugins/aurora_cp.py contract (fictional values)."""
import pytest

from plugins.runners import pg_client

ENV_KEYS = ('HERMES_AURORA_RUNNERS', 'HERMES_AURORA_STORES_FORCE', 'HERMES_AURORA_STORE_NAMESPACE',
            'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_CP_URL', 'HERMES_AURORA_CP_TOKEN',
            'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN', 'HERMES_HOME')


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    return tmp_path


def live_path(home):
    (home / 'runners').mkdir()
    return home / 'runners' / 'state.sqlite'


def test_without_a_token_aurora_is_not_enabled(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'true')
    assert pg_client.aurora_runners_config(live_path(home)) is None
    monkeypatch.setenv('HERMES_AURORA_RUNNERS', '1')  # explicit enable does not invent a credential either
    assert pg_client.aurora_runners_config(home / 'elsewhere.sqlite') is None


def test_token_from_environment_enables_live_path(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'true')
    monkeypatch.setenv('HERMES_CONTROL_PLANE_TOKEN', 'tok-env')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://cp.invalid:1/')
    assert pg_client.aurora_runners_config(live_path(home)) == ('http://cp.invalid:1', 'tok-env', 'default')


def test_token_file_uses_shared_parser_with_export_and_quotes(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'on')
    (home / 'aurora-cp.env').write_text(
        '# comment\nexport HERMES_AURORA_CP_TOKEN="tok-file"\nHERMES_AURORA_CP_URL=\'http://file.invalid:2\'\n')
    assert pg_client.aurora_runners_config(live_path(home)) == ('http://file.invalid:2', 'tok-file', 'default')


def test_environment_token_wins_over_files_and_dot_env_primary_flag_is_read(home):
    path = live_path(home)
    (home / '.env').write_text('export HERMES_AURORA_PRIMARY=1\nHERMES_CP_API_TOKEN=tok-dot\n')
    (home / 'aurora-cp.env').write_text('HERMES_AURORA_CP_TOKEN=tok-file\n')
    assert pg_client.aurora_runners_config(path)[1] == 'tok-file'
    import os
    os.environ['HERMES_AURORA_CP_TOKEN'] = 'tok-env'
    try:
        assert pg_client.aurora_runners_config(path)[1] == 'tok-env'
    finally:
        del os.environ['HERMES_AURORA_CP_TOKEN']


def test_opt_out_force_and_non_live_paths(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'tok')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'true')
    other = home / 'scratch' / 'state.sqlite'
    assert pg_client.aurora_runners_config(other) is None  # not the live path, not forced
    monkeypatch.setenv('HERMES_AURORA_STORES_FORCE', 'yes')
    assert pg_client.aurora_runners_config(other)[1] == 'tok'
    monkeypatch.setenv('HERMES_AURORA_RUNNERS', 'off')
    assert pg_client.aurora_runners_config(other) is None


def test_flags_and_token_names_are_the_shared_helpers_not_a_copy(home):
    shared = pg_client._shared()
    assert shared['TOKEN_KEYS'] == ('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN')
    for name in ('_TRUTHY', '_FALSY', '_DEFAULT_CP_URL', '_read_env_file', '_ENV_FILE_CACHE'):
        assert not hasattr(pg_client, name), name
