"""Live CP observation fencing for an already-authorized terminal tool call.

Not execution authority: main plugin owns consent, attachment and structural ask.
The anonymous startup pipe is the only route for non-worker CP configuration.
The runner receives only a protected Unix socket address and public identity.
Keep CP refusal runners until every opener integrates check + guard + child check.
Same-UID hostile code is outside this cooperative plugin boundary (not a sandbox).
"""
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time


BIND_FILES = ('meta.json', 'owner.json', 'cmd.sh', 'cwd.txt', 'runner.sh')


def _private(path, directory=False):
    info = Path(path).lstat()
    if (info.st_uid != os.getuid() or info.st_mode & 0o077
            or (directory and not stat.S_ISDIR(info.st_mode))
            or (not directory and not stat.S_ISREG(info.st_mode))):
        raise PermissionError('unsafe supervision path')


def identity(job):
    """Bind exact staged bytes, not a worker credential or snapshot revision."""
    job = Path(job).absolute()
    _private(job, True)
    digest = hashlib.sha256(str(job).encode())
    for name in BIND_FILES:
        path = job / name
        _private(path)
        digest.update(name.encode() + b'\0' + path.read_bytes() + b'\0')
    for name in ('cp-child-check.sh', 'cp-runner-body.sh'):
        child = job / name
        if child.exists():
            _private(child)
            digest.update(name.encode() + b'\0' + child.read_bytes())
    meta = json.loads((job / 'meta.json').read_text())
    owner = meta['owner']
    if owner.get('board_backend') != 'cp' or meta['home'] != owner['profile_home']:
        raise PermissionError('not an exact CP job')
    for key in ('store_id', 'session_id', 'task_id', 'run_id', 'profile_name', 'profile_home'):
        if not isinstance(owner.get(key), str) or not owner[key]:
            raise PermissionError('incomplete CP owner')
    if (job / 'cmd.sh').read_text() != meta['command'].rstrip('\n') + '\n':
        raise PermissionError('command identity mismatch')
    if (job / 'cwd.txt').read_text() != meta['cwd']:
        raise PermissionError('cwd identity mismatch')
    return digest.hexdigest()


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError('plugin module unavailable')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


OBSERVATION_KEYS = frozenset(_load(
    Path(__file__).resolve().parents[1] / 'aurora_cp.py',
    '_terminal_observer_shared_cp').TERMINAL_OBSERVER_ENV_KEYS)


class RequestExpired(PermissionError):
    """Typed local policy result; never forward arbitrary observer exception text."""
    def __init__(self, minutes):
        self.minutes = float(minutes)
        super().__init__('terminal request expired')

    @property
    def withdrawal_reason(self):
        return f"expired after {self.minutes:g} min; ask again if still needed"


def _pending_check(job, expected, *, now=None):
    """Local final-positive fence, including time spent in blocking callbacks."""
    job = Path(job)
    if identity(job) != expected or (job / 'withdraw').exists() or (job / 'final.lock').exists():
        raise PermissionError('job changed during observation')
    meta = json.loads((job / 'meta.json').read_text())
    clock = time.time() if now is None else now
    if clock - meta['created'] >= float(meta['max_wait_minutes']) * 60:
        raise RequestExpired(meta['max_wait_minutes'])
    return clock


def policy_check(job, expected, *, capture, reason, read_attachment, now=None):
    """Use the real public typed snapshot and existing plugin lifetime policy."""
    from persistence.authority.completions import CardSnapshot
    job = Path(job)
    if identity(job) != expected:
        raise PermissionError('staged identity changed')
    if (job / 'withdraw').exists() or (job / 'final.lock').exists():
        raise PermissionError('job is no longer pending/running')
    meta = json.loads((job / 'meta.json').read_text())
    owner = meta['owner']
    clock = time.time() if now is None else now
    if clock - meta['created'] >= float(meta['max_wait_minutes']) * 60:
        raise RequestExpired(meta['max_wait_minutes'])
    snap = capture(owner, Path(meta['home']))
    if (not isinstance(snap, CardSnapshot) or snap.store_id != owner['store_id']
            or snap.profile_name != owner['profile_name'] or snap.session_id != owner['session_id']
            or snap.card_id != owner['task_id'] or not snap.runs_complete or not snap.events_complete):
        raise PermissionError('foreign/incomplete CP observation')
    attachment = read_attachment(job, owner)
    confirmed = job / 'terminal-enrollment-confirmed.json'
    if confirmed.exists():
        binding = json.loads(confirmed.read_text())
        hold = next((h for h in snap.holds if h['id'] == binding['hold_id']), None)
        ask = next((a for a in snap.asks if a['id'] == binding['ask_id']), None)
        if (not hold or not ask or hold.get('state') != 'active'
                or hold.get('cleared_at') is not None or ask.get('state') != 'open'
                or hold.get('ask_id') != ask['id']):
            raise PermissionError('enrolled structural attachment is no longer active')
        structural = _load(Path(__file__).with_name('structural_enrollment.py'), '_ut_policy_structural')
        frozen = json.loads((job / structural.OBSERVATION).read_text())
        if frozen != structural.attachment_observation(hold, ask):
            raise PermissionError('enrolled structural attachment payload changed')
    # Use fresh time after capture/attachment/enrollment reads for grace policy.
    clock = _pending_check(job, expected, now=now)
    why = reason(snap, owner, meta['created'], attachment,
                 meta['reattach_grace_minutes'], clock)
    if why:
        raise PermissionError('CP lifetime policy withdrew request')
    _pending_check(job, expected, now=now)
    return True


