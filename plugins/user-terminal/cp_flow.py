"""Authorized local tool invocation -> structural ask -> deferred supervised opener.

Only the originating handler calls stage. The detached supervisor can enroll the
recorded exact witness, never discover/create a hold or authorize a different job.
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import threading
import time


def module(name):
    key = '_user_terminal_flow_' + name
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, Path(__file__).with_name(name + '.py'))
        assert spec is not None and spec.loader is not None
        value = importlib.util.module_from_spec(spec)
        sys.modules[key] = value
        spec.loader.exec_module(value)
    return sys.modules[key]


def core_root():
    # The runtime has no public in-process checkout discovery contract. Accept
    # only an explicitly supplied installation pin, never inspect private modules.
    root = os.environ.get('HERMES_USER_TERMINAL_CORE_ROOT') or os.environ.get('HERMES_CORE_CHECKOUT')
    if not root or not (Path(root) / 'hermes_cli' / '__init__.py').is_file():
        raise PermissionError('public terminal runtime discovery unavailable; explicit core pin required')
    return Path(root).resolve()


def runner(job, original):
    """Mandatory live checks embedded in bytes, not a removable marker gate."""
    supervision = module('cp_supervision')
    check = supervision.runner_helper_command('check', job, core_root=core_root())
    guard = supervision.runner_helper_command('guard', job, core_root=core_root())
    env = supervision.runner_environment()
    env['HERMES_USER_TERMINAL_RUNNER_WATCHDOG'] = '0'
    clean = '/usr/bin/env -i ' + ' '.join(shlex.quote(k + '=' + v) for k, v in env.items())
    prefix = ('#!/bin/bash\n' + check + ' || exit 78\n' +
              guard + ' </dev/null >/dev/null 2>&1 &\n')
    result = original.replace('#!/bin/bash\n', prefix, 1)
    result = result.replace('gate() { mkdir ', 'gate() { ' + check + ' || exit 78; mkdir ', 1)
    # The child records its group before the final check, so withdrawal and
    # dispatch cannot miss each other. Run a static private helper via bash to
    # avoid nested shell quoting of job paths in the existing script command.
    child_check = '/bin/bash ' + shlex.quote(str(job / 'cp-child-check.sh'))
    result = result.replace('[ -d \\\"$JOB/final.lock\\\" ] && exit 143; ',
        '[ -d \\\"$JOB/final.lock\\\" ] && exit 143; ' + child_check.replace('"', '\\"') + ' || exit 78; ')
    if sys.platform.startswith('linux'):
        q = lambda name: shlex.quote(str(job / name))
        inner = ("echo $$ $(LC_ALL=C TZ=UTC /bin/ps -o lstart= -p $$ | tr -s ' ') > " + q('cmd.pgid.tmp') +
            '; mv ' + q('cmd.pgid.tmp') + ' ' + q('cmd.pgid') + '; [ -d ' + q('final.lock') +
            ' ] && exit 143; ' + child_check + ' || exit 78; ' +
            shlex.quote(env.get('SHELL') or '/bin/bash') + ' -l ' + q('cmd.sh') +
            '; echo $? > ' + q('rc'))
        command = '/usr/bin/script -q -c ' + shlex.quote('/bin/bash -c ' + shlex.quote(inner)) + ' "$JOB/output.log"'
        result = '\n'.join(command if line.startswith('/usr/bin/script -q ') else line
                           for line in result.split('\n'))
    wrapper = '#!/bin/bash\nexec ' + clean + ' /bin/bash ' + shlex.quote(str(job / 'cp-runner-body.sh')) + ' "$@"\n'
    return wrapper, '#!/bin/bash\n' + check + '\n', result


class StructuralRequestPending(RuntimeError):
    """Durable request exists; a cold public read must decide its outcome."""


def stage(plugin, job, *, env, cli=None):
    """Capture real originating authority while present, before detaching."""
    structural = module('structural_enrollment')
    if not plugin._attach_lock(job):
        raise PermissionError('terminal attachment is busy')
    try:
        save = plugin._completion_module().save
        # Resolve every local launch prerequisite before creating a human hold.
        script, child, body = runner(job, plugin.RUNNER)
        try:
            witness = structural.request_ask(job, plugin._home().resolve(), cli=cli,
                env=env, save=save, capture=plugin._card_lifecycle_module().capture)
        except Exception as exc:
            if (job / structural.REQUEST).exists():
                raise StructuralRequestPending('structural request requires exact public recovery') from exc
            raise
        try:
            for name, text in (('runner.sh', script), ('cp-child-check.sh', child), ('cp-runner-body.sh', body)):
                path = job / name
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, 'w') as stream:
                    stream.write(text)
            (job / 'cp-execution-unavailable').unlink(missing_ok=True)
        except Exception:
            structural.compensate_setup(job, plugin._home().resolve(), save=save)
            raise
        return witness
    finally:
        plugin._attach_unlock(job)


def setup(plugin, job, *, env):
    """Handler setup and cold resume share one recoverable authority path."""
    try:
        stage(plugin, job, env=env)
        supervision = module('cp_supervision')
        return supervision.start_supervision(job, core_root=core_root(),
            observation_env={k: v for k, v in env.items() if k in supervision.OBSERVATION_KEYS})
    except StructuralRequestPending:
        raise  # No final gate: a public request-key read can recover after restart.
    except Exception:
        try:
            module('structural_enrollment').compensate_setup(job, plugin._home().resolve(),
                save=plugin._completion_module().save)
        finally:
            plugin.fail_job(job, 'CP supervised terminal setup failed; no command started')
        raise


class Controller:
    """One supervisor owns enrollment retries and the sole opener attempt."""
    def __init__(self, plugin, job):
        self.plugin, self.job = plugin, Path(job)
        self.opening = False
        self.thread = None
        self.seen = {}

    def advance(self):
        p, job = self.plugin, self.job
        if (job / 'final.lock').exists():
            return
        if not p._attach_lock(job):
            return
        try:
            from persistence import AuthorityRefusal, TransientStoreError
            try:
                binding = module('structural_enrollment').enroll_when_settled(
                job, p._home().resolve(), save=p._completion_module().save,
                capture=p._card_lifecycle_module().capture,
                enroll=p._terminal_reconcile_module().enroll)
            except (TransientStoreError, TimeoutError):
                return  # no positive dispatch; exact intent is replayed next step
            except AuthorityRefusal as exc:
                if exc.reason in ('card_version_conflict', 'current_run_conflict', 'lock_busy'):
                    return
                raise
        finally:
            p._attach_unlock(job)
        if binding is not None and not self.opening:
            self.opening = True
            self.thread = threading.Thread(target=self._open, name='terminal-cp-opener', daemon=True)
            self.thread.start()


    def _open(self):
        # Both opener routes independently recheck the live supervisor. The
        # recorded start/final gates still decide whether any command runs.
        self.plugin._completion_module().save(self.job / 'cp-open-attempt.json',
                                             {'started_at': time.time()})
        self.plugin._open_or_fail(self.job, 'could not open supervised terminal')
        while True:
            self.plugin.watch_once(self.job, self.seen)
            if (self.job / 'final.lock').exists():
                break
            self.plugin.retry_consent_open(self.job)
            time.sleep(self.plugin.WATCH_INTERVAL_S)

    def finish(self):
        if self.thread is not None:
            self.thread.join(timeout=2)
        # Observe finals even if the opener failed/finalized before its first
        # watch, or the server exited before enrollment could launch a thread.
        if self.thread is None or not self.thread.is_alive():
            result = self.plugin.watch_once(self.job, self.seen) or self.plugin.read_status(self.job)
            self.plugin._retry_reconcile(self.job, result, self.seen)
