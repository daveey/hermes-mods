"""Pure captured CI preflight; no production land/main or real transport calls."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('pure_preflight', Path(__file__).with_name('preflight.py'))
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
HEAD = 'a' * 40


@pytest.fixture
def data():
    return dict(head=HEAD, branch={'protection': {'required_status_checks': {'contexts': ['tests'], 'checks': []}}},
                rules=[], runs=[dict(id=1, name='tests', head_sha=HEAD, app={'id': 9},
                check_suite={'id': 101}, status='completed', conclusion='success')], statuses=[])


def test_required_exact_head_healthy(data):
    assert preflight.check(data) == {'mode': 'required', 'observed': 1}


@pytest.mark.parametrize('field,value', [('head_sha', 'b'*40), ('conclusion', 'failure'),
                                        ('conclusion', 'neutral'), ('status', 'in_progress')])
def test_required_ci_refuses_stale_or_unsuccessful(data, field, value):
    data['runs'][0][field] = value
    with pytest.raises(ValueError):
        preflight.check(data)


def test_ruleset_app_identity_and_missing_checks(data):
    data['rules'] = [dict(type='required_status_checks', parameters=dict(
        required_status_checks=[dict(context='tests', integration_id=10)]))]
    with pytest.raises(ValueError):
        preflight.check(data)
    data['runs'][0]['app']['id'] = 10
    assert preflight.check(data)['mode'] == 'required'


def test_distinct_suites_cannot_hide_failed_duplicate(data):
    data['runs'].append({**data['runs'][0], 'id': 2, 'check_suite': {'id': 102}, 'conclusion': 'failure'})
    with pytest.raises(ValueError):
        preflight.check(data)


def test_no_required_checks_retains_all_green_policy(data):
    data['branch']['protection']['required_status_checks']['contexts'] = []
    assert preflight.check(data)['mode'] == 'all'
    data['statuses'] = [dict(id=1, context='other', state='failure')]
    with pytest.raises(ValueError):
        preflight.check(data)


def test_missing_required_inventory_is_not_no_required(data):
    data['branch'] = {}
    with pytest.raises(ValueError):
        preflight.check(data)