def _peer_uid(sock):
    if hasattr(socket, 'SO_PEERCRED'):
        import struct
        return struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    return sock.getpeereid()[0]


def serve(job, endpoint, expected, *, check, revoke, ready=None, admit=lambda: True, interval=5.0):
    """A positive reply always follows a fresh check; outages never use a cache.

    Callbacks are plugin policy/withdrawal, not substitute persistence backends.
    The independent runner guard handles supervisor death or a blocked CP read.
    """
    job, endpoint = Path(job), Path(endpoint)
    _private(endpoint.parent, True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(endpoint))
        os.chmod(endpoint, 0o600)
        server.listen(8)
        server.settimeout(interval)
        try:
            check()
            if ready:
                ready()
            while not (job / 'final.lock').exists():
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    check()
                    continue
                with connection:
                    connection.settimeout(1)
                    if _peer_uid(connection) != os.getuid():
                        continue
                    request = connection.recv(1024)
                    if request != expected.encode() + b'\n':
                        continue
                    check()
                    if not admit():
                        continue
                    # check() may also advance enrollment, and admit() can block.
                    # Neither callback may carry a pre-expiry positive to the wire.
                    _pending_check(job, expected)
                    connection.sendall(b'live\n')
        except Exception as exc:
            # Never stringify CP exceptions: they may contain credentials/URLs.
            # A normal final gate racing accept/check is not supervision loss.
            if not (job / 'final.lock').exists():
                revoke(job, exc.withdrawal_reason if isinstance(exc, RequestExpired)
                       else 'CP live supervision lost')
        finally:
            endpoint.unlink(missing_ok=True)


def check_supervision(job, timeout=2.0):
    """Runner entry gate; no descriptor/file alone ever yields success."""
    job = Path(job)
    _private(job / 'supervision.json')
    descriptor = json.loads((job / 'supervision.json').read_text())
    expected = identity(job)
    if expected != descriptor['identity']:
        raise PermissionError('supervision identity mismatch')
    endpoint = Path(descriptor['endpoint'])
    _private(endpoint.parent, True)
    info = endpoint.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe supervision endpoint')
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(timeout)
        client.connect(str(endpoint))
        if _peer_uid(client) != os.getuid():
            raise PermissionError('foreign supervisor')
        client.sendall(expected.encode() + b'\n')
        if client.recv(16) != b'live\n':
            raise PermissionError('live supervision unavailable')
    return True


def guard(job, *, revoke, interval=2.0):
    """Run separately from the supervisor; kill via existing recorded-group policy."""
    job = Path(job)
    while not (job / 'final.lock').exists():
        try:
            check_supervision(job)
        except Exception:
            revoke(job, 'CP live supervision lost')
            return 78
        time.sleep(interval)
    return 0


@dataclass
class Supervisor:
    process: subprocess.Popen
    endpoint_dir: Path

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        shutil.rmtree(self.endpoint_dir, ignore_errors=True)


