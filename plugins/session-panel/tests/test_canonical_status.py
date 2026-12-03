"""Contract: PanelModel consumes the published envelope, not surrounding prose or counts."""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location('panel_status_contract', Path(__file__).resolve().parents[1] / 'model.py')
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)


def outcome(kind='done', stripe='done', revision=9):
    return {'kind': 'decision', 'status': {
        'status_version': 1, 'revision': revision, 'generation': 3,
        'identity': {'gateway': 'edge', 'profile': 'default', 'session_id': 'chat', 'owner_epoch': 'epoch'},
        'kind': kind, 'coverage': {'state': 'complete', 'reasons': []},
        'presentation': {'stripe': stripe, 'reason_codes': ['work_settled']}}}


def reduce(value, **extra):
    return model.reduce_panel({'outcome_json': value, 'tasks': [], 'done': [], 'cards': {}, **extra}, now=1000)


def test_published_status_and_revision_are_shared_by_panel_header():
    value = outcome()
    header = reduce(value)['header']
    assert header['state'] == 'done'
    assert header['status'] == value['status']
    assert header['label'] == 'done'


def test_external_canonical_wait_is_not_reclassified_from_empty_rows():
    value = outcome('waiting', 'external')
    value['status']['presentation']['reason_codes'] = ['linked_ci_deploy_wait']
    header = reduce(value)['header']
    assert header['source'] == 'canonical'
    assert header['state'] == 'waiting' and header['status'] == value['status']
    for stripe in ('external-unknown', 'unsupported', '', None):
        invalid = outcome('waiting', stripe)
        assert model.published_status(invalid) is None


def test_no_legacy_or_row_count_reclassification():
    value = outcome('unresolved', 'attention')
    task = {'id': 't_run', 'title': 'Running card', 'status': 'running', 'gateway': 'edge', 'profile': 'default', 'board': 'default',
            'execution_observations': [{'identity': {'kind': 'card', 'work_id': 't_run'}, 'state': 'running'}]}
    header = reduce(value, tasks=[task])['header']
    assert header['state'] == 'unresolved'
    assert header['label'] != 'working'
    assert header['status']['presentation']['stripe'] == 'attention'


def test_missing_malformed_or_unsupported_protocol_is_derived_never_legacy_done():
    for value in ({'kind': 'done'}, {'kind': 'done', 'status': None}, {'kind': 'done', 'status': {'status_version': 2}},
                  {'kind': 'done', 'status': {**outcome()['status'], 'revision': -1}},
                  {'kind': 'done', 'status': {**outcome()['status'], 'coverage': {'state': 'unknown', 'reasons': ['source_failed']}}},
                  {'kind': 'done', 'status': {**outcome()['status'], 'kind': 'unresolved'}},
                  {'kind': 'done', 'status': {**outcome()['status'], 'coverage': {'state': 'partial'}}}):
        header = reduce(value)['header']
        assert header['source'] == 'derived' and header['state'] == 'idle'
        assert header['status'] is None


def test_integer_valued_json_numbers_match_desktop_wire_validation():
    for key, value in (('status_version', 1.0), ('revision', 9.0), ('generation', 3.0)):
        wire = outcome()
        wire['status'][key] = value
        header = reduce(json.loads(json.dumps(wire)))['header']
        assert header['state'] == 'done', key
        assert header['status'] == wire['status'], key


def test_invalid_json_numbers_never_publish_done():
    for key in ('status_version', 'revision', 'generation'):
        for value in (True, False, '1', -1, 1.5, float('inf'), float('nan'), 9007199254740992):
            wire = outcome()
            wire['status'][key] = value
            assert reduce(wire)['header']['status'] is None, (key, value)


def test_status_revision_changes_panel_revision_without_touching_counts_or_actions():
    first, second = reduce(outcome(revision=9)), reduce(outcome(revision=10))
    assert first['revision'] != second['revision']
    assert first['sections'] == second['sections']
    assert first['header']['counts'] == second['header']['counts']


def test_nested_wire_objects_are_not_decoded_from_strings_into_canonical_status():
    for field in ('identity', 'coverage', 'presentation'):
        value = outcome()
        value['status'][field] = json.dumps(value['status'][field])
        header = reduce(value)['header']
        assert header['source'] == 'derived' and header['state'] == 'idle', field
        assert header['status'] is None, field


