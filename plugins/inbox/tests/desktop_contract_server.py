"""Loopback real FastAPI handlers; only external stores/CP are fixture adapters."""
import asyncio
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('inbox_contract_api', ROOT / 'plugins/inbox/dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
from fastapi import FastAPI

state = {'items_reads': 0}

def all_items():
    state['items_reads'] += 1
    return []

api._profile = lambda: 'default'
api._items_cache_key = lambda: ('fixture-owned-home', 'default')
api._ITEMS_SWR_ENABLED = True
api._all_profile_payload = lambda _: dict(items=all_items(), social_sessions=[], discussions={})
api._all_social_sessions = lambda _: []
api._all_discussions = lambda _: []
api._all_asks = lambda _: (_ for _ in ()).throw(AssertionError('asks-free read fetched asks'))
api._watch = lambda: SimpleNamespace(thread=True)
api._inbox = lambda _: SimpleNamespace(home=Path('fixture-owned-home'))
api._repopt = lambda: SimpleNamespace(list_loops_and_repos=lambda *a, **k: {
    'available': True, 'loops': [{'lane': 'sample', 'title': 'Sample lane',
    'running': 1, 'ready': 2, 'open_tasks': 3, 'total_tasks': 3,
    'max_concurrent_runs': 4, 'throttle': 0.5}],
})
app = FastAPI()
app.include_router(api.router, prefix='/api/plugins/inbox')

@app.get('/fixture')
def inspect():
    return state

class HTTPFixture(BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, query = self.path.partition('?')
        messages = []
        async def receive():
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        async def send(message):
            messages.append(message)
        asyncio.run(app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
            'method': 'GET', 'scheme': 'http', 'path': path, 'raw_path': path.encode(),
            'query_string': query.encode(), 'root_path': '', 'headers': [],
            'client': self.client_address, 'server': self.server.server_address}, receive, send))
        start = next(m for m in messages if m['type'] == 'http.response.start')
        self.send_response(start['status'])
        for k, v in start.get('headers', []):
            self.send_header(k.decode(), v.decode())
        self.end_headers()
        self.wfile.write(b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body'))
    def log_message(self, *args):
        pass

if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', 0), HTTPFixture)
    print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}'}), flush=True)
    server.serve_forever()
