"""PR #684 review regressions, hermetic (disposable HERMES_HOME, fake extractor, no network/CP/hub).

1. Option identity: a plain-label canonical choice binds to its source option by label, never by a display
   letter invented from the choice order, so a reordered choice list keeps each option's own consequence and
   the source recommendation ("Recommend: A") still lands on the source's option A.
2. A reused canonical ask whose brief is incomplete (needs_context) is never collapsed into a tile directive.
"""
import pytest

from test_user_steps import add_session, core, fake_llm, home, ledger  # noqa: F401

brief_contract = core._brief_contract
OWNER = {'gatewayId': 'test-gateway', 'profile': 'default', 'storedSessionId': 'session-a'}
KEEP = 'Preserves recovery history; costs $20.'
DELETE = 'Permanently destroys recovery history; free.'
SOURCE = ('Situation: The disks are full and we need to make room.\nOptions:\n'
          f'A: Keep backups \u2014 {KEEP}\n'
          f'B: Delete backups \u2014 {DELETE}\n'
          'Recommend: A because preserving recovery is worth the cost.')


def request(labels, paragraph=SOURCE):
    step = {'id': 'us_fixture', 'text': 'Choose a backup retention policy', 'kind': 'choose',
            'paragraph': paragraph, 'verbatim_span': 'Choose a backup retention policy', 'options': labels}
    return core.legacy_request(OWNER, step, {'type': 'step', 'stepId': step['id'], 'sessionId': 'session-a'})


def by_label(req):
    return {o['label']: o for o in req['brief']['options']}


@pytest.mark.parametrize('labels', [['Keep backups', 'Delete backups'], ['Delete backups', 'Keep backups']])
def test_plain_labels_keep_their_own_consequence_in_any_order(home, labels):
    req = request(labels)
    opts = by_label(req)
    assert [o['label'] for o in req['brief']['options']] == labels
    assert opts['Keep backups']['consequence'] == KEEP
    assert opts['Delete backups']['consequence'] == DELETE


@pytest.mark.parametrize('labels', [['Keep backups', 'Delete backups'], ['Delete backups', 'Keep backups']])
def test_source_recommendation_follows_source_option_when_reordered(home, labels):
    brief = request(labels)['brief']
    opts = by_label({'brief': brief})
    assert [o['label'] for o in brief['options'] if o['recommended']] == ['Keep backups']
    assert brief['recommendation']['choice_id'] == opts['Keep backups']['choice_id']
    assert not opts['Delete backups']['recommended']
    # The display letters stay a unique A/B per option, whatever the order.
    assert sorted(o['letter'] for o in brief['options']) == ['A', 'B']


def brief_for(labels):
    choices = [{'id': f'c{i}', 'label': label} for i, label in enumerate(labels)]
    return brief_contract.build_brief(kind='choice', title='Retention', scope_markdown=SOURCE, choices=choices)


def test_explicit_letter_labels_still_match_by_letter():
    brief = brief_for(['B \u2014 Delete backups', 'A \u2014 Keep backups'])
    opts = {o['letter']: o for o in brief['options']}
    assert opts['A']['consequence'] == KEEP and opts['B']['consequence'] == DELETE
    assert opts['A']['recommended'] and not opts['B']['recommended']
    assert brief['recommendation']['choice_id'] == 'c1'


def test_unmatched_labels_never_borrow_a_positional_definition():
    # Neither label names a source option: nothing may be attributed by position.
    brief = brief_for(['Wipe everything', 'Retain everything'])
    assert [o['consequence'] for o in brief['options']] == ['', '']
    assert not any(o['recommended'] for o in brief['options'])
    assert 'recommendation' not in brief


def test_one_matched_label_does_not_pull_in_a_positional_neighbour():
    brief = brief_for(['Wipe everything', 'Keep backups'])
    assert [o['consequence'] for o in brief['options']] == ['', KEEP]
    assert brief['recommendation']['choice_id'] == 'c1'


def test_build_brief_reorder_directly():
    brief = brief_for(['Delete backups', 'Keep backups'])
    assert [o['consequence'] for o in brief['options']] == [DELETE, KEEP]
    assert brief['recommendation']['choice_id'] == 'c1'


# ---- reused incomplete canonical ask ----------------------------------------------------------------------

REPLY = 'Please answer the two questions about backup retention.'
RAW = {'text': 'Answer the two questions about backup retention', 'kind': 'input',
       'verbatim_span': REPLY, 'options': []}


def test_reused_incomplete_ask_is_not_collapsed(home):
    add_session(home, 'session-a')
    lg, st, owner = ledger(home), core.ActionStore(), core.server_owner('session-a')
    llm = fake_llm({'steps': [RAW], 'resolved': [], 'repeats': []})
    first = core.process_reply(REPLY, 'session-a', ledger=lg, action_store=st, action_owner=owner, llm=llm)
    req = st.get(owner, first['steps'][0]['requestId'])
    assert first['text'] is None and req['state'] == 'needs_context'
    assert not brief_contract.brief_allows_collapse(req)
    second = core.process_reply(REPLY, 'session-a', ledger=lg, action_store=st, action_owner=owner, llm=llm)
    req = st.get(owner, second['steps'][0]['requestId'])
    assert req['state'] == 'needs_context' and not brief_contract.brief_allows_collapse(req)
    assert second['steps'][0]['requestId'] == first['steps'][0]['requestId']
    assert second['text'] is None
    assert '::user-step' not in (second['text'] or '')
