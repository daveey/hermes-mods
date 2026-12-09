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
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    result = receipts.verify_receipt('00000000-0000-4000-8000-000000000001', store_path=tmp_path/'actions.sqlite3', owner_profile='default', subject_names=['runner'])
    assert result['reason'] == 'receipt_bridge_unavailable'


@pytest.mark.parametrize('primary,explicit_off', [(True, False), (False, False), (True, True)])
def test_named_profile_checks_aurora_fence_before_sqlite(tmp_path, monkeypatch, primary, explicit_off):
    from plugins.runners.tests.test_receipts import make_store, verify
    store = _profile_store(tmp_path, monkeypatch, name='testing')
    store.unlink()
    store = make_store(store.parent, ns=json.dumps(['install:test', 'testing']))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1' if primary else '0')
    if explicit_off:
        monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    result = verify(store, profile='testing')
    assert result['verified'] is False, result
    assert result['authorized_operations'] == []
    if primary and not explicit_off:
        assert result['reason'] == 'receipt_bridge_unavailable'
        assert result['authorized_operations'] == []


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
    return store


@pytest.mark.parametrize('where', ['process_env', 'profile_dotenv', 'root_dotenv'])
def test_named_profile_missing_bridge_fails_closed_with_aurora_primary(tmp_path, monkeypatch, where):
    store = _profile_store(tmp_path, monkeypatch, 'HERMES_AURORA_PRIMARY=1\n' if where == 'profile_dotenv' else None)
    if where == 'process_env':
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    if where == 'root_dotenv':
        (tmp_path / 'hermes' / '.env').write_text('HERMES_AURORA_STORES=true\n')
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    _assert_refused(store)
    result = receipts.verify_receipt('00000000-0000-4000-8000-000000000001', store_path=store, owner_profile='worker', subject_names=['runner'])
    assert result['verified'] is False and result['reason'] == 'receipt_bridge_unavailable'


def test_named_profile_without_aurora_cannot_restore_sqlite_control(tmp_path, monkeypatch):
    store = _profile_store(tmp_path, monkeypatch)
    _assert_refused(store)
    explicit_off = _profile_store(tmp_path / 'off', monkeypatch, 'HERMES_AURORA_PRIMARY=1\n', name='other')
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    _assert_refused(explicit_off)


def test_outside_live_path_cannot_restore_sqlite_control_with_aurora_primary(tmp_path, monkeypatch):
    _profile_store(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    for rel in ('elsewhere/user-steps/actions.sqlite3', 'hermes/profiles/a/b/user-steps/actions.sqlite3'):
        outside = tmp_path / rel
        outside.parent.mkdir(parents=True)
        sqlite3.connect(outside).close()
        _assert_refused(outside)


def test_aurora_cp_env_primary_and_missing_retired_store_fail_closed(tmp_path, monkeypatch):
    store = _profile_store(tmp_path, monkeypatch, name='cp_env')
    (tmp_path / 'hermes' / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('stale SQLite fallback'))
    _assert_refused(store)
    missing = tmp_path / 'absent-user-steps' / 'actions.sqlite3'
    res = receipts.verify_receipt(
        '00000000-0000-4000-8000-000000000001',
        store_path=missing,
        owner_profile='default',
        subject_names=['runner'],
    )
    assert res['verified'] is False and res['reason'] == 'receipt_bridge_unavailable'

def _assert_refused(store):
    before = store.read_bytes() if store.exists() else None
    result = receipts.verify_receipt('00000000-0000-4000-8000-000000000001',
        store_path=store, owner_profile='worker', subject_names=['runner'])
    assert result == dict(verified=False, reason='receipt_bridge_unavailable', authorized_operations=[])
    assert (store.read_bytes() if store.exists() else None) == before
