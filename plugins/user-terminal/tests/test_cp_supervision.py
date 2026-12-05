"""Real local IPC/process tests; typed observations are policy inputs, not authority.

No live product commands, CP authority adapter, worker lease or persistent store.
Run: PYTHONPATH=<pinned-core> python -m unittest discover -s tests -p test_cp_supervision.py -v
"""
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import pytest
if not os.environ.get('HERMES_CORE_CHECKOUT'):
    pytest.importorskip('hermes_cli', reason='real typed CP observations require Hermes core')
from hermes_cli import plugin_session

pytestmark = pytest.mark.requires_core

PLUGIN = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cp_supervision', PLUGIN / 'cp_supervision.py')
cp = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cp
spec.loader.exec_module(cp)
lifecycle = cp._load(PLUGIN / 'card_lifecycle.py', '_cp_test_lifecycle')
from persistence.authority.completions import CardSnapshot
import persistence
CORE = Path(persistence.__file__).resolve().parent.parent


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='cp-supervision-', dir=os.environ.get('TMPDIR')))
        self.job = self.root / 'job'
        self.job.mkdir(mode=0o700)
        self.owner = dict(board_backend='cp', kind='card', store_id='store', profile_name='default',
                          profile_home=str(self.root), session_id='session', task_id='task',
                          run_id='run', event_cursor=0)
        self.meta = dict(owner=self.owner, home=str(self.root), command='exit 0', cwd=str(self.root),
                         created=time.time(), max_wait_minutes=10, reattach_grace_minutes=1)
        for name, value in {'meta.json': json.dumps(self.meta), 'owner.json': json.dumps(self.owner),
                            'cmd.sh': 'exit 0\n', 'cwd.txt': str(self.root),
                            'runner.sh': '#!/bin/bash\n# final.lock\n',
                            'status.json': '{"status":"waiting_for_user"}'}.items():
            path = self.job / name
            path.write_text(value)
            path.chmod(0o600)
        self.expected = cp.identity(self.job)
        self.snapshot = CardSnapshot('store', 'default', 'session', 'task', 1,
            {'status': 'in_progress'}, ({'id': 'run', 'session_id': 'session',
                'started_at': '2026-01-01T00:00:00Z', 'ended_at': None},), (), (), (), True, True)
        self.endpoint = self.root / 's'
        self.stop_event = threading.Event()
        self.thread = None
        self.revoked = []

    def tearDown(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(4)
            self.assertFalse(self.thread.is_alive())
        shutil.rmtree(self.root)

    def policy(self):
        return cp.policy_check(self.job, self.expected, capture=lambda owner, home: self.snapshot,
            reason=lifecycle.reason, read_attachment=lambda job, owner: None)

    def start(self, *, admit=lambda: True):
        ready = threading.Event()
        def check():
            if self.stop_event.is_set():
                raise PermissionError('test stop')
            self.policy()
        self.thread = threading.Thread(target=cp.serve, args=(self.job, self.endpoint, self.expected),
            kwargs=dict(check=check, revoke=lambda job, why: self.revoked.append(why),
                        ready=ready.set, admit=admit, interval=0.05))
        self.thread.start()
        self.assertTrue(ready.wait(3))
        descriptor = self.job / 'supervision.json'
        descriptor.write_text(json.dumps(dict(endpoint=str(self.endpoint), identity=self.expected)))
        descriptor.chmod(0o600)

    def test_fresh_live_ipc_and_real_shell_helper(self):
        self.start()
        self.assertTrue(cp.check_supervision(self.job))
        result = subprocess.run(cp.runner_helper_command('check', self.job, core_root=CORE),
            shell=True, env={'PATH': os.environ['PATH']}, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_generated_waiting_runner_identity_across_watch_steps(self):
        from unittest.mock import patch
        plugin = cp._load(PLUGIN / '__init__.py', '_cp_identity_main')
        flow = plugin._cp_flow_module()
        with patch.object(flow, 'core_root', return_value=CORE):
            wrapper, child_check, body = flow.runner(self.job, plugin.RUNNER)
        for name, text in (('runner.sh', wrapper), ('cp-child-check.sh', child_check),
                           ('cp-runner-body.sh', body)):
            path = self.job / name
            path.write_text(text)
            path.chmod(0o600)
        self.expected = cp.identity(self.job)
        self.start()
        process = subprocess.Popen(['/bin/bash', str(self.job/'runner.sh'), str(self.job)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=cp.runner_environment())
        try:
            deadline = time.time()+5
            while process.pid not in plugin.runner_idents(self.job) and time.time()<deadline:
                time.sleep(.05)
            self.assertIn(process.pid, plugin.runner_idents(self.job))
            self.assertFalse(plugin.is_legacy_job(self.job))
            # Lifetime reader is outside this portable IPC/identity regression.
            # No command is authorized or dispatched: stdin remains unanswered.
            with patch.object(plugin, '_board_check', return_value=None):
                seen = {}
                for _ in range(3):
                    self.assertIsNone(plugin.watch_once(self.job, seen))
                    self.assertIsNone(process.poll())
            self.assertEqual(plugin.withdraw_job(self.job, 'isolated test')['status'], 'withdrawn')
            process.wait(timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def test_absent_supervisor_direct_helper_refuses(self):
        result = subprocess.run(cp.runner_helper_command('check', self.job, core_root=CORE),
            shell=True, env={'PATH': os.environ['PATH']}, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 78)
        self.assertNotIn(b'Traceback', result.stderr)

    def test_changed_command_does_not_use_cached_positive(self):
        self.start()
        self.assertTrue(cp.check_supervision(self.job))
        (self.job / 'cmd.sh').write_text('exit 7\n')
        with self.assertRaises(PermissionError):
            cp.check_supervision(self.job)

    def test_foreign_store_session_profile_incomplete_fail_closed(self):
        for changes in ({'store_id': 'foreign'}, {'session_id': 'foreign'},
                        {'profile_name': 'foreign'}, {'runs_complete': False}):
            with self.subTest(changes=changes):
                old = self.snapshot
                self.snapshot = replace(old, **changes)
                with self.assertRaises(PermissionError):
                    self.policy()
                self.snapshot = old

    def test_later_settled_run_uses_existing_lifetime_reason(self):
        later = dict(id='later', started_at='2026-02-01T00:00:00Z',
                     ended_at='2026-02-01T00:01:00Z', outcome='completed')
        self.snapshot = replace(self.snapshot, runs=self.snapshot.runs + (later,))
        with self.assertRaises(PermissionError):
            self.policy()

    def test_observation_outage_revokes_without_exception_leak(self):
        self.start()
        self.snapshot = None
        self.thread.join(3)
        self.assertEqual(self.revoked, ['CP live supervision lost'])
        with self.assertRaises(OSError):
            cp.check_supervision(self.job)

    def test_final_gate_never_reopened(self):
        self.start()
        (self.job / 'final.lock').mkdir()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.revoked, [])

    def test_insecure_metadata_refused(self):
        (self.job / 'meta.json').chmod(0o644)
        with self.assertRaises(PermissionError):
            cp.identity(self.job)

    def test_expired_request_refused(self):
        with self.assertRaises(PermissionError):
            cp.policy_check(self.job, self.expected, capture=lambda owner, home: self.snapshot,
                reason=lifecycle.reason, read_attachment=lambda job, owner: None,
                now=self.meta['created'] + 601)

    def test_expiry_crossing_callbacks_never_returns_positive(self):
        from unittest.mock import patch
        deadline = self.meta['created'] + 600
        for boundary in ('capture', 'attachment', 'reason'):
            for final in (deadline - 0.5, deadline, deadline + 1):
                with self.subTest(boundary=boundary, final=final):
                    clock = [deadline - 1]
                    def capture(owner, home):
                        if boundary == 'capture':
                            clock[0] = final
                        return self.snapshot
                    def attachment(job, owner):
                        if boundary == 'attachment':
                            clock[0] = final
                        return None
                    def reason(*args):
                        if boundary == 'reason':
                            clock[0] = final
                        return None
                    with patch.object(cp.time, 'time', side_effect=lambda: clock[0]):
                        def check():
                            return cp.policy_check(self.job, self.expected, capture=capture,
                                reason=reason, read_attachment=attachment)
                        if final < deadline:
                            self.assertTrue(check())
                        else:
                            with self.assertRaises(cp.RequestExpired) as result:
                                check()
                            self.assertEqual(result.exception.withdrawal_reason,
                                'expired after 10 min; ask again if still needed')

    def test_real_ipc_expiry_crossing_capture_never_sends_live(self):
        from unittest.mock import patch
        deadline = self.meta['created'] + 600
        clock = [deadline - 1]
        captures = [0]
        def policy():
            def capture(owner, home):
                captures[0] += 1
                if captures[0] > 1:  # initial readiness is still healthy
                    clock[0] = deadline + 1
                return self.snapshot
            return cp.policy_check(self.job, self.expected, capture=capture,
                reason=lifecycle.reason, read_attachment=lambda job, owner: None)
        with patch.object(cp.time, 'time', side_effect=lambda: clock[0]), patch.object(self, 'policy', policy):
            self.start()
            with self.assertRaises(PermissionError):
                cp.check_supervision(self.job)
            self.thread.join(3)
        self.assertEqual(self.revoked, ['expired after 10 min; ask again if still needed'])

    def test_capture_crossing_reattach_grace_uses_fresh_clock(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        created = self.meta['created']
        event = {'id': 1, 'kind': 'card.human_unblock',
                 'created_at': datetime.fromtimestamp(created + 1, timezone.utc).isoformat()}
        snap = replace(self.snapshot, events=(event,))
        clock = [created + 60]
        def capture(owner, home):
            clock[0] = created + 62
            return snap
        with patch.object(cp.time, 'time', side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(PermissionError, 'lifetime policy withdrew'):
                cp.policy_check(self.job, self.expected, capture=capture,
                    reason=lifecycle.reason, read_attachment=lambda job, owner: None)

    def test_real_ipc_expiry_crossing_admit_never_sends_live(self):
        from unittest.mock import patch
        deadline = self.meta['created'] + 600
        clock = [deadline - 1]
        def admit():
            clock[0] = deadline
            return True
        with patch.object(cp.time, 'time', side_effect=lambda: clock[0]):
            self.start(admit=admit)
            with self.assertRaises(PermissionError):
                cp.check_supervision(self.job)
            self.thread.join(3)
        self.assertEqual(self.revoked, ['expired after 10 min; ask again if still needed'])

    def test_real_ipc_finalization_during_admit_never_sends_live(self):
        def admit():
            (self.job / 'final.lock').mkdir()
            return True
        self.start(admit=admit)
        with self.assertRaises(PermissionError):
            cp.check_supervision(self.job)
        self.thread.join(3)
        self.assertEqual(self.revoked, [])

    def test_real_detached_startup_without_cp_fails_closed_no_secret_on_disk(self):
        # The public reader cannot resolve a CP profile here; no fake adapter.
        sentinel = 'disposable-observer-test-value'
        with self.assertRaises(PermissionError):
            cp.start_supervision(self.job, core_root=CORE,
                observation_env={'HERMES_CONTROL_PLANE_TOKEN': sentinel}, timeout=5)
        self.assertFalse((self.job / 'supervision.json').exists())
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(sentinel.encode(), path.read_bytes())

    def test_runner_environment_has_no_worker_or_observer_secrets(self):
        from unittest.mock import patch
        injected = dict(HERMES_CONTROL_PLANE_LEASE_TOKEN='worker-secret',
                        HERMES_CONTROL_PLANE_RUN_ID='worker-id',
                        HERMES_CONTROL_PLANE_TOKEN='observer-secret',
                        HERMES_KANBAN_TASK='card-id', PATH='/usr/bin:/bin')
        with patch.dict(os.environ, injected):
            environment = cp.runner_environment()
        self.assertTrue(set(environment).isdisjoint(set(injected) - {'PATH'}))
        result = subprocess.run([sys.executable, '-c', 'import os; print(dict(os.environ))'],
            env=environment, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(b'worker-secret', result.stdout)
        self.assertNotIn(b'observer-secret', result.stdout)

    def test_unknown_worker_configuration_rejected_before_spawn(self):
        with self.assertRaises(PermissionError):
            cp.start_supervision(self.job, core_root=CORE,
                observation_env={'HERMES_CONTROL_PLANE_LEASE_TOKEN': 'never-persist'})
        self.assertFalse((self.job / 'supervision.json').exists())

    def test_real_guard_kills_recorded_disposable_process_group_on_loss(self):
        plugin = cp._load(PLUGIN / '__init__.py', '_cp_test_main')
        self.start()
        child = subprocess.Popen(['/bin/sh', '-c', 'sleep 30'], start_new_session=True,
                                 env={'PATH': os.environ['PATH']})
        guard_process = None
        try:
            start = plugin._proc_start(child.pid)
            (self.job / 'cmd.pgid').write_text(f'{child.pid} {start}\n')
            guard_process = subprocess.Popen(cp.runner_helper_command('guard', self.job, core_root=CORE),
                shell=True, env={'PATH': os.environ['PATH']}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertTrue(cp.check_supervision(self.job))
            self.stop_event.set()
            self.thread.join(3)
            self.assertEqual(guard_process.wait(timeout=9), 78)
            child.wait(timeout=3)
            self.assertEqual(json.loads((self.job / 'final.lock/result.json').read_text())['status'], 'withdrawn')
            self.assertEqual((self.job / 'withdraw').read_text(), 'CP live supervision lost')
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
            if guard_process and guard_process.poll() is None:
                guard_process.kill()
                guard_process.wait()
            if guard_process:
                guard_process.communicate()


if __name__ == '__main__':
    unittest.main()
