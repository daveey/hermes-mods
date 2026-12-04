"""Historical prose is bound by a reviewed translation and immutable hosted evidence."""
import hashlib
import io
import json
import zipfile

import pytest
from tests_landing import GitHub, HEAD, land
from tests_scoped_ci import CARD, OWNER, REF, detail


def fixture():
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('results.json', json.dumps({'suites': [
            {'name': 'plugins/owned', 'status': 'PASS', 'rc': 0, 'passed': 3, 'failed': 0, 'errors': 0}]}))
    blob = out.getvalue()
    evidence = {'artifact_id': 23, 'run_id': 42, 'check': 'unrelated',
                'sha256': hashlib.sha256(blob).hexdigest()}
    return blob, evidence


def test_hosted_suite_success():
    blob, ev = fixture()
    def read(*args):
        assert args == ('api', f'repos/{land.REPO}/actions/artifacts/23')
        return {'id': 23, 'expired': False, 'size_in_bytes': len(blob),
                'digest': 'sha256:' + ev['sha256'], 'workflow_run': {'id': 42, 'head_sha': HEAD}}
    assert land.hosted_suite(read, HEAD, land.REPO, 'plugins/owned', ev,
                             binary_read=lambda *a: blob)['passed'] == 3


@pytest.mark.parametrize('case', ['wrong-head', 'wrong-run', 'expired', 'wrong-digest', 'bad-size',
                                  'missing', 'failure', 'duplicate', 'corrupt'])
def test_suite_evidence_fail_closed(case):
    blob, ev = fixture()
    meta = {'id': 23, 'expired': False, 'size_in_bytes': len(blob),
            'digest': 'sha256:' + ev['sha256'], 'workflow_run': {'id': 42, 'head_sha': HEAD}}
    if case == 'wrong-head': meta['workflow_run']['head_sha'] = 'b' * 40
    if case == 'wrong-run': meta['workflow_run']['id'] = 43
    if case == 'expired': meta['expired'] = True
    if case == 'wrong-digest': meta['digest'] = 'sha256:' + '0' * 64
    if case == 'bad-size': meta['size_in_bytes'] = 9000000
    if case in ('missing', 'failure', 'duplicate'):
        out = io.BytesIO()
        rows = [{'name': 'plugins/owned', 'status': 'FAIL' if case == 'failure' else 'PASS',
                 'rc': 0, 'passed': 3, 'failed': 0, 'errors': 0}]
        if case == 'missing': rows = []
        if case == 'duplicate': rows *= 2
        with zipfile.ZipFile(out, 'w') as z: z.writestr('results.json', json.dumps({'suites': rows}))
        blob = out.getvalue()
        ev['sha256'] = hashlib.sha256(blob).hexdigest()
        meta.update(size_in_bytes=len(blob), digest='sha256:' + ev['sha256'])
    if case == 'corrupt': blob = b'corrupt'
    with pytest.raises(land.Refused):
        land.hosted_suite(lambda *a: meta, HEAD, land.REPO, 'plugins/owned', ev,
                          binary_read=lambda *a: blob)


def test_reviewed_legacy_translation_is_exact_body_pinned(monkeypatch):
    doc = detail()
    doc['comments'][0]['body'] = 'Human prose ruling'
    policy = {'repo': land.REPO, 'pr': 7, 'head': HEAD, 'owned_checks': ['tests'],
              'allowed_red': {'unrelated': OWNER}}
    entry = {'body_sha256': hashlib.sha256(b'Human prose ruling').hexdigest(), 'policy': policy}
    monkeypatch.setattr(land, 'legacy_rulings', lambda: {REF: entry})
    assert land.scoped_policy(REF, ['tests'], {'unrelated': OWNER}, 7, HEAD, land.REPO,
                              cp_read=lambda c: doc)['ruling'] == REF
    doc['comments'][0]['body'] += ' changed'
    with pytest.raises(land.Refused):
        land.scoped_policy(REF, ['tests'], {'unrelated': OWNER}, 7, HEAD, land.REPO,
                           cp_read=lambda c: doc)


def test_owned_suite_flows_through_cas_without_live_services(monkeypatch):
    blob, ev = fixture()
    api = GitHub()
    api.runs[0].update(name='unrelated', conclusion='failure',
                       details_url=f'https://github.com/{land.REPO}/actions/runs/42/job/1')
    policy = {'repo': land.REPO, 'pr': 7, 'head': HEAD, 'owned_checks': ['suite:plugins/owned'],
              'allowed_red': {'unrelated': OWNER}, 'suite_evidence': {'suite:plugins/owned': ev}}
    doc = detail()
    doc['comments'][0]['body'] = 'scoped-ci-v1\n' + json.dumps(policy)
    meta = {'id': 23, 'expired': False, 'size_in_bytes': len(blob),
            'digest': 'sha256:' + ev['sha256'], 'workflow_run': {'id': 42, 'head_sha': HEAD}}
    def read(*args):
        if args[1].endswith('/actions/artifacts/23'): return meta
        return api(*args)
    monkeypatch.setattr(land, 'gh_bytes', lambda *a: blob)
    result = land.land(7, HEAD, read=read, scoped_ci_ruling=REF,
                       owned_checks=policy['owned_checks'], allowed_red=policy['allowed_red'],
                       cp_read=lambda c: doc)
    assert result['checks']['owned_suite_results']['suite:plugins/owned']['passed'] == 3
    assert len(api.writes) == 1


@pytest.mark.parametrize('case', ['pending-parent', 'foreign-run', 'missing-evidence', 'extra-evidence', 'required'])
def test_owned_suite_integration_holds_before_artifact_download(monkeypatch, case):
    blob, ev = fixture()
    api = GitHub()
    api.runs[0].update(name='unrelated', conclusion='failure',
                       details_url=f'https://github.com/{land.REPO}/actions/runs/42/job/1')
    policy = {'repo': land.REPO, 'pr': 7, 'head': HEAD, 'owned_checks': ['suite:plugins/owned'],
              'allowed_red': {'unrelated': OWNER}, 'suite_evidence': {'suite:plugins/owned': ev}}
    if case == 'pending-parent': api.runs[0]['status'] = 'in_progress'
    if case == 'foreign-run': api.runs[0]['details_url'] = 'https://example.com/run/42/job/1'
    if case == 'missing-evidence': policy['suite_evidence'] = {}
    if case == 'extra-evidence': policy['suite_evidence']['suite:extra'] = ev
    if case == 'required': api.required = ['unrelated']
    doc = detail()
    doc['comments'][0]['body'] = 'scoped-ci-v1\n' + json.dumps(policy)
    def never(*a): pytest.fail('unexpected artifact/network access')
    monkeypatch.setattr(land, 'gh_bytes', never)
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api, scoped_ci_ruling=REF,
                  owned_checks=policy['owned_checks'], allowed_red=policy['allowed_red'],
                  cp_read=lambda c: doc)
    assert not api.writes


def test_scoped_route_always_requires_independent_review():
    api = GitHub()
    api.files = [{'filename': 'README.md'}]
    api.reviews = []
    from tests_scoped_ci import scoped
    with pytest.raises(land.Refused): scoped(api)
    assert not api.writes
