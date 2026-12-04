"""Real authenticated CP enrollment, live IPC, staged runner and final receipt.

Benign disposable test commands only. No macOS GUI or product action.
"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace
import pytest
from cp_fixture import cp_home, cp_service
from test_cp_card_lifecycle import live, ut

pytestmark = pytest.mark.requires_core


def stage(live):
    from hermes_cli.control_plane import ControlPlaneClient
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    flow = ut._cp_flow_module()
    flow.stage(ut, job, cli=ControlPlaneClient(), env=dict(os.environ))
    return flow


def settle(live):
    home, service, job, sid, card, run, token = live
    service.sql(f"update card_runs set status='blocked',outcome='blocked',ended_at=now() where id='{run}'; "
                f"update cards set current_run_id=NULL,status='blocked',version=version+1 where id='{card}'")


def test_real_cp_enrolled_runner_once_and_receipt(live, monkeypatch, tmp_path):
    home, service, job, sid, card, run, token = live
    flow = stage(live)
    supervision = flow.module('cp_supervision')
    # The normal flow has recorded the exact ask but no command has started.
    assert not (job/'opened').exists() and not (job/'start.lock').exists()
    settle(live)
    binding = flow.module('structural_enrollment').enroll_when_settled(job, home,
        save=ut._completion_module().save, capture=ut._card_lifecycle_module().capture,
        enroll=ut._terminal_reconcile_module().enroll)
    assert binding['job_id'] == job.name
    import tempfile
    import shutil
    endpoint = Path(tempfile.mkdtemp(prefix='ut-', dir=os.environ['TMPDIR']))
    expected = supervision.identity(job)
    ut._completion_module().save(job/'supervision.json', {'identity':expected,'endpoint':str(endpoint/'s')})
    meta, owner = ut._job_meta_owner(job)
    ready = threading.Event()
    server = threading.Thread(target=supervision.serve, args=(job,endpoint/'s',expected), kwargs={
        'check':lambda:supervision.policy_check(job,expected,capture=ut._card_lifecycle_module().capture,
             reason=ut._card_lifecycle_module().reason,read_attachment=ut.read_attachment),
        'revoke':ut.withdraw_job,'ready':ready.set,'interval':.05})
    server.start()
    try:
        assert ready.wait(10)
        assert supervision.check_supervision(job)
        import sys
        code = ('import sys,importlib.util; from pathlib import Path; '
            'sys.path.insert(0,sys.argv[1]); '
            's=importlib.util.spec_from_file_location("ut_opener_probe",sys.argv[2]); '
            'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
            'm._cp_open_guard(Path(sys.argv[3]))')
        opener_env = supervision.runner_environment()
        opener_env['HERMES_HOME'] = str(home)
        probe = subprocess.run([sys.executable,'-c',code,str(flow.core_root()),ut.__file__,str(job)],
            env=opener_env,capture_output=True,text=True,timeout=10)
        assert probe.returncode == 0, probe.stderr
        assert not any(k in opener_env for k in supervision.OBSERVATION_KEYS)
        env = supervision.runner_environment()
        env['SHELL'] = '/bin/bash'
        first = subprocess.run(['/bin/bash',str(job/'runner.sh'),str(job)],env=env,
            input='\n',text=True,capture_output=True,timeout=20)
        assert first.returncode == 0, first.stdout+first.stderr
        assert ut.read_status(job) == {'status':'ran','exit_code':0}, first.stdout+first.stderr
        second = subprocess.run(['/bin/bash',str(job/'runner.sh'),str(job)],env=env,
            input='\n',text=True,capture_output=True,timeout=10)
        assert second.returncode == 78
        assert len((job/'cmd.pgid').read_text().split()) > 1
    finally:
        if not (job/'final.lock').exists():
            ut.withdraw_job(job,'test cleanup')
        server.join(10)
    assert not server.is_alive()
    # Retrying through the actual typed completion repository conserves receipt.
    for k in tuple(os.environ):
        if k.startswith(('HERMES_KANBAN','HERMES_CONTROL_PLANE_CARD','HERMES_CONTROL_PLANE_RUN','HERMES_CONTROL_PLANE_LEASE')):
            monkeypatch.delenv(k,raising=False)
    assert ut._reconcile_terminal(job,ut.read_status(job))
    assert ut._reconcile_terminal(job,ut.read_status(job))
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '1'
    assert service.sql(f"select state from session_asks where id='{binding['ask_id']}'") == 'released'
    assert token not in ''.join(p.read_text(errors='replace') for p in job.rglob('*') if p.is_file())
    shutil.rmtree(endpoint)


def test_normal_handler_real_ask_and_detached_supervisor(live, monkeypatch):
    home, service, old_job, sid, card, run, token = live
    supervision = ut._cp_flow_module().module('cp_supervision')
    real = supervision.start_supervision
    children = []
    def start(*args, **kwargs):
        children.append(real(*args, **kwargs))
        return children[-1]
    monkeypatch.setattr(supervision, 'start_supervision', start)
    result = json.loads(ut.handle({'command':'true','reason':'benign isolated handler proof','cwd':str(home)}, session_id=sid))
    try:
        assert result['ok'], result
        job = ut.jobs_dir()/result['job_id']
        assert job != old_job and children
        witness = result['structural_ask']
        assert witness['identity']['job_id'] == job.name
        assert service.sql(f"select count(*) from session_asks where id='{witness['ask_id']}' and ask_kind='user_terminal'") == '1'
        assert not (job/'start.lock').exists()
    finally:
        for child in children: child.stop()


def test_detached_supervisor_real_pending_origin_and_no_secret_persistence(live):
    flow = stage(live)
    home,service,job,sid,card,run,token=live
    # Keep the origin active: the detached process must not open before settlement.
    service.sql(f"update card_runs set status='running',ended_at=NULL where id='{run}'; "
                f"update cards set current_run_id='{run}' where id='{card}'")
    supervision=flow.module('cp_supervision')
    supervisor=supervision.start_supervision(job,core_root=flow.core_root(),
        observation_env={k:v for k,v in os.environ.items() if k in supervision.OBSERVATION_KEYS})
    try:
        assert supervisor.process.poll() is None
        with pytest.raises(Exception): supervision.check_supervision(job)
        assert not (job/'opened').exists() and not (job/'start.lock').exists()
        assert token not in (job/'supervision.json').read_text()
    finally:
        supervisor.stop()


def test_promoted_runner_without_live_supervisor_refuses_before_open(live):
    flow=stage(live)
    job=live[2]
    (job/'cp-execution-unavailable').unlink(missing_ok=True)
    result=subprocess.run(['/bin/bash',str(job/'runner.sh'),str(job)],input='\n',
        text=True,capture_output=True,timeout=10,env=flow.module('cp_supervision').runner_environment())
    assert result.returncode == 78
    assert not (job/'opened').exists() and not (job/'start.lock').exists()


@pytest.mark.parametrize('fault', ['closed_hold', 'ask_payload'])
def test_live_policy_refuses_changed_enrolled_attachment(live, fault):
    home, service, job, sid, card, run, token = live
    flow = stage(live)
    settle(live)
    binding = flow.module('structural_enrollment').enroll_when_settled(job, home,
        save=ut._completion_module().save, capture=ut._card_lifecycle_module().capture,
        enroll=ut._terminal_reconcile_module().enroll)
    supervision = flow.module('cp_supervision')
    expected = supervision.identity(job)
    def check():
        return supervision.policy_check(job, expected,
            capture=ut._card_lifecycle_module().capture,
            reason=ut._card_lifecycle_module().reason, read_attachment=ut.read_attachment)
    assert check()
    if fault == 'closed_hold':
        service.sql(f"update card_holds set state='cleared',cleared_at=now() where id='{binding['hold_id']}'")
    else:
        service.sql(f"update session_asks set question='changed after enrollment' where id='{binding['ask_id']}'")
    with pytest.raises(PermissionError, match='structural attachment'):
        check()
    assert not (job/'opened').exists() and not (job/'start.lock').exists()


def test_controller_deferred_enrollment_and_direct_runner(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    flow = stage(live)
    supervision = flow.module('cp_supervision')
    settle(live)
    import tempfile
    import shutil
    endpoint = Path(tempfile.mkdtemp(prefix='ut-', dir=os.environ['TMPDIR']))
    expected = supervision.identity(job)
    ut._completion_module().save(job/'supervision.json', {'identity':expected,'endpoint':str(endpoint/'s')})
    processes = []
    def opener(job, prefix):
        processes.append(subprocess.Popen(['/bin/bash',str(job/'runner.sh'),str(job)],
            stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            env=supervision.runner_environment()))
        processes[-1].communicate(b'\n',timeout=20)
        return 'isolated direct runner', None
    monkeypatch.setattr(ut,'_open_or_fail',opener)
    controller = flow.Controller(ut,job)
    def check():
        supervision.policy_check(job,expected,capture=ut._card_lifecycle_module().capture,
            reason=ut._card_lifecycle_module().reason,read_attachment=ut.read_attachment)
        controller.advance()
    server = threading.Thread(target=supervision.serve,args=(job,endpoint/'s',expected),
        kwargs={'check':check,'revoke':ut.withdraw_job,'interval':.05,
                'admit':lambda:(job/'terminal-enrollment-confirmed.json').exists()})
    server.start()
    try:
        server.join(30)
        assert not server.is_alive()
        if controller.thread is not None:
            controller.thread.join(10)
        assert ut.read_status(job) == {'status':'ran','exit_code':0}
        assert len(processes)==1 and processes[0].returncode==0
        assert (job/'terminal-enrollment-confirmed.json').is_file()
        controller.finish()
        assert not (job/'terminal-result-receipt.json').exists()  # worker cannot publish
        # Controller runs in a non-worker supervisor in production; retain that
        # boundary here rather than permitting worker-owned result publication.
        for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK', 'HERMES_CONTROL_PLANE_CARD_ID'):
            monkeypatch.delenv(key, raising=False)
        controller.finish()
        assert (job/'terminal-result-receipt.json').is_file()
        assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '1'
        controller.finish()
        assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'") == '1'
    finally:
        ut.withdraw_job(job,'test cleanup')
        server.join(10)
        for p in processes:
            if p.poll() is None: p.kill(); p.wait()
        shutil.rmtree(endpoint)


def test_generated_runner_identity_survives_watch_steps(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    # The default true command can finish between liveness checks. Bind a real
    # bounded sleeper before stage hashes the command, then revoke its group.
    meta = json.loads((job/'meta.json').read_text())
    meta['command'] = '/bin/sleep 60'
    (job/'meta.json').write_text(json.dumps(meta))
    (job/'cmd.sh').write_text(meta['command']+'\n')
    flow = stage(live)
    settle(live)
    flow.module('structural_enrollment').enroll_when_settled(job, home,
        save=ut._completion_module().save, capture=ut._card_lifecycle_module().capture,
        enroll=ut._terminal_reconcile_module().enroll)
    cp = flow.module('cp_supervision')
    import tempfile
    import shutil
    endpoint = Path(tempfile.mkdtemp(prefix='ut-', dir=os.environ['TMPDIR']))
    expected = cp.identity(job)
    ut._completion_module().save(job/'supervision.json', {'identity':expected,'endpoint':str(endpoint/'s')})
    ready = threading.Event()
    server = threading.Thread(target=cp.serve,args=(job,endpoint/'s',expected),kwargs={
        'check':lambda:cp.policy_check(job,expected,capture=ut._card_lifecycle_module().capture,
            reason=ut._card_lifecycle_module().reason,read_attachment=ut.read_attachment),
        'ready':ready.set,'revoke':ut.withdraw_job,'interval':.05})
    server.start()
    process = None
    try:
        assert ready.wait(5)
        process = subprocess.Popen(['/bin/bash',str(job/'runner.sh'),str(job)],
            stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            env=cp.runner_environment())
        deadline = time.time()+10
        while (not ut.runner_idents(job) or not (job/'cmd.pgid').exists()) and time.time()<deadline:
            time.sleep(.05)
        assert process.pid in ut.runner_idents(job)
        assert (job/'cmd.pgid').is_file()
        assert not (job/'final.lock').exists()
        assert not ut.is_legacy_job(job)
        # A marker alone cannot turn a genuinely old body into the new protocol.
        seen = {}
        for _ in range(3):
            assert ut.watch_once(job,seen) is None
            assert process.poll() is None
        result = ut.withdraw_job(job,'isolated identity test')
        assert result['status']=='withdrawn'
        # Withdrawal kills the recorded command group, not the terminal's
        # close prompt; the runner intentionally keeps that window open.
        ident = ut._cmd_ident(job)
        assert ident is not None
        deadline = time.time()+10
        while ut._group_members(ident[0]) != [] and time.time()<deadline:
            time.sleep(.05)
        assert ut._group_members(ident[0]) == []
        assert ut.watch_once(job,seen)['status']=='withdrawn'
    finally:
        ut.withdraw_job(job,'test cleanup')
        if process is not None:
            if process.poll() is None: process.kill()
            process.communicate(timeout=10)
        server.join(10)
        shutil.rmtree(endpoint)


def test_deferred_launch_grace_keeps_lifetime_policy(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    flow = stage(live)
    meta = json.loads((job/'meta.json').read_text())
    created = meta['created']
    monkeypatch.setattr(ut.time,'time',lambda:created+ut.LAUNCH_GRACE_S+1)
    assert ut.watch_once(job,{}) is None
    ut._completion_module().save(job/'cp-open-attempt.json',{'started_at':ut.time.time()})
    assert ut.watch_once(job,{}) is None
    monkeypatch.setattr(ut.time,'time',lambda:created+2*ut.LAUNCH_GRACE_S+2)
    assert ut.watch_once(job,{})['status']=='abandoned'


def test_supervisor_expiry_posts_expired_closed(live, monkeypatch, tmp_path):
    home, service, job, sid, card, run, token = live
    flow = stage(live)
    settle(live)
    binding=flow.module('structural_enrollment').enroll_when_settled(job, home,
        save=ut._completion_module().save, capture=ut._card_lifecycle_module().capture,
        enroll=ut._terminal_reconcile_module().enroll)
    cp=flow.module('cp_supervision')
    meta=json.loads((job/'meta.json').read_text())
    def check():
        cp.policy_check(job,cp.identity(job),capture=ut._card_lifecycle_module().capture,
            reason=ut._card_lifecycle_module().reason,read_attachment=ut.read_attachment,
            now=meta['created']+meta['max_wait_minutes']*60+1)
    import tempfile
    with tempfile.TemporaryDirectory(prefix='ut-',dir=os.environ['TMPDIR']) as endpoint:
        cp.serve(job,Path(endpoint)/'s',cp.identity(job),check=check,revoke=ut.withdraw_job)
    for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK', 'HERMES_CONTROL_PLANE_CARD_ID'):
        monkeypatch.delenv(key, raising=False)
    flow.Controller(ut,job).finish()
    receipt=json.loads((job/'terminal-result-receipt.json').read_text())['receipt']
    assert receipt['outcome']=='expired-closed'
    assert service.sql(f"select count(*) from terminal_reconciliation_receipts where job_id='{job.name}'")=='1'
