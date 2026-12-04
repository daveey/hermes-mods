"""Scoped CI is explicit human authority, never an all-green bypass."""
import copy
import json

import pytest
from tests_landing import GitHub, HEAD, land

CARD = 't_' + '1' * 16
OWNER = 't_' + '2' * 16
REF = CARD + ':17'


def ruling():
    return {'repo': land.REPO, 'pr': 7, 'head': HEAD,
            'owned_checks': ['tests'], 'allowed_red': {'unrelated': OWNER}}


def detail():
    return {'card': {'id': CARD}, 'comments': [
        {'id': 17, 'author_kind': 'human', 'author': 'user',
         'body': 'scoped-ci-v1\n' + json.dumps(ruling())}]}


def scoped(api=None, document=None, **kwargs):
    api = api or GitHub()
    if not api.statuses:
        api.statuses = [{'id': 2, 'context': 'unrelated', 'state': 'failure'}]
    return land.land(7, HEAD, read=api, scoped_ci_ruling=REF,
                     owned_checks=['tests'], allowed_red={'unrelated': OWNER},
                     cp_read=lambda card: copy.deepcopy(document or detail()), **kwargs)


def test_scoped_success_records_authority_and_cas():
    api = GitHub()
    result = scoped(api)
    assert result['checks']['mode'] == 'scoped'
    assert result['checks']['ruling'] == REF
    assert result['checks']['allowed_red'] == {'unrelated': OWNER}
    assert len(api.writes) == 1 and f'sha={HEAD}' in api.writes[0]


@pytest.mark.parametrize('kind', ['agent', 'system', None])
def test_nonhuman_refused(kind):
    doc = detail()
    doc['comments'][0]['author_kind'] = kind
    with pytest.raises(land.Refused): scoped(document=doc)


@pytest.mark.parametrize('field,value', [('repo', 'other/repo'), ('pr', 8), ('head', 'b' * 40),
                                         ('owned_checks', ['other']), ('allowed_red', {'unrelated': CARD})])
def test_scope_mismatch_refused(field, value):
    doc = detail()
    policy = ruling()
    policy[field] = value
    doc['comments'][0]['body'] = 'scoped-ci-v1\n' + json.dumps(policy)
    with pytest.raises(land.Refused): scoped(document=doc)


@pytest.mark.parametrize('case', ['missing', 'owned-red', 'owned-pending', 'unlisted', 'pending',
                                  'wrong-head', 'duplicate-suite-red', 'required', 'ruleset'])
def test_ci_boundaries(case):
    api = GitHub()
    api.statuses = [{'id': 2, 'context': 'unrelated', 'state': 'failure'}]
    if case == 'missing': api.runs = []
    if case == 'owned-red': api.runs[0]['conclusion'] = 'failure'
    if case == 'owned-pending': api.runs[0]['status'] = 'in_progress'
    if case == 'unlisted': api.statuses[0]['context'] = 'surprise'
    if case == 'pending': api.statuses[0]['state'] = 'pending'
    if case == 'wrong-head': api.runs[0]['head_sha'] = 'b' * 40
    if case == 'duplicate-suite-red':
        api.runs.append({**api.runs[0], 'id': 3, 'check_suite': {'id': 102}, 'conclusion': 'failure'})
    if case == 'required': api.required = ['unrelated']
    if case == 'ruleset':
        api.rules = [{'type': 'required_status_checks', 'parameters': {
            'required_status_checks': [{'context': 'unrelated', 'integration_id': -1}]}}]
    with pytest.raises(land.Refused): scoped(api)
    assert not api.writes


def test_default_still_all_green():
    api = GitHub()
    api.statuses = [{'id': 2, 'context': 'unrelated', 'state': 'failure'}]
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


def test_unreadable_cp_fails_closed():
    def fail(card): raise OSError('offline')
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=GitHub(), scoped_ci_ruling=REF, owned_checks=['tests'],
                  allowed_red={'unrelated': OWNER}, cp_read=fail)


@pytest.mark.parametrize('case', ['wrong-card', 'missing-comment', 'duplicate-comment', 'prose'])
def test_comment_identity_and_format(case):
    doc = detail()
    if case == 'wrong-card': doc['card']['id'] = OWNER
    if case == 'missing-comment': doc['comments'] = []
    if case == 'duplicate-comment': doc['comments'] *= 2
    if case == 'prose': doc['comments'][0]['body'] = 'Looks good, ignore CI'
    with pytest.raises(land.Refused): scoped(document=doc)


def test_no_network_in_transport_test(monkeypatch):
    monkeypatch.setattr(land, '_load_helper_vars', lambda p: {
        'config': lambda *a, **k: ('http://127.0.0.1:1', 'fixture'),
        'get_card': lambda *a, **k: detail()})
    assert land.control_plane_card(CARD) == detail()
