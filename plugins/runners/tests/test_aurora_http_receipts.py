import io
import json
import sqlite3
from pathlib import Path
import urllib.error
import pytest
from plugins.runners import pg_client, receipts


def test_http_encoding_and_error_mapping(monkeypatch):
    seen = []
    def open_(req, timeout):
        seen.append((req, timeout))
        return io.BytesIO(b'{"ok":true}')
    monkeypatch.setattr(pg_client.urllib.request, 'urlopen', open_)
    cp = pg_client.RunnersCPClient('http://example.com/', 'test-token', 'test')
    assert cp.request('POST', '/path', payload={'x':1}, params={'q':'a b', 'none':None}) == {'ok':True}
    req, timeout = seen[0]
    assert req.full_url == 'http://example.com/path?q=a+b'
    assert req.get_header('Authorization') == 'Bearer test-token'
    assert json.loads(req.data) == {'x':1}
    def conflict(*args, **kwargs):
        raise urllib.error.HTTPError('http://example.com', 409, 'Conflict', {}, io.BytesIO(b'{"detail":"race"}'))
    monkeypatch.setattr(pg_client.urllib.request, 'urlopen', conflict)
    with pytest.raises(pg_client.CPHTTPError) as e:
        cp.request('GET', '/path')
    assert e.value.status == 409 and e.value.detail == 'race'


def test_missing_aurora_receipt_bridge_never_opens_stale_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '1')
    monkeypatch.setattr(Path, 'is_file', lambda p: False)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    result = receipts.verify_receipt('00000000-0000-4000-8000-000000000001', store_path=tmp_path/'actions.sqlite3', owner_profile='default', subject_names=['runner'])
    assert result['reason'] == 'receipt_store_unavailable'


def test_broken_receipt_bridge_never_falls_back(tmp_path, monkeypatch):
    import importlib.util
    from types import SimpleNamespace
    monkeypatch.setattr(Path, 'is_file', lambda p: True)
    class Loader:
        def exec_module(self, mod):
            raise RuntimeError('broken bridge')
    monkeypatch.setattr(importlib.util, 'spec_from_file_location', lambda *a: SimpleNamespace(loader=Loader()))
    monkeypatch.setattr(importlib.util, 'module_from_spec', lambda spec: SimpleNamespace())
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    with pytest.raises(sqlite3.OperationalError, match='receipt_bridge_unavailable'):
        receipts._ro_connect(tmp_path/'actions.sqlite3')


def _declining_bridge(monkeypatch, result=None):
    import importlib.util
    from types import SimpleNamespace
    real = Path.is_file
    monkeypatch.setattr(Path, 'is_file', lambda p: True if p.name == 'pg_bridge.py' else real(p))
    class Loader:
        def exec_module(self, mod):
            mod.open_user_steps_pg = lambda path, **kwargs: result
    monkeypatch.setattr(importlib.util, 'spec_from_file_location', lambda *a: SimpleNamespace(loader=Loader()))
    monkeypatch.setattr(importlib.util, 'module_from_spec', lambda spec: SimpleNamespace())


@pytest.mark.parametrize('primary,explicit_off', [(True, False), (False, False), (True, True)])
def test_named_profile_declining_bridge_checks_before_sqlite(tmp_path, monkeypatch, primary, explicit_off):
    from plugins.runners.tests.test_receipts import make_store, verify
    store = _profile_store(tmp_path, monkeypatch, name='testing')
    store.unlink()
    store = make_store(store.parent, ns=json.dumps(['install:test', 'testing']))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1' if primary else '0')
    if explicit_off:
        monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    _declining_bridge(monkeypatch)
    result = verify(store, profile='testing')
    assert result['verified'] is (not primary or explicit_off), result
    if primary and not explicit_off:
        assert result['reason'] == 'receipt_store_unavailable'
        assert result['authorized_operations'] == []


def test_successful_pg_bridge_returns_before_sqlite_guard(tmp_path, monkeypatch):
    store = _profile_store(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    pg = object()
    _declining_bridge(monkeypatch, result=pg)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('SQLite fallback'))
    assert receipts._ro_connect(store) is pg


def _no_bridge(monkeypatch):
    real = Path.is_file
    monkeypatch.setattr(Path, 'is_file', lambda p: False if p.name == 'pg_bridge.py' else real(p))


def _profile_store(tmp_path, monkeypatch, env_text=None, name='worker'):
    home, user = tmp_path / 'hermes', tmp_path / 'user'
    store = home / 'profiles' / name / 'user-steps' / 'actions.sqlite3'
    store.parent.mkdir(parents=True)
    sqlite3.connect(store).close()
    for k in ('HERMES_AURORA_USER_STEPS', 'HERMES_AURORA_STORES_FORCE', 'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES'):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(user))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: user))
    if env_text is not None:
        (store.parent.parent / '.env').write_text(env_text)
    _no_bridge(monkeypatch)
    return store


@pytest.mark.parametrize('where', ['process_env', 'profile_dotenv', 'root_dotenv'])
def test_named_profile_missing_bridge_fails_closed_with_aurora_primary(tmp_path, monkeypatch, where):
    store = _profile_store(tmp_path, monkeypatch, 'HERMES_AURORA_PRIMARY=1\n' if where == 'profile_dotenv' else None)
    if where == 'process_env':
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    if where == 'root_dotenv':
        (tmp_path / 'hermes' / '.env').write_text('HERMES_AURORA_STORES=true\n')
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    with pytest.raises(sqlite3.OperationalError, match='receipt_bridge_unavailable'):
        receipts._ro_connect(store)
    result = receipts.verify_receipt('00000000-0000-4000-8000-000000000001', store_path=store, owner_profile='worker', subject_names=['runner'])
    assert result['verified'] is False and result['reason'] == 'receipt_store_unavailable'


def test_named_profile_without_aurora_keeps_sqlite_control(tmp_path, monkeypatch):
    store = _profile_store(tmp_path, monkeypatch)
    con = receipts._ro_connect(store)
    con.close()
    explicit_off = _profile_store(tmp_path / 'off', monkeypatch, 'HERMES_AURORA_PRIMARY=1\n', name='other')
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    receipts._ro_connect(explicit_off).close()


def test_outside_live_path_keeps_sqlite_control_with_aurora_primary(tmp_path, monkeypatch):
    _profile_store(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    for rel in ('elsewhere/user-steps/actions.sqlite3', 'hermes/profiles/a/b/user-steps/actions.sqlite3'):
        outside = tmp_path / rel
        outside.parent.mkdir(parents=True)
        sqlite3.connect(outside).close()
        receipts._ro_connect(outside).close()
