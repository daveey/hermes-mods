"""Disposable PostgreSQL + authenticated current CP producer-to-panel proof.

Run with a CP checkout's Python (its dev dependencies), --core and --cp paths.
This is an explicit integration probe, not a skipped canonical-suite test.
It creates and stops only its own PostgreSQL/HTTP children under --workspace.
"""
from __future__ import annotations
import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

TOKEN = 'disposable-panel-proof-token'


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def serve(args):
    sys.path.insert(0, str(args.cp))
    import uvicorn
    from hermes_control_plane.app import create_app
    from hermes_control_plane.config import Settings
    from hermes_control_plane.db import Database
    async def migrate():
        db = Database(args.dsn)
        await db.connect(min_size=1, max_size=2)
        try:
            # Only this just-initialized private test cluster is eligible.
            await db.apply_migrations(allow_incompatible=frozenset({'045_coordination_authority_receipt_bytes.sql'}))
        finally:
            await db.close()
    asyncio.run(migrate())
    settings = Settings(database_url=args.dsn, api_token=TOKEN,
        auto_migrate=False, auto_vetter_enabled=False,
        local_blob_dir=str(args.workspace / 'blobs'), db_pool_min_size=1, db_pool_max_size=4)
    uvicorn.run(create_app(settings=settings, enable_reaper=False), host='127.0.0.1', port=args.port, log_level='warning')


def proof(args):
    args.workspace.mkdir(parents=True, exist_ok=False)
    pgdata = args.workspace / 'pgdata'
    pgport, httpport = port(), port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(('HERMES_', 'AURORA_', 'AWS_'))}
    env.update(HOME=str(args.workspace), TMPDIR=str(args.workspace), PYTHONDONTWRITEBYTECODE='1',
        HERMES_DISABLE_LAZY_INSTALLS='1', PYTHONPATH=str(args.cp))
    pg = args.pg_bin
    subprocess.run([str(pg / 'initdb'), '-D', str(pgdata), '-A', 'trust', '-U', 'panel_probe', '--no-locale'], env=env, check=True, stdout=subprocess.DEVNULL)
    server = None
    started = False
    with (args.workspace / 'server.log').open('w') as log:
        try:
            subprocess.run([str(pg / 'pg_ctl'), '-D', str(pgdata), '-l', str(args.workspace / 'postgres.log'),
                '-o', f'-h 127.0.0.1 -p {pgport} -k {args.workspace}', '-w', 'start'], env=env, check=True)
            started = True
            dsn = f'postgresql://panel_probe@127.0.0.1:{pgport}/postgres'
            server = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--serve', '--cp', str(args.cp),
                '--workspace', str(args.workspace), '--dsn', dsn, '--port', str(httpport)], env=env, stdout=log, stderr=subprocess.STDOUT)
            base = f'http://127.0.0.1:{httpport}'
            def request(method, route, body=None, token=TOKEN):
                req = urllib.request.Request(base + route,
                    data=json.dumps(body).encode() if body is not None else None, method=method,
                    headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=10) as response:
                    return json.load(response)
            deadline = time.monotonic() + 90
            while True:
                try:
                    request('GET', '/v1/sessions?limit=1')
                    break
                except (OSError, urllib.error.HTTPError):
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('Disposable CP did not become ready; inspect server.log')
                    time.sleep(.1)
            try:
                request('GET', '/v1/sessions?limit=1', token='wrong-test-token')
            except urllib.error.HTTPError as exc:
                assert exc.code in (401, 403)
            else:
                raise AssertionError('Unauthenticated authority accepted')
            request('PUT', '/v1/sessions/chat', {'source': 'desktop', 'profile_name': 'default', 'title': 'Disposable chat'})
            request('PUT', '/v1/sessions/foreign', {'source': 'desktop', 'profile_name': 'other', 'title': 'Other profile'})
            card = request('POST', '/v1/cards', {'title': 'Producer work', 'lane': 'default', 'status': 'ready', 'owning_session_id': 'chat'})['card']
            raw = request('GET', '/v1/sessions/chat/outcome?profile_name=default')['outcome']
            assert raw['kind'] == 'waiting' and raw['status']['coverage']['state'] == 'complete', raw
            sys.path.insert(0, str(args.core))
            os.environ.update(HERMES_HOME=str(args.workspace / 'consumer-home'), HERMES_AURORA_PRIMARY='1',
                HERMES_AURORA_CP_URL=base, HERMES_AURORA_CP_TOKEN=TOKEN)
            from hermes_cli import aurora_sessions
            api_path = Path(__file__).resolve().parents[1] / 'dashboard/plugin_api.py'
            spec = importlib.util.spec_from_file_location('_disposable_cp_panel_api', api_path)
            api = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = api
            spec.loader.exec_module(api)
            reader = api.CoreReaders(state_db=args.workspace / 'consumer-home/state.db')
            def forbidden(*a, **kw):
                raise AssertionError('Remote authority fell back to SQLite')
            reader.conn = forbidden
            reader._local_session_rows = forbidden
            try:
                assert aurora_sessions.get_session_outcome('chat', profile_name='default')['outcome'] == raw
                assert reader.decision_inputs('chat', ['chat'])['outcome_json'] == raw
                batch = reader.decision_inputs_many({'chat': ['chat'], 'foreign': ['foreign'], 'missing': ['missing']})
                assert batch['chat']['outcome_json'] == raw
                assert batch['foreign'] == batch['missing'] == {'outcome_json': None, 'requests': []}
                assert reader.panel_inputs('chat', ['chat'])['outcome_json'] == raw
                request('POST', f'/v1/cards/{card["id"]}/archive', {'actor': 'human', 'note': 'Disposable test settled'})
                later = request('GET', '/v1/sessions/chat/outcome?profile_name=default')['outcome']
                assert later['kind'] == 'done' and later != raw, later
                reader._aurora_sessions_cache.clear()
                assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] == later
                os.environ['HERMES_AURORA_CP_TOKEN'] = 'wrong-test-token'
                try:
                    reader.decision_inputs('chat', ['chat'])
                except Exception as exc:
                    assert '401' in str(exc) or '403' in str(exc), exc
                else:
                    raise AssertionError('Credential switch reused an authorized capture')
                assert not reader.state_db().exists()
                print(json.dumps({'result': 'PASS', 'producer': 'real CP card lifecycle',
                    'initial_kind': raw['kind'], 'settled_kind': later['kind'],
                    'authenticated': True, 'profile_and_missing_refusal': True, 'sqlite_fallback': False}, sort_keys=True))
            finally:
                reader.release()
                aurora_sessions.close_client()
        finally:
            if server is not None:
                server.terminate()
                server.wait(timeout=15)
            if started:
                subprocess.run([str(pg / 'pg_ctl'), '-D', str(pgdata), '-m', 'fast', '-w', 'stop'], env=env, check=True)
            assert not (pgdata / 'postmaster.pid').exists()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--cp', type=Path, required=True)
    parser.add_argument('--core', type=Path)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--pg-bin', type=Path, default=Path('/usr/lib/postgresql/17/bin'))
    parser.add_argument('--dsn')
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    if args.serve:
        serve(args)
    else:
        if args.core is None:
            parser.error('--core is required for the proof')
        proof(args)
