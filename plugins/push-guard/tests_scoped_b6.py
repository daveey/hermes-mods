"""B6's reviewed policy translation cannot widen to other heads or check failures.

All transport is injected; no production CP, Actions download or merge is used.
The real human body is verified read-only by the operator, not copied into fixtures.
"""
import copy
import hashlib

import pytest
from tests_landing import GitHub, land

REF = 't_7f299ae5a6db4258:34719'
HEAD = '6cfba940e5f6aa9c7e3c04f612d1d00cca26da7a'
OWNER = 't_f78bbcea3aab4f3c'
OWNED = ['suites (3.11, 3)', 'suites (3.14, 3)', 'tests (3.11)', 'tests (3.14)',
         'suite:plugins/throughput']
ALLOWED = {f'suites (3.14, {shard})': OWNER for shard in (1, 2, 6)}


def policy(monkeypatch):
    registry = land.legacy_rulings()
    entry = registry[REF]
    assert entry['policy'] == {
        'repo': land.REPO, 'pr': 754, 'head': HEAD, 'owned_checks': OWNED,
        'allowed_red': ALLOWED,
        'suite_evidence': {'suite:plugins/throughput': {
            'artifact_id': 15901043272, 'run_id': 47449860987,
            'check': 'suites (3.14, 2)',
            'sha256': '07c166d9e06821c941c787578605a0fbca8d36525e02bae5a08d40ba8faee7f3'}}}
    assert len(entry['body_sha256']) == 64
    body = 'Synthetic human disposition used only by injected tests'
    entry['body_sha256'] = hashlib.sha256(body.encode()).hexdigest()
    monkeypatch.setattr(land, 'legacy_rulings', lambda: registry)
    doc = {'card': {'id': REF.split(':')[0]}, 'comments': [
        {'id': 34719, 'author_kind': 'human', 'body': body}]}
    return doc


def resolve(doc, **kwargs):
    args = dict(ref=REF, owned=OWNED, allowed=ALLOWED, number=754, head=HEAD,
                repo=land.REPO, cp_read=lambda _: copy.deepcopy(doc))
    args.update(kwargs)
    return land.scoped_policy(**args)


def test_b6_reviewed_mapping_is_exact(monkeypatch):
    result = resolve(policy(monkeypatch))
    assert result['ruling'] == REF
    assert result['owned_checks'] == OWNED


@pytest.mark.parametrize('case', ['head', 'old_head', 'pr', 'repo', 'receipt', 'owned', 'red',
                                  'body', 'author', 'missing'])
def test_b6_mapping_rejects_scope_or_receipt_drift(monkeypatch, case):
    doc = policy(monkeypatch)
    changes = {}
    if case == 'head': changes['head'] = 'b' * 40
    if case == 'old_head': changes['head'] = 'fa23a63ad371a0d0f8da879a511183a2c886bc51'
    if case == 'pr': changes['number'] = 757
    if case == 'repo': changes['repo'] = 'example/other'
    if case == 'receipt': changes['ref'] = REF.split(':')[0] + ':34718'
    if case == 'owned': changes['owned'] = OWNED[:-1]
    if case == 'red': changes['allowed'] = {**ALLOWED, 'surprise': OWNER}
    if case == 'body': doc['comments'][0]['body'] += ' stale'
    if case == 'author': doc['comments'][0]['author_kind'] = 'agent'
    if case == 'missing': doc['comments'] = []
    with pytest.raises(land.Refused): resolve(doc, **changes)


@pytest.mark.parametrize('case', ['compute', 'runners', 'throughput', 'unlisted', 'pending'])
def test_b6_own_suite_drift_never_reaches_merge(monkeypatch, case):
    scoped = resolve(policy(monkeypatch))
    api = GitHub()
    api.pr['number'] = 754
    api.pr['head']['sha'] = HEAD
    api.reviews[0]['commit_id'] = HEAD
    names = OWNED[:-1] + list(ALLOWED)
    api.runs = [dict(id=i + 1, name=name, head_sha=HEAD, app={'id': 9},
                     check_suite={'id': 101}, status='completed',
                     conclusion='failure' if name in ALLOWED else 'success',
                     details_url='https://github.com/' + land.REPO +
                                 '/actions/runs/47449860987/job/' + str(i + 1))
                for i, name in enumerate(names)]
    if case == 'compute': api.runs[1]['conclusion'] = 'failure'
    if case == 'runners': api.runs[3]['conclusion'] = 'failure'
    if case == 'unlisted': api.statuses = [{'id': 100, 'context': 'surprise', 'state': 'failure'}]
    if case == 'pending': api.runs[-1]['status'] = 'in_progress'
    def suite(*args):
        if case == 'throughput': raise land.Refused('owned throughput changed to FAIL')
        return {'name': 'plugins/throughput', 'status': 'PASS', 'passed': 489, 'skipped': 8}
    monkeypatch.setattr(land, 'hosted_suite', suite)
    # CI is before approval and the CAS boundary in land(); no external adapters.
    with pytest.raises(land.Refused): land.ci(api, HEAD, scoped=scoped)
    assert api.writes == []