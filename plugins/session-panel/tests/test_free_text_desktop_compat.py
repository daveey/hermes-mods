"""Desktop compatibility for free-text (`answer-text`) choices.

The shipped desktop plugin.js reads only `row.options` (it ignores `allow_free_text` /
`free_text_choice_id`) and renders every option that carries a `choice_id` as an enabled button.
The model therefore keeps retaining the free-text choice as the LAST legacy option, while still
emitting the new `allow_free_text` / `free_text_*` fields. Pure, no live store/network.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model = _load('panel_model_free_text_compat', 'model.py')
brief = _load('panel_brief_free_text_compat', 'brief.py')
NOW = 1795281000


def _bundle(*requests):
    return {'computed_at': NOW, 'tasks': [], 'done': [], 'cards': {}, 'requests': list(requests)}


def _ask(request):
    needs_you = model.reduce_panel(_bundle(request), now=NOW)['sections']['needs_you']
    assert len(needs_you) == 1
    return needs_you[0]


def _request(choices, **extra):
    return {'source': 'aurora', 'requestId': 'q', 'revision': 2, 'state': 'open', 'title': 'Choose a route',
            'scope': {'markdown': 'Pick one.', 'complete': True}, 'choices': choices, **extra}


FAST = {'id': 'fast', 'label': 'Fast', 'effect': 'approve'}
SLOW = {'id': 'slow', 'label': 'Slow', 'effect': 'approve'}
FREE = {'id': 'answer-text', 'label': 'Answer in your own words', 'effect': 'answer'}


def test_input_only_ask_keeps_enabled_answer_text_option_for_legacy_desktop():
    row = _ask(_request([FREE], kind='input'))
    assert [(o['letter'], o['choice_id'], o['name']) for o in row['options']] == [
        ('A', 'answer-text', 'Answer in your own words')]
    assert row['allow_free_text'] is True
    assert row['free_text_choice_id'] == 'answer-text'
    # Desktop enables an option when it has a choice_id and the row has a matching decide action.
    assert any(a['kind'] == 'decide' and a['request_id'] == 'q' and a['revision'] == 2 for a in row['actions'])


def test_answer_text_is_retained_after_real_options_with_next_letter():
    row = _ask(_request([FAST, SLOW, FREE]))
    assert [(o['letter'], o['choice_id']) for o in row['options']] == [
        ('A', 'fast'), ('B', 'slow'), ('C', 'answer-text')]
    assert row['options'][2]['name'] == 'Answer in your own words'
    assert row['options'][2]['recommended'] is False
    assert row['allow_free_text'] is True and row['free_text_choice_id'] == 'answer-text'


def test_own_words_label_with_other_id_is_retained_with_its_own_choice_id():
    row = _ask(_request([FAST, {'id': 'text', 'label': 'Reply in your own words', 'effect': 'answer'}]))
    assert [o['choice_id'] for o in row['options']] == ['fast', 'text']
    assert row['free_text_choice_id'] == 'text'


def test_structured_brief_options_still_retain_free_text_after_last_letter():
    structured = {'version': 1, 'options': [
        {'choice_id': 'fast', 'label': 'Fast', 'letter': 'A', 'recommended': True},
        {'choice_id': 'slow', 'label': 'Slow', 'letter': 'B'}]}
    row = _ask(_request([FAST, SLOW, FREE], brief=structured))
    assert [(o['letter'], o['choice_id']) for o in row['options']] == [
        ('A', 'fast'), ('B', 'slow'), ('C', 'answer-text')]
    assert row['recommend_letter'] == 'A'


def test_no_free_text_choice_means_no_synthetic_option():
    # kind=input without an actual choice has nothing for a legacy button to submit.
    row = _ask(_request([], kind='input'))
    assert row['options'] == []
    assert row['allow_free_text'] is True
    row = _ask(_request([FAST, SLOW]))
    assert [o['choice_id'] for o in row['options']] == ['fast', 'slow']
    assert row['allow_free_text'] is False


def test_needs_context_still_hides_every_option_including_free_text():
    row = _ask(_request([FAST, FREE], state='needs_context'))
    assert row['options'] == []


def test_project_brief_semantics_unchanged_real_options_stay_free_text_free():
    projected = brief.project_brief(_request([FAST, SLOW, FREE]), {}, title='Choose a route')
    assert [o['choice_id'] for o in projected['options']] == ['fast', 'slow']
    assert projected['ask_kind'] == 'decision'
    assert projected['allow_free_text'] is True
    assert projected['legacy_free_text_option']['choice_id'] == 'answer-text'
    assert projected['legacy_free_text_option']['letter'] == 'C'
    assert brief.project_brief(_request([FAST, SLOW]), {})['legacy_free_text_option'] is None


def test_legacy_request_keeps_shared_core_schema_and_answer_text():
    request = _request([FREE], kind='input')
    request.pop('source')
    row = _ask(request)
    assert [o['choice_id'] for o in row['options']] == ['answer-text']
    assert 'allow_free_text' not in row
    assert 'ask_kind' not in row
    assert 'consequence' not in row['options'][0]


def test_aurora_card_routes_enriched_brief_without_request_source_marker():
    request = _request([FREE], kind='input')
    request.pop('source')
    row = model.ask({'id': 't_example', 'source': 'aurora'}, request)
    assert row['allow_free_text'] is True
    assert [o['choice_id'] for o in row['options']] == ['answer-text']


def test_legacy_ready_row_keeps_shared_core_schema():
    bundle = _bundle()
    bundle['tasks'] = [{'id': 't_example', 'status': 'ready', 'ready_since': NOW - 60}]
    row = model.reduce_panel(bundle, now=NOW)['sections']['ready'][0]
    assert 'ready_since' not in row
