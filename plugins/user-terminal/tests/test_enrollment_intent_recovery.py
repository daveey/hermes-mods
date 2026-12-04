"""Real CP enrollment regressions; no command/window execution or production data.

Only a first definitively rolled-back CAS rejection permits fresh fences. A
previous ambiguous outcome stays immutable even if a later retry is rejected.
"""
import json
from urllib.request import Request, urlopen

import pytest
from cp_fixture import cp_home, cp_service
from test_cp_card_lifecycle import live, ut

pytestmark = pytest.mark.requires_core


@pytest.fixture
def pending_enrollment(live, monkeypatch):
    home, service, job, sid, card, run, token = live
    assert ut.attach_job(job, sid)['attached']
    request = Request(service.url + f'/v1/cards/{card}/holds', method='POST',
        headers={'Authorization': 'Bearer ' + service.token, 'Content-Type': 'application/json'},
        data=json.dumps({'kind': 'human_physical_step', 'clear_authority': 'human',
            'expected_run_id': run, 'lease_token': token, 'session_id': sid,
            'ask': {'ask_kind': 'user_terminal', 'question': 'Complete staged terminal job ' + job.name,
                    'situation': 'Test only', 'why_human': 'Needs interactive terminal',
                    'tried': 'Nothing executed', 'context': {'job_id': job.name}}}).encode())
    with urlopen(request, timeout=10) as response:
        hold = json.load(response)
    _, owner = ut._job_meta_owner(job)
    cut = ut._card_lifecycle_module().capture(owner, home)
    enrollment = dict(card_id=card, job_id=job.name, hold_id=hold['hold']['id'],
        originating_run_id=run, expected_card_version=cut.revision, expected_current_run_id=None)
    for key in ('HERMES_KANBAN_TASK', 'HERMES_CONTROL_PLANE_CARD_ID',
                'HERMES_CONTROL_PLANE_RUN_ID', 'HERMES_CONTROL_PLANE_LEASE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    return job, enrollment, hold['ask_id'], service


def test_stale_version_first_then_exact_fresh_fence_recovery(pending_enrollment):
    from persistence import AuthorityRefusal
    job, fresh, ask_id, service = pending_enrollment
    stale = {**fresh, 'expected_card_version': fresh['expected_card_version'] - 1}
    with pytest.raises(AuthorityRefusal) as rejected:
        ut.enroll_terminal_job(job, stale)
    assert rejected.value.reason == 'card_version_conflict'
    assert not (job / 'terminal-enrollment-confirmed.json').exists()
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    assert json.loads((job / 'terminal-enrollment-attempt.json').read_text())['state'] == 'rejected'
    # The pinned CP checks these fences before INSERT and rolls back on HTTP
    # refusal. The identity cannot change; only the two CAS fences may refresh.
    binding = ut.enroll_terminal_job(job, fresh)
    assert binding['ask_id'] == ask_id
    assert json.loads((job / 'terminal-enrollment.json').read_text())['enrollment'] == fresh
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


def test_lost_committed_response_keeps_original_intent_for_exact_replay(
        pending_enrollment, monkeypatch):
    from hermes_cli.control_plane import ControlPlaneClient, ControlPlaneError
    from persistence import StoreUnavailable
    job, enrollment, ask_id, service = pending_enrollment
    real = ControlPlaneClient.request
    requests = []

    def lose_response(self, method, path, **kwargs):
        result = real(self, method, path, **kwargs)
        if method == 'POST' and path.endswith('/terminal-reconciliations/enroll'):
            requests.append(dict(kwargs['body']))
            if len(requests) == 1:
                # The actual CP has already committed. Lose only its HTTP answer;
                # the real public repository/transport performs all other work.
                raise ControlPlaneError('injected post-commit response loss', status=None)
        return result

    monkeypatch.setattr(ControlPlaneClient, 'request', lose_response)
    with pytest.raises(StoreUnavailable):
        ut.enroll_terminal_job(job, enrollment)
    intent = (job / 'terminal-enrollment.json').read_bytes()
    assert not (job / 'terminal-enrollment-confirmed.json').exists()
    changed = {**enrollment, 'expected_card_version': enrollment['expected_card_version'] + 1}
    with pytest.raises(PermissionError, match='immutable'):
        ut.enroll_terminal_job(job, changed)
    assert len(requests) == 1
    assert (job / 'terminal-enrollment.json').read_bytes() == intent
    binding = ut.enroll_terminal_job(job, enrollment)
    assert binding['ask_id'] == ask_id
    assert len(requests) == 2 and requests[0] == requests[1]
    assert (job / 'terminal-enrollment.json').read_bytes() == intent
    assert json.loads((job / 'terminal-enrollment-confirmed.json').read_text()) == binding
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '1'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()


@pytest.mark.parametrize('fault', ['old_intent', 'unknown_then_refusal', 'changed_hold', 'finalized'])
def test_only_known_first_noncommit_allows_fence_refresh(pending_enrollment, monkeypatch, fault):
    from persistence import AuthorityRefusal, StoreUnavailable
    from hermes_cli.control_plane import ControlPlaneClient, ControlPlaneError
    job, fresh, ask_id, service = pending_enrollment
    stale = {**fresh, 'expected_card_version': fresh['expected_card_version'] - 1}
    real = ControlPlaneClient.request
    lose = [fault == 'unknown_then_refusal']
    def lose_refusal(self, method, path, **kwargs):
        try:
            return real(self, method, path, **kwargs)
        except ControlPlaneError:
            if path.endswith('/terminal-reconciliations/enroll') and lose[0]:
                lose[0] = False
                raise ControlPlaneError('injected lost refusal response', status=None)
            raise
    monkeypatch.setattr(ControlPlaneClient, 'request', lose_refusal)
    if fault == 'unknown_then_refusal':
        with pytest.raises(StoreUnavailable):
            ut.enroll_terminal_job(job, stale)
    with pytest.raises(AuthorityRefusal):
        ut.enroll_terminal_job(job, stale)
    if fault == 'old_intent':
        (job / 'terminal-enrollment-attempt.json').unlink()
    elif fault == 'finalized':
        assert ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    elif fault == 'changed_hold':
        import uuid
        fresh = {**fresh, 'hold_id': str(uuid.uuid4())}
    before = (job / 'terminal-enrollment.json').read_bytes()
    with pytest.raises(PermissionError, match='immutable'):
        ut.enroll_terminal_job(job, fresh)
    assert (job / 'terminal-enrollment.json').read_bytes() == before
    assert service.sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'
    assert not (job / 'opened').exists() and not (job / 'start.lock').exists()
