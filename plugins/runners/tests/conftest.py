"""Explicit, isolated CP fixtures for runners' domain suites.

Routing/configuration and transport tests deliberately do NOT use this fixture.
The production classes run unchanged; only the remote CP boundary is substituted.
"""
import hashlib
from pathlib import Path

import pytest

from plugins.runners.tests.cp_reference import ReferenceCP, ReferenceClient


@pytest.fixture
def runners_cp(tmp_path, monkeypatch):
    from plugins.runners import store, service, jobs, repairs
    adapter = ReferenceCP(tmp_path / 'control-plane-reference')

    def config(path):
        namespace = hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()
        return 'http://cp.invalid', 'fixture-token', namespace

    def client(_url, _token, namespace):
        return ReferenceClient(adapter, namespace)

    for module in (store, service, jobs, repairs):
        monkeypatch.setattr(module, 'aurora_runners_config', config)
        monkeypatch.setattr(module, 'RunnersCPClient', client)
    # Real CP stores have a short read lease; tests advance logical clocks without
    # sleeping. Expire the lease at this boundary so each business assertion reads
    # the authoritative generation, not a previous HTTP lease.
    original_read = service.Service._read
    def read(self):
        with service._MEMO_LOCK:
            old = service._READS.get(str(self.path))
            if old is not None and getattr(adapter, "expire_reads", True):
                old.read_at = -100
        return original_read(self)
    monkeypatch.setattr(service.Service, '_read', read)
    adapter.config = config
    adapter.client = lambda path: client(*config(path))
    servers = []
    def http(path):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import json
        import threading
        import urllib.parse
        from plugins.runners.pg_client import CPHTTPError
        namespace = config(path)[2]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def handle_request(self):
                url = urllib.parse.urlsplit(self.path)
                params = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'null')
                assert self.headers.get('Authorization') == 'Bearer fixture-token'
                assert (body or params).get('namespace') == namespace
                try:
                    result = adapter.request(namespace, self.command, url.path, payload=body, params=params)
                    status = 200
                except CPHTTPError as exc:
                    result, status = {'detail': exc.detail}, exc.status
                except Exception as exc:
                    result, status = {'detail': type(exc).__name__}, 500
                raw = json.dumps(result).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = do_PUT = handle_request
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        monkeypatch.setenv('HERMES_AURORA_RUNNERS', '1')
        monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:%s' % server.server_port)
        monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
        monkeypatch.setenv('HERMES_AURORA_STORE_NAMESPACE', namespace)
    adapter.http = http
    yield adapter
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    # A timed-out dashboard fill may still be completing a request. Close under
    # the same server lock as requests, never concurrently with sqlite cursors.
    adapter.close()

@pytest.fixture
def receipt_reader(monkeypatch):
    """Canonical reader port fixture; never opens a local action database."""
    from plugins.runners import receipts
    from plugins.runners.tests.cp_reference import RECEIPT_FIXTURES as FIXTURE_RECEIPTS
    def read(path, operation_id):
        record = FIXTURE_RECEIPTS.get(str(path))
        if record is None or record[0] != operation_id:
            return None, None
        return record[1], record[2]
    monkeypatch.setattr(receipts, '_read_receipt', read)