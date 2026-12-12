"""Wire contract shared by all five plugin adapters (no live CP calls)."""
import importlib.util
import io
import json
from pathlib import Path
import urllib.error

import pytest

PLUGINS = Path(__file__).resolve().parents[2]
ADAPTERS = [
    ('compute-rentals/pg_bridge.py', 'compute_rentals'),
    ('inbox/dbapi.py', 'inbox'),
    ('slack-workspace/dbapi.py', 'slack_workspace'),
    ('throughput/pg_bridge.py', 'throughput_value'),
    ('merge-queues/pg_bridge.py', 'merge_queues'),
]


def load(relative):
    spec = importlib.util.spec_from_file_location('_transport_test_' + relative.replace('/', '_'), PLUGINS / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def connection(module, schema):
    if schema == 'merge_queues':
        return module.CPConnection('http://127.0.0.1:1', 'fixture')
    return module.CPPostgresConnection('http://127.0.0.1:1', 'fixture', schema)


@pytest.mark.parametrize('relative,schema', ADAPTERS)
def test_all_adapters_send_one_atomic_batch_and_rollback_locally(monkeypatch, relative, schema):
    module = load(relative)
    conn = connection(module, schema)
    sent = []

    def opener(req, timeout):
        payload = json.loads(req.data)
        sent.append((req, payload))
        return io.BytesIO(json.dumps({'results': [{'rowcount': 1} for _ in payload['statements']]}).encode())

    monkeypatch.setattr(module.urllib.request, 'urlopen', opener)
    if schema == 'merge_queues':
        conn.__enter__()
    else:
        conn.begin()
    conn.execute('INSERT INTO meta VALUES (?, ?)', ['a', 'b'])
    conn.executemany('INSERT INTO meta VALUES (?, ?)', [('c', 'd'), ('e', 'f')])
    assert not sent
    conn.commit()
    assert len(sent) == 1
    req, payload = sent[0]
    assert req.full_url.endswith('/' + schema + '/exec')
    assert req.get_header('Authorization') == 'Bearer fixture'
    assert payload['read_only'] is False
    assert len(payload['statements']) == 2
    assert payload['statements'][1]['params_list'] == [['c', 'd'], ['e', 'f']]
    if schema == 'merge_queues':
        conn.__enter__()
    else:
        conn.begin()
    conn.execute('DELETE FROM meta')
    conn.rollback()
    assert len(sent) == 1


@pytest.mark.parametrize('relative,schema', ADAPTERS)
def test_write_unknown_outcome_is_never_replayed(monkeypatch, relative, schema):
    module = load(relative)
    conn = connection(module, schema)
    calls = []

    def opener(req, timeout):
        calls.append(req)
        raise ConnectionResetError('unknown commit outcome')

    monkeypatch.setattr(module.urllib.request, 'urlopen', opener)
    with pytest.raises(Exception, match='CP request failed'):
        conn.execute('DELETE FROM meta')
    assert len(calls) == 1


@pytest.mark.parametrize('relative,schema', ADAPTERS)
def test_shared_transport_rejects_legacy_routes_before_http(monkeypatch, relative, schema):
    module = load(relative)
    conn = connection(module, schema)
    monkeypatch.setattr(module.urllib.request, 'urlopen', lambda *a, **kw: pytest.fail('must not send'))
    path = 'tx/begin' if schema == 'merge_queues' else f'/v1/stores/pg-schema/{schema}/tx/begin'
    with pytest.raises(Exception, match='only stateless'):
        conn._post(path, {})


def test_http_errors_preserve_adapter_identity_and_status(monkeypatch):
    module = load('inbox/dbapi.py')
    conn = connection(module, 'inbox')

    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 409, 'conflict', {}, io.BytesIO(b'{"error_class":"IntegrityError","detail":"duplicate"}'))

    monkeypatch.setattr(module.urllib.request, 'urlopen', opener)
    with pytest.raises(module.storage.IntegrityError, match='duplicate') as error:
        conn.execute('INSERT INTO meta VALUES (?, ?)', ['a', 'b'])
    assert error.value.http_status == 409
