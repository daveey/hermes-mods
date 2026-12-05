"""Public runtime consumer proofs; no native window or product command execution.

Signal producers are core test-only seams, not plugin runtime imports. Core's
production scanner excludes tests subdirectories; these test-only imports are
reviewed separately and do not waive any production private-boundary finding.
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading

import pytest

pytestmark = [pytest.mark.requires_core, pytest.mark.runtime_dispatch]
spec = importlib.util.spec_from_file_location('ut_runtime_subject', Path(__file__).parents[1] / '__init__.py')
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)

PRIVATE = {'HERMES_CONTROL_PLANE_TOKEN': 'destination-only',
    'HERMES_CONTROL_PLANE_LEASE_TOKEN': 'lease', 'HERMES_CP_API_TOKEN': 'alias',
    'HERMES_AURORA_CP_TOKEN': 'aurora', 'HERMES_KANBAN_TASK': 'dead',
    'HERMES_WORKER_ID': 'worker', 'HERMES_OBSERVER_TOKEN': 'observer',
    'HERMES_WATCHDOG_TOKEN': 'watchdog', 'HERMES_RPC_TOKEN': 'rpc',
    'HERMES_SESSION_SOURCE': 'kanban', 'HERMES_SESSION_SOURCE_EXPLICIT': '1'}


def dispatch(handler):
    from tools.registry import ToolRegistry
    reg = ToolRegistry()
    reg.register(name='runtime_probe', toolset='test', schema={'name': 'runtime_probe',
        'description': 'probe', 'parameters': {'type': 'object', 'properties': {}}},
        handler=handler)
    return reg.dispatch('runtime_probe', {})


@pytest.mark.parametrize('signal', ['yield', 'stop'])
def test_real_bound_wait_keeps_job_pending_and_stop_is_not_withdrawal(tmp_path, monkeypatch, signal):
    from tools import context
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(tmp_path / 'jobs'))
    job = ut.create_job('not executed', '', str(tmp_path))
    before = {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()}
    def handler(args):
        tid = threading.get_ident()
        try:
            context.request_yield(tid)
            if signal == 'stop':
                context.set_interrupt(True, tid)
            result = ut.wait_for(job, 5)
            assert result.get('yielded', False) == (signal == 'yield')
            if signal == 'stop':
                assert ut._tool_control() == 'stop'  # persistent; wins over yield
            else:
                assert ut._tool_control() == 'continue'  # consumed exactly once
            return json.dumps(result)
        finally:
            context.set_interrupt(False, tid)
    result = json.loads(dispatch(handler))
    assert result['status'] not in ut.FINAL
    assert {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()} == before
    assert not any((job / n).exists() for n in ('final.lock', 'cmd.pgid', 'opened'))


def test_unbound_poll_refuses_instead_of_false_and_does_not_finalize(tmp_path):
    job = tmp_path / 'job'
    job.mkdir()
    with pytest.raises(RuntimeError):
        ut.wait_for(job, 1)
    assert not list(job.iterdir())


def test_unbound_observer_wait_does_not_borrow_tool_signals(tmp_path):
    from tools import context
    job = tmp_path / 'job'
    job.mkdir()
    tid = threading.get_ident()
    try:
        context.request_yield(tid)
        result = ut.wait_for(job, 0.01, tool_control=False)
        assert result['status'] == 'pending'
        assert dispatch(lambda _: ut._tool_control()) == 'yield'
        assert not list(job.iterdir())
    finally:
        context.set_interrupt(False, tid)


def test_nonyieldable_start_defers_once_within_call_and_never_leaks(monkeypatch):
    from tools import context
    @ut._control_scope
    def handler(args):
        tid = threading.get_ident()
        try:
            context.request_yield(tid)
            assert ut._tool_control(yieldable=False) == 'continue'
            context.set_interrupt(True, tid)
            assert ut._tool_control() == 'stop'
            context.set_interrupt(False, tid)
            assert ut._tool_control() == 'yield'
            assert ut._tool_control() == 'continue'
            context.request_yield(tid)
            assert ut._tool_control(yieldable=False) == 'continue'
            return '{}'
        finally:
            context.set_interrupt(False, tid)
    assert dispatch(handler) == '{}'
    assert ut._control_wait.get() is None
    assert dispatch(lambda _: ut._tool_control()) == 'continue'


def test_sender_scrub_and_observer_capabilities_are_separate(monkeypatch):
    from hermes_cli.plugin_runtime import interactive_launch_env
    for k, v in PRIVATE.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('HERMES_HOME', '/ordinary/profile')
    monkeypatch.setenv('HERMES_PROFILE', 'ordinary')
    source = dict(os.environ)
    env = ut.launch_env()
    expected = interactive_launch_env(source)
    assert {k: v for k, v in env.items() if k != 'HERMES_USER_TERMINAL_CORE_ROOT'} == {
        k: v for k, v in expected.items() if k != 'HERMES_USER_TERMINAL_CORE_ROOT'}
    assert os.environ == source
    observer = ut.watchdog_environment()
    assert observer['HERMES_CONTROL_PLANE_TOKEN'] == 'destination-only'
    assert not any(k in env for k in PRIVATE)
    assert not any(k in observer for k in ('HERMES_CONTROL_PLANE_LEASE_TOKEN', 'HERMES_KANBAN_TASK'))
    assert env['HERMES_HOME'] == '/ordinary/profile' and env['HERMES_PROFILE'] == 'ordinary'


@pytest.mark.parametrize('transport', ['cmux', 'terminal', 'iterm'])
def test_actual_transport_argv_cleans_destination_only_contamination(tmp_path, monkeypatch, transport):
    # Establish destination-only contamination independently of the worker that
    # runs pytest. The separate sender-scrub control retains a polluted sender.
    for key in PRIVATE:
        monkeypatch.delenv(key, raising=False)
    # Capture the actual opener payload, not an independently assembled wrapper.
    job = tmp_path / 'space and quote job'
    job.mkdir()
    out = tmp_path / 'observed.json'
    (job / 'runner.sh').write_text('/usr/bin/env python3 -I -c ' + shlex.quote(
        'import os,json; print(json.dumps(dict(os.environ)))') + ' > ' + shlex.quote(str(out)))
    monkeypatch.setattr(ut, 'terminal_order', lambda: [transport])
    captured = []
    monkeypatch.setattr(ut, '_open_cmux', lambda cmd, title: captured.append(cmd) or 'cmux')
    monkeypatch.setattr(ut, '_open_terminal_app', lambda cmd: captured.append(cmd) or 'Terminal')
    monkeypatch.setattr(ut, '_open_iterm', lambda cmd: captured.append(cmd) or 'iTerm')
    assert ut._open_window_direct(job)
    # Credentials are absent on the sender and introduced ONLY at destination.
    assert not any(k in os.environ for k in PRIVATE)
    env = dict(os.environ, **PRIVATE, HERMES_PROFILE='ordinary')
    payload = captured[0].removesuffix('; exit')
    subprocess.run(shlex.split(payload), env=env, check=True, timeout=15)
    actual = json.loads(out.read_text())
    assert not any(k in actual for k in PRIVATE)
    assert actual['HERMES_PROFILE'] == 'ordinary'