def start_supervision(job, *, core_root, observation_env=None, timeout=15.0):
    """Start detached with anonymous config + readiness pipes, no inherited secrets.

    Stage the FINAL supervised runner before this call (runner bytes are bound).
    Call only after authorized tool ownership/consent checks and actual attachment.
    Pass only supported non-worker CP API configuration; never a lease/run token.
    No automatic cold restart: caller must reauthenticate its tool invocation.
    """
    job = Path(job).absolute()
    expected = identity(job)
    observation_env = dict(observation_env or {})
    if set(observation_env) - OBSERVATION_KEYS:
        raise PermissionError('worker/unknown supervisor configuration refused')
    directory = Path(tempfile.mkdtemp(prefix='utcp-', dir=os.environ.get('TMPDIR')))
    os.chmod(directory, 0o700)
    endpoint = directory / 's'
    config_r, config_w = os.pipe()
    ready_r, ready_w = os.pipe()
    clean_env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'LANG') if key in os.environ}
    process = None
    try:
        process = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()),
            'serve', str(config_r), str(ready_w)], env=clean_env,
            pass_fds=(config_r, ready_w), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(config_r)
        config_r = -1
        os.close(ready_w)
        ready_w = -1
        config = dict(job=str(job), endpoint=str(endpoint), identity=expected,
                      core_root=str(Path(core_root).resolve()), observation_env=observation_env)
        with os.fdopen(config_w, 'w') as stream:
            json.dump(config, stream)
        config_w = -1
        readable, _, _ = select.select([ready_r], [], [], timeout)
        if not readable or os.read(ready_r, 1) != b'1':
            raise PermissionError('CP supervisor did not establish live policy')
        payload = json.dumps({'endpoint': str(endpoint), 'identity': expected})
        fd = os.open(job / 'supervision.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(payload)
        return Supervisor(process, directory)
    except Exception:
        if process is not None:
            process.terminate()
            process.wait(timeout=5)
        shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        for fd in (config_r, config_w, ready_r, ready_w):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass


def runner_environment():
    """Explicit safe environment for runner/helper descendants, never worker/API config."""
    allowed = ('PATH', 'HOME', 'TMPDIR', 'LANG', 'TERM', 'COLORTERM',
               'SHELL', 'USER', 'LOGNAME', 'DISPLAY', 'TERM_PROGRAM')
    return {key: os.environ[key] for key in allowed if key in os.environ}


def runner_helper_command(action, job, *, core_root):
    """Shell-quote a check/guard entrypoint; no observer configuration in argv."""
    import shlex
    if action not in ('check', 'guard'):
        raise ValueError('unknown runner helper action')
    return ' '.join(shlex.quote(str(value)) for value in
        (sys.executable, '-B', Path(__file__).resolve(), action, Path(job), Path(core_root)))


def _main():
    action = sys.argv[1]
    if action == 'serve':
        with os.fdopen(int(sys.argv[2])) as stream:
            config = json.load(stream)
        sys.path.insert(0, config['core_root'])
        meta = json.loads((Path(config['job']) / 'meta.json').read_text())
        os.environ['HERMES_HOME'] = meta['home']
        os.environ.update(config['observation_env'])
        plugin = _load(Path(__file__).with_name('__init__.py'), '_ut_supervisor_plugin')
        lifecycle = _load(Path(__file__).with_name('card_lifecycle.py'), '_ut_supervisor_lifecycle')
        ready_fd = int(sys.argv[3])
        flow = _load(Path(__file__).with_name('cp_flow.py'), '_ut_supervisor_flow')
        controller = flow.Controller(plugin, config['job'])
        def check():
            policy_check(config['job'], config['identity'], capture=lifecycle.capture,
                         reason=lifecycle.reason, read_attachment=plugin.read_attachment)
            if (Path(config['job']) / 'supervision.json').is_file():
                controller.advance()
        def ready():
            os.write(ready_fd, b'1')
            os.close(ready_fd)
        def revoke(job, reason):
            # A failed setup must not strand a newly created human ask. A
            # confirmed binding has its separate typed reconciliation contract.
            try:
                if not (Path(job) / 'terminal-enrollment-confirmed.json').exists():
                    flow.module('structural_enrollment').compensate_setup(Path(job),
                        plugin._home().resolve(), save=plugin._completion_module().save)
            except Exception:
                # The durable cancellation intent survives for an exact cold
                # retry. Never turn a conflicting/unavailable witness into a
                # broad hold clear, or log transport credential material.
                plugin.log.warning('user_terminal: exact setup compensation pending')
            finally:
                plugin.withdraw_job(job, reason)
        serve(config['job'], config['endpoint'], config['identity'],
              check=check, admit=lambda: (Path(config['job']) / 'terminal-enrollment-confirmed.json').is_file(),
              revoke=revoke, ready=ready)
        controller.finish()
        shutil.rmtree(Path(config['endpoint']).parent, ignore_errors=True)
        return 0
    sys.path.insert(0, sys.argv[3])
    if action == 'check':
        check_supervision(sys.argv[2])
        return 0
    if action == 'guard':
        plugin = _load(Path(__file__).with_name('__init__.py'), '_ut_guard_plugin')
        # Guard never receives observation API tokens or worker credentials.
        os.environ['HERMES_HOME'] = json.loads((Path(sys.argv[2]) / 'meta.json').read_text())['home']
        return guard(sys.argv[2], revoke=plugin.withdraw_job)
    return 78


if __name__ == '__main__':
    try:
        sys.exit(_main())
    except Exception:
        print('CP live supervision unavailable', file=sys.stderr)
        sys.exit(78)