def test_unresolved_failed_done_card_surfaces_in_stuck_instead_of_collapsed_done():
    value = outcome('unresolved', 'attention')
    value['status']['reason'] = 'linked_work_unsuccessful'
    value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
    value['status']['failures'] = [{'id': 'card:t_qa_fail', 'state': 'failed', 'generation': 3}]
    done = [
        {'id': 't_qa_fail', 'title': 'Verify stranded-card fix live', 'status': 'done',
         'completed_at': 900, 'gateway': 'edge', 'profile': 'default', 'board': 'default',
         'result': 'QA verdict FAIL'},
        {'id': 't_pass', 'title': 'Landed fix PR', 'status': 'done',
         'completed_at': 950, 'gateway': 'edge', 'profile': 'default', 'board': 'default',
         'result': 'Merged'},
    ]
    panel = reduce(value, session='chat', profile='default', done=done)
    assert panel['header']['label'] == 'linked work needs attention'
    assert [r['id'] for r in panel['sections']['stuck']] == ['t_qa_fail']
    assert [r['id'] for r in panel['sections']['done']] == ['t_pass']
    stuck_row = panel['sections']['stuck'][0]
    assert stuck_row['reason'] == 'unsuccessful_outcome'
    assert stuck_row['completion_outcome'] == 'failed'
    assert stuck_row['detail'].startswith('completed · failed')
    assert any(a['kind'] == 'open_card' for a in stuck_row['actions'])
    assert panel['header']['counts']['stuck'] == 1
    assert panel['header']['counts']['done'] == 1


def test_unresolved_failed_card_missing_from_done_list_still_surfaces_fallback():
    value = outcome('unresolved', 'attention')
    value['status']['reason'] = 'linked_work_unsuccessful'
    value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
    value['status']['failures'] = [{'id': 'card:t_older_partial', 'state': 'partial', 'generation': 3}]
    cards = {'t_older_partial': {'gateway': 'edge', 'profile': 'default', 'board': 'default',
                                 'detail': {'task': {'id': 't_older_partial', 'title': 'Older QA check', 'status': 'done'}}}}
    panel = reduce(value, session='chat', profile='default', done=[], cards=cards)
    assert [r['id'] for r in panel['sections']['stuck']] == ['t_older_partial']
    stuck_row = panel['sections']['stuck'][0]
    assert stuck_row['title'] == 'Older QA check'
    assert stuck_row['completion_outcome'] == 'partial'
    assert stuck_row['detail'] == 'completed · partial'


def test_unresolved_failed_card_does_not_duplicate_active_card_or_leak_foreign_session():
    value = outcome('unresolved', 'attention')
    value['status']['reason'] = 'linked_work_unsuccessful'
    value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
    value['status']['failures'] = [{'id': 'card:t_reopened', 'state': 'failed', 'generation': 3}]
    task = {'id': 't_reopened', 'title': 'Reopened QA', 'status': 'ready',
            'gateway': 'edge', 'profile': 'default', 'board': 'default'}
    panel = reduce(value, session='chat', profile='default', tasks=[task])
    assert [r['id'] for r in panel['sections']['ready']] == ['t_reopened']
    assert panel['sections']['stuck'] == []

    # Foreign session identity must not leak failed cards into another chat's stuck section.
    done = [{'id': 't_reopened', 'title': 'Other chat card', 'status': 'done',
             'completed_at': 900, 'gateway': 'edge', 'profile': 'default', 'board': 'default'}]
    foreign = reduce(value, session='different_chat', profile='default', done=done)
    assert foreign['sections']['stuck'] == []
    assert [r['id'] for r in foreign['sections']['done']] == ['t_reopened']

    # Foreign gateway status envelope must not leak failed cards into this gateway's stuck section.
    foreign_gw = reduce(value, session='chat', profile='default', gateway='other_gw', done=done)
    assert foreign_gw['sections']['stuck'] == []
    assert [r['id'] for r in foreign_gw['sections']['done']] == ['t_reopened']


