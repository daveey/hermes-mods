"""Disposable authenticated CP + PostgreSQL, never a supplied/live database.

Import ``cp_service`` and ``cp_home`` into core-backed test modules. Missing
infrastructure is an error, not an opt-in skip. UT_TEST_CP_SOURCE may locate
an immutable CP checkout; otherwise use the installed CP package.
No reaper, vetter, model, viewer or command executor runs in this fixture.
"""
from dataclasses import dataclass, field
import importlib.util
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest


def _source():
    explicit = os.environ.get('UT_TEST_CP_SOURCE')
    if explicit:
        candidates = [Path(explicit)]
    else:
        spec = importlib.util.find_spec('hermes_control_plane')
        candidates = [Path(spec.origin).parent.parent] if spec and spec.origin else []
        # Never borrow another task's mutable worktree or deployment checkout.
        # Install the CP package or explicitly select an immutable test checkout.
    for path in candidates:
        if (path / 'hermes_control_plane/app.py').is_file():
            return path.resolve()
    raise RuntimeError('Real CP source missing: install hermes-control-plane or set UT_TEST_CP_SOURCE')


def _port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@dataclass
class CPService:
    url: str
    token: str = field(repr=False)
    database_url: str = field(repr=False)
    psql: str
    env: dict = field(repr=False)

    def sql(self, statement):
        result = subprocess.run([self.psql, self.database_url, '-At', '-v',
                                 'ON_ERROR_STOP=1', '-c', statement],
                                env=self.env, check=True, capture_output=True, text=True, timeout=30)
        return result.stdout.strip()


@pytest.fixture(scope='session')
def cp_service(tmp_path_factory):
    source = _source()
    pg_config = shutil.which('pg_config')
    if pg_config is None:
        raise RuntimeError('Real PostgreSQL server tools required (pg_config missing)')
    bindir = Path(subprocess.check_output([pg_config, '--bindir'], text=True).strip())
    for tool in ('initdb', 'pg_ctl', 'psql'):
        if not (bindir / tool).is_file():
            raise RuntimeError(f'Real PostgreSQL server tool missing: {bindir / tool}')
    if os.geteuid() == 0:
        raise RuntimeError('Disposable PostgreSQL tests must run as nonroot')
    root = tmp_path_factory.mktemp('ut-cp')
    data = root / 'pg'
    token = secrets.token_hex(32)
    password = secrets.token_hex(32)
    user = 'ut_' + secrets.token_hex(8)
    pwfile = root / 'pg-password'
    pwfile.write_text(password)
    pwfile.chmod(0o600)
    env = {k: v for k, v in os.environ.items()
           if k in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'SYSTEMROOT')}
    env['PGPASSWORD'] = password
    subprocess.run([str(bindir / 'initdb'), '-D', str(data), '-U', user,
                    '--auth-local=trust', '--auth-host=scram-sha-256',
                    '--pwfile', str(pwfile), '--no-locale', '--encoding=UTF8'], env=env,
                   check=True, capture_output=True, text=True, timeout=60)
    pgport, cpport = _port(), _port()
    started = False
    process = None
    log = (root / 'cp.log').open('w+')
    try:
        subprocess.run([str(bindir / 'pg_ctl'), '-D', str(data), '-l', str(root / 'pg.log'),
                        '-o', f"-h 127.0.0.1 -p {pgport} -k ''", '-w', 'start'],
                       env=env, check=True, capture_output=True, text=True, timeout=60)
        started = True
        dsn = f'postgresql://{user}:{password}@127.0.0.1:{pgport}/postgres'
        service = CPService(f'http://127.0.0.1:{cpport}', token, dsn, str(bindir / 'psql'), env)
        identity = service.sql("select current_user||'|'||current_database()||'|'||current_setting('data_directory')||'|'||host(inet_server_addr())||'|'||inet_server_port()")
        assert identity == f'{user}|postgres|{data}|127.0.0.1|{pgport}', identity
        # The database is in a fresh cluster owned only by this test process.
        service.sql('CREATE DATABASE ut_completion_test')
        service.database_url = dsn.rsplit('/', 1)[0] + '/ut_completion_test'
        cp_env = dict(env, PYTHONPATH=str(source), UT_CP_DSN=service.database_url,
                      UT_CP_TOKEN=token, UT_CP_BLOBS=str(root / 'blobs'), UT_CP_PORT=str(cpport))
        python = source / '.venv/bin/python'
        executable = str(python) if python.is_file() else sys.executable
        code = '''import os, uvicorn, asyncio
from hermes_control_plane.db import Database
# This freshly created cluster was identity-checked above. Prepare its disposable
# schema explicitly; do not enable incompatible migrations in application startup.
async def prepare_test_schema():
    db = Database(os.environ['UT_CP_DSN'])
    await db.connect()
    try:
        await db.apply_migrations(allow_incompatible=frozenset({
            '045_coordination_authority_receipt_bytes.sql',
        }))
    finally:
        await db.close()
asyncio.run(prepare_test_schema())
from hermes_control_plane.app import create_app
from hermes_control_plane.config import Settings
from hermes_control_plane.blobs import LocalBlobStore
cfg = Settings(_env_file=None, database_url=os.environ['UT_CP_DSN'],
    api_token=os.environ['UT_CP_TOKEN'], s3_bucket=None, auto_migrate=True,
    db_pool_min_size=2, db_pool_max_size=8, reaper_interval_seconds=0,
    auto_vetter_enabled=False)
app = create_app(settings=cfg, blob_store=LocalBlobStore(os.environ['UT_CP_BLOBS']), enable_reaper=False)
uvicorn.run(app, host='127.0.0.1', port=int(os.environ['UT_CP_PORT']), log_level='warning')
'''
        process = subprocess.Popen([executable, '-c', code], cwd=root, env=cp_env,
                                   stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if process.poll() is not None:
                log.seek(0)
                raise RuntimeError('Disposable CP exited: ' + log.read())
            try:
                request = Request(service.url + '/readyz', headers={'Authorization': 'Bearer ' + token})
                with urlopen(request, timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, TimeoutError):
                time.sleep(0.1)
        else:
            log.seek(0)
            raise RuntimeError('Disposable CP not ready: ' + log.read())
        # Verify actual bearer authentication, not merely an unauthenticated health route.
        with pytest.raises(HTTPError) as denied:
            urlopen(service.url + '/v1/completion-capabilities', timeout=5)
        assert denied.value.code in (401, 403), denied.value.code
        yield service
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        log.close()
        if started:
            subprocess.run([str(bindir / 'pg_ctl'), '-D', str(data), '-m', 'immediate', '-w', 'stop'],
                           env=env, check=True, capture_output=True, timeout=30)
        pwfile.unlink(missing_ok=True)


@pytest.fixture
def cp_home(cp_service, tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith(('HERMES_AURORA', 'HERMES_CP_', 'HERMES_CONTROL_PLANE', 'HERMES_KANBAN')):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_CONTROL_PLANE_URL', cp_service.url)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_TOKEN', cp_service.token)
    monkeypatch.setenv('HERMES_PLATFORM', 'cli')
    return tmp_path
