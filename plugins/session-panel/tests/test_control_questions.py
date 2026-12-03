"""Fallback control asks preserve question custody, never actionable authority."""
import copy

import pytest

from test_model import NOW, bundle, canonical_outcome, model
from control_question_fixtures import snapshots, QUESTION


def source():
    out = canonical_outcome('decision')
    out['status']['presentation']['reason_codes'] = ['human_ask']
    out['status']['items'] = [dict(id='step', question=QUESTION, state='open', choices=[{'label': 'Europe'}, {'label': 'America'}])]
    return bundle(session='chat', gateway='edge', profile='default', outcome_json=out)


def test_unmatched_question_preserves_exact_text_and_has_no_binding():
    b = source()
    before = copy.deepcopy(b)
    got = model.reduce_panel(b, now=NOW)
    row, = got['sections']['needs_you']
    assert row['title'] == QUESTION
    assert [o['name'] for o in row['options']] == ['Europe', 'America']
    assert not row['request_id'] and not row['actions']
    assert all(o['choice_id'] is None for o in row['options'])
    assert got['header']['counts']['needs_you'] == 1
    assert b == before
    assert model.reduce_panel(b, now=NOW)['revision'] == got['revision']
    b['outcome_json']['status']['items'][0]['question'] = 'Another real question?'
    assert model.reduce_panel(b, now=NOW)['revision'] != got['revision']


@pytest.mark.parametrize('change', ['invalid', 'unknown', 'stale', 'future', 'wrong_session', 'wrong_profile', 'wrong_gateway', 'error', 'answered', 'no_question', 'not_items'])
def test_invalid_or_stale_envelope_does_not_create_human_ask(change):
    b = source()
    status = b['outcome_json']['status']
    if change == 'invalid': status['status_version'] = True
    elif change == 'unknown': status['coverage']['state'] = 'unknown'
    elif change == 'stale': b['computed_at'] = NOW - 61
    elif change == 'future': b['computed_at'] = NOW + 1
    elif change.startswith('wrong_'): status['identity'][change[6:] if change != 'wrong_session' else 'session_id'] = 'foreign'
    elif change == 'error': b['input_errors'] = ['canonical inputs unavailable']
    elif change == 'answered': status['items'][0]['state'] = 'answered'
    elif change == 'no_question': status['items'][0]['question'] = ''
    elif change == 'not_items': status['items'] = {'id': 'step'}
    assert not model.reduce_panel(b, now=NOW)['sections']['needs_you']


@pytest.mark.parametrize('state', ['open', 'resolved', 'withdrawn'])
def test_exact_request_owner_dedup_including_retirement(state):
    b = source()
    owner = dict(gatewayId='install:owner', profile='default', storedSessionId='chat')
    b['outcome_json']['status']['items'][0]['request_ref'] = dict(request_id='r1', **owner)
    r = dict(requestId='r1', owner=owner, state=state, title=QUESTION, choices=[], revision=1)
    got = model.reduce_panel(b, now=NOW, requests=[r])
    assert not any(r['kind'] == 'control' for r in got['sections']['needs_you'])
    other = copy.deepcopy(r)
    other['owner']['gatewayId'] = 'foreign'
    assert any(r['kind'] == 'control' for r in model.reduce_panel(b, now=NOW, requests=[other])['sections']['needs_you'])


def test_real_ledger_refresh_mirror_and_pending_answer():
    cases = snapshots()
    if not cases:
        pytest.skip('core absent')
    for name in ('ledger_only', 'mirror_missing', 'mirrored'):
        case = cases[name]
        assert case['bundle']['outcome_json']['status']['kind'] == 'decision'
        row, = case['model']['sections']['needs_you']
        assert row['title'] == QUESTION
    for name in ('ledger_only', 'mirror_missing'):
        assert not cases[name]['model']['sections']['needs_you'][0]['actions']
    assert cases['mirrored']['model']['sections']['needs_you'][0]['request_id']
    assert cases['pending_answer']['bundle']['outcome_json']['status']['kind'] == 'waiting'
    assert 'human_ask' not in cases['pending_answer']['bundle']['outcome_json']['status']['presentation']['reason_codes']
    assert not cases['pending_answer']['model']['sections']['needs_you']


def test_card_controls_do_not_duplicate_card_hydration():
    from test_model import human, task
    b = source()
    b['tasks'] = [task('card-one', human_request=human(), wait={'wait_state': 'human'})]
    b['outcome_json']['status']['items'][0]['card_id'] = 'card-one'
    assert len(model.reduce_panel(b, now=NOW)['sections']['needs_you']) == 1


def test_legacy_alias_retirement_is_owner_qualified():
    b = source()
    owner = dict(gatewayId='edge', profile='default', storedSessionId='chat')
    r = dict(requestId='canonical', state='withdrawn', owner=owner, aliases=[dict(type='user_step', id='step', gatewayId='edge', profile='default')])
    assert not model.reduce_panel(b, now=NOW, requests=[r])['sections']['needs_you']
    r['owner'] = dict(owner, profile='other')
    assert len(model.reduce_panel(b, now=NOW, requests=[r])['sections']['needs_you']) == 1


def test_needs_context_is_visible_but_cannot_approve():
    b = source()
    b['outcome_json']['status']['items'][0]['state'] = 'needs_context'
    row, = model.reduce_panel(b, now=NOW)['sections']['needs_you']
    assert row['title'] == QUESTION and not row['actions']
    assert all(o['choice_id'] is None for o in row['options'])


def test_runtime_only_input_errors_preserve_unmatched_control_questions():
    b = source()
    b['input_errors'] = [
        'rentals unavailable',
        'subagent_session_activity unavailable',
        'process_session_activity unavailable',
        'subagent title unavailable',
        'subagent inventory adapter unavailable',
        'process inventory unknown: missing identity',
        'rental inventory adapter unavailable',
    ]
    got = model.reduce_panel(b, now=NOW)
    row, = got['sections']['needs_you']
    assert row['kind'] == 'control'
    assert row['title'] == QUESTION
    assert [o['name'] for o in row['options']] == ['Europe', 'America']

    for ask_err in (
        'canonical inputs unavailable',
        'aurora asks unavailable',
        'user-steps requests unavailable',
        'session outcome unavailable',
        'cards unavailable',
    ):
        blocked = source()
        blocked['input_errors'] = ['rentals unavailable', ask_err]
        assert not model.reduce_panel(blocked, now=NOW)['sections']['needs_you']