def test_unresolved_failed_card_fallback_owner_qualifies_cards_and_wire_has_no_double_sep():
    value = outcome('unresolved', 'attention')
    value['status']['reason'] = 'linked_work_unsuccessful'
    value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
    value['status']['failures'] = [{'id': 'card:t_fail', 'state': 'failed', 'generation': 3}]
    # Foreign card in bundle['cards'] with colliding bare id and non-terminal status must not leak.
    cards = {'t_fail': {'gateway': 'foreign_gw', 'profile': 'default', 'board': 'default',
                        'detail': {'task': {'id': 't_fail', 'title': 'Foreign title', 'status': 'running'}}}}
    panel = reduce(value, session='chat', profile='default', gateway='edge', done=[], cards=cards)
    stuck_row = panel['sections']['stuck'][0]
    assert stuck_row['title'] == 't_fail'
    assert stuck_row['actionability']['action'] == 'resolve_failed_outcome'

    # wire=True static detail must not contain a double separator ('·  ·').
    done = [{'id': 't_fail', 'title': 'QA card', 'status': 'done',
             'completed_at': 900, 'gateway': 'edge', 'profile': 'default', 'board': 'default',
             'result': 'QA verdict FAIL'}]
    wired = model.reduce_panel({'outcome_json': value, 'session': 'chat', 'profile': 'default',
                                'gateway': 'edge', 'tasks': [], 'done': done, 'cards': {}},
                               now=1000, wire=True)
    assert '·  ·' not in wired['sections']['stuck'][0]['detail']


def test_no_unexplained_attention_invariant_covers_all_canonical_failure_kinds():
    """Invariant: every canonical failure in an attention/stuck status maps to a visible non-done row."""
    cases = [
        [{'id': 'card:t_fail_1', 'state': 'failed', 'generation': 3}],
        [{'id': 'subagent:sub_123', 'state': 'failed', 'generation': 3}],
        [{'id': 'process:proc_456', 'state': 'exited_nonzero', 'generation': 3}],
        [{'id': 'own_turn', 'state': 'failed', 'generation': 3}],
        [
            {'id': 'card:t_fail_1', 'state': 'partial', 'generation': 3},
            {'id': 'subagent:sub_123', 'state': 'failed', 'generation': 3},
            {'id': 'process:proc_456', 'state': 'failed', 'generation': 3},
            {'id': 'own_turn', 'state': 'failed', 'generation': 3},
        ],
    ]
    for failures in cases:
        value = outcome('unresolved', 'attention')
        value['status']['reason'] = 'linked_work_unsuccessful'
        value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
        value['status']['failures'] = failures
        panel = reduce(value, session='chat', profile='default', gateway='edge')
        visible = [
            row
            for section in ('needs_you', 'stuck', 'running', 'waiting', 'ready')
            for row in panel['sections'][section]
        ]
        visible_ids = {row['id'] for row in visible}
        for entry in failures:
            raw_id = entry['id']
            expected_id = raw_id.split(':', 1)[1] if ':' in raw_id else raw_id
            assert expected_id in visible_ids, (failures, visible_ids)
        assert len(panel['sections']['stuck']) == len(failures)


def test_non_card_failures_deduplicate_against_visible_runtime_rows():
    value = outcome('unresolved', 'attention')
    value['status']['reason'] = 'linked_work_unsuccessful'
    value['status']['presentation']['reason_codes'] = ['linked_work_unsuccessful']
    value['status']['failures'] = [
        {'id': 'subagent:sub_live', 'state': 'failed', 'generation': 3},
        {'id': 'process:proc_gone', 'state': 'failed', 'generation': 3},
    ]
    panel = reduce(
        value,
        session='chat',
        profile='default',
        gateway='edge',
        subagents=[{'id': 'sub_live', 'title': 'Live subagent', 'gateway': 'edge', 'profile': 'default'}],
        processes=[],
    )
    # sub_live is already surfaced in waiting (runtime row); proc_gone is missing so it surfaces in stuck.
    assert [r['id'] for r in panel['sections']['stuck']] == ['proc_gone']
    assert any(r['id'] == 'sub_live' for r in panel['sections']['waiting'] + panel['sections']['running'])

    # Foreign-gateway subagent with colliding bare id must NOT suppress local failure or leak its title.
    foreign_sub = reduce(
        value,
        session='chat',
        profile='default',
        gateway='edge',
        subagents=[{'id': 'sub_live', 'title': 'Foreign subagent', 'gateway': 'foreign_gw', 'profile': 'default'}],
        processes=[],
    )
    stuck_by_id = {r['id']: r for r in foreign_sub['sections']['stuck']}
    assert 'sub_live' in stuck_by_id
    assert stuck_by_id['sub_live']['title'] == 'Subagent sub_live'

    # owned_card must reject a record where rec.gateway matches but detail.owner contradicts.
    contradicting = {'t_fail': {'gateway': 'edge', 'profile': 'default', 'board': 'default',
                                'detail': {'owner': 'foreign_gw', 'task': {'id': 't_fail', 'title': 'Foreign replica'}}}}
    assert model.owned_card({'id': 't_fail', 'gateway': 'edge', 'profile': 'default', 'board': 'default'},
                            {'gateway': 'edge', 'cards': contradicting}) == {}
