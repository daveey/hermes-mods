"""Aurora enablement for runners follows the shared plugins/aurora_cp.py contract (fictional values)."""
import pytest

from plugins.runners import pg_client

ENV_KEYS = ('HERMES_AURORA_RUNNERS', 'HERMES_AURORA_STORES_FORCE', 'HERMES_AURORA_STORE_NAMESPACE',
            'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_CP_URL', 'HERMES_AURORA_CP_TOKEN',
            'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN', 'HERMES_CONTROL_PLANE_URL', 'HERMES_HOME')


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    return tmp_path


def live_path(home):
    (home / 'runners').mkdir()
    return home / 'runners' / 'state.sqlite'


@pytest.mark.parametrize('primary', [None, '0', 'false'])
def test_retired_live_runner_path_without_primary_refuses_sqlite(home, monkeypatch, primary):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    if primary is not None:
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    with pytest.raises(pg_client.CPHTTPError, match='SQLite fallback refused'):
        pg_client.aurora_runners_config(live_path(home))


def test_primary_without_a_token_refuses_sqlite(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', 'true')
    with pytest.raises(pg_client.CPHTTPError, match='SQLite fallback refused'):
        pg_client.aurora_runners_config(live_path(home))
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


def test_request_retries_transient_connection_refused_and_503(monkeypatch):
    import io
    import json
    import urllib.error
    import urllib.request

    sleeps = []
    monkeypatch.setattr(pg_client.time, 'sleep', sleeps.append)

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode('utf-8')

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    attempts = []

    def fake_urlopen(req, timeout=None):
        attempts.append(req.full_url)
        if len(attempts) == 1:
            raise urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))
        if len(attempts) == 2:
            raise urllib.error.HTTPError(
                req.full_url, 503, 'Service Unavailable', hdrs={}, fp=io.BytesIO(b'{"detail":"restarting"}')
            )
        return _Resp({'ok': True})

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    client = pg_client.RunnersCPClient('http://cp.invalid:8780', 'tok', 'default')
    assert client.request('GET', '/v1/stores/runners/health') == {'ok': True}
    assert len(attempts) == 3
    assert sleeps == list(pg_client._RETRY_DELAYS[:2])


def test_request_does_not_retry_non_transient_http_400(monkeypatch):
    import io
    import urllib.error
    import urllib.request

    sleeps = []
    monkeypatch.setattr(pg_client.time, 'sleep', sleeps.append)
    calls = 0

    def fake_urlopen(req, timeout=None):
        nonlocal calls
        calls += 1
        raise urllib.error.HTTPError(
            req.full_url, 400, 'Bad Request', hdrs={}, fp=io.BytesIO(b'{"detail":"bad"}')
        )

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    client = pg_client.RunnersCPClient('http://cp.invalid:8780', 'tok', 'default')
    with pytest.raises(pg_client.CPHTTPError) as excinfo:
        client.request('POST', '/v1/stores/runners/repairs/records/query', payload={})
    assert excinfo.value.status == 400
    assert calls == 1
    assert sleeps == []

def test_primary_and_token_from_cp_file_only(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_TOKEN=offline-fixture\n')
    assert pg_client.aurora_runners_config(live_path(home)) == ('http://127.0.0.1:1', 'offline-fixture', 'default')

def test_primary_cannot_opt_back_into_retired_sqlite(home, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'offline-fixture')
    monkeypatch.setenv('HERMES_AURORA_RUNNERS', '0')
    assert pg_client.aurora_runners_config(live_path(home)) is not None


@pytest.mark.parametrize('primary,stores,force', [('0', None, '1'), (None, None, '1'), ('0', '1', None)])
def test_live_primary_requirement_composes_with_shared_flags(home, monkeypatch, primary, stores, force):
    path = live_path(home)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'offline-fixture')
    for key, value in [('HERMES_AURORA_PRIMARY', primary), ('HERMES_AURORA_STORES', stores),
                       ('HERMES_AURORA_STORES_FORCE', force)]:
        if value is not None:
            monkeypatch.setenv(key, value)
    if stores == '1':
        assert pg_client.aurora_runners_config(path) is not None
    else:
        with pytest.raises(pg_client.CPHTTPError, match='SQLite fallback refused'):
            pg_client.aurora_runners_config(path)


@pytest.mark.parametrize('env_primary', [None, '0'])
def test_shared_cp_file_precedence_retains_live_refusal(home, monkeypatch, env_primary):
    path = live_path(home)
    (home / '.env').write_text('HERMES_AURORA_PRIMARY=0\nHERMES_AURORA_CP_TOKEN=dot-token\n')
    (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_TOKEN=cp-token\n')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    if env_primary is not None:
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', env_primary)
        with pytest.raises(pg_client.CPHTTPError, match='SQLite fallback refused'):
            pg_client.aurora_runners_config(path)
    else:
        assert pg_client.aurora_runners_config(path) == ('http://127.0.0.1:1', 'cp-token', 'default')

