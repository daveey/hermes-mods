"""Portable runner protocol and controller lifecycle regressions (no CP authority)."""
import importlib.util
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('_ut_watch_regression', ROOT/'__init__.py')
assert spec is not None and spec.loader is not None
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)
flow_spec = importlib.util.spec_from_file_location('_ut_portable_flow', ROOT/'cp_flow.py')
assert flow_spec is not None and flow_spec.loader is not None
flow = importlib.util.module_from_spec(flow_spec)
flow_spec.loader.exec_module(flow)


def test_generated_wrapper_inspects_delegated_protocol(tmp_path, monkeypatch):
    monkeypatch.setattr(flow, 'core_root', lambda: tmp_path)
    wrapper, child, body = flow.runner(tmp_path, ut.RUNNER)
    (tmp_path/'runner.sh').write_text(wrapper)
    (tmp_path/'cp-runner-body.sh').write_text(body)
    assert not ut.is_legacy_job(tmp_path)
    (tmp_path/'cp-runner-body.sh').write_text('#!/bin/bash\necho legacy\n')
    (tmp_path/'terminal-enrollment-confirmed.json').write_text('{}')
    assert ut.is_legacy_job(tmp_path)


def test_final_during_open_is_observed_and_retry_uses_seen(tmp_path):
    calls = []
    def watch(job, seen):
        calls.append('watch')
        seen['reconciled'] = False
        return {'status':'ran','exit_code':0}
    def retry(job, result, seen):
        assert seen['reconciled'] is False
        calls.append('retry')
    def opener(job, prefix):
        assert (job/'cp-open-attempt.json').exists()
        (job/'final.lock').mkdir()
    plugin = SimpleNamespace(_open_or_fail=opener, watch_once=watch,
        _retry_reconcile=retry, _completion_module=ut._completion_module)
    controller = flow.Controller(plugin,tmp_path)
    controller._open()
    assert calls == ['watch']
    controller.finish()
    assert calls == ['watch','watch','retry']


def test_typed_expiry_and_arbitrary_errors_do_not_leak(tmp_path):
    cp = flow.module('cp_supervision')
    tmp_path.chmod(0o700)
    for error, expected in ((cp.RequestExpired(10),ut.expiry_reason(10)),
                            (PermissionError('secret observer URL'), 'CP live supervision lost')):
        revoked = []
        def check():
            raise error
        with tempfile.TemporaryDirectory(prefix='u',dir=os.environ.get('TMPDIR')) as endpoint:
            cp.serve(tmp_path,Path(endpoint)/'s','identity',check=check,
                     revoke=lambda job,reason:revoked.append(reason))
        assert revoked == [expected]


def test_deferred_cp_launch_grace_still_expires(tmp_path, monkeypatch):
    owner = {'kind':'session','board_backend':'cp'}
    (tmp_path/'runner.sh').write_text(ut.CP_REFUSAL_RUNNER)
    (tmp_path/'meta.json').write_text(json.dumps({'owner':owner,'created':100,
        'max_wait_minutes':10}))
    (tmp_path/'status.json').write_text('{"status":"waiting_for_user"}')
    # Scheduling-only witness: this test exercises no execution or CP authority.
    (tmp_path/'terminal-structural-ask.json').write_text('{}')
    monkeypatch.setattr(ut.time,'time',lambda:100+ut.LAUNCH_GRACE_S+1)
    assert ut._watch_once(tmp_path,{}) is None
    (tmp_path/'cp-open-attempt.json').write_text(json.dumps({'started_at':ut.time.time()}))
    assert ut._watch_once(tmp_path,{}) is None
    monkeypatch.setattr(ut.time,'time',lambda:701)
    (tmp_path/'cp-open-attempt.json').unlink()
    assert ut._watch_once(tmp_path,{})['reason']==ut.expiry_reason(10)
