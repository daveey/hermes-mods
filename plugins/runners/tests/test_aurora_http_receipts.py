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
