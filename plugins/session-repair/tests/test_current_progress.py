"""Current CP board visibility, not a claim about runtime/session progress.

Exact CP aef6f070: comments are in detail.comments, NOT card_events;
heartbeat_run updates card.updated_at and run/card heartbeat but emits no
ordinary heartbeat card_event. Every probe uses actual authenticated core HTTP.
"""
import copy
import pytest
from sr_helpers import load, PLUGIN

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW
from test_current_scan import S, detail, iso, run_scan

RULE = 'BS-no-progress'


def live(age=4 * 3600, *, now=NOW):
    beat = iso(now - 30)
    row = card(status='running', current_run_id='r1', lease_owner='worker',
               last_heartbeat_at=beat, lease_expires_at=iso(now + 60), updated_at=beat)
    run = {'id': 'r1', 'worker_id': 'worker', 'status': 'running',
           'started_at': iso(now-age), 'last_heartbeat_at': beat,
           'lease_expires_at': row['lease_expires_at'], 'ended_at': None}
    return row, detail(row, runs=[run])


def comment(at, *, cid=1, body='A board report', author_kind='agent'):
    return {'id': cid, 'author': 'worker', 'author_kind': author_kind,
            'body': body, 'created_at': iso(at)}


def test_exact_live_run_visibility_ceiling_is_manual_not_a_stall_or_wake():
    row, d = live()
    result = run_scan(row, d, [RULE])
    f, = result['findings']
    assert f['variant'] == 'runtime_unverified'
    assert f['evidence']['runtime_live'] is True
    assert f['evidence']['runtime_progress'] == 'unknown'
    assert f['evidence']['board_silent_s'] == 4 * 3600
    assert f['evidence']['run_id'] == 'r1'
    assert 'runtime progress unknown' in f['summary']
    assert not f['fix']['commands'] and f['fix']['kind'] == 'card'
    assert result['coverage'][RULE] == 'partial' and result['error_count']
    assert result['_progress_snapshots'] == {}, 'no unqualified chat snapshot may be persisted'


@pytest.mark.parametrize('age,expected', [(14399, False), (14400, True), (14401, True)])
def test_visibility_uses_source_anchor_not_card_updated_by_heartbeat(age, expected):
    row, d = live(age)
    assert bool(run_scan(row, d, [RULE])['findings']) is expected


@pytest.mark.parametrize('signal', ['comment', 'phase', 'progress_credit', 'unknown_event', 'bare_card_update'])
def test_every_canonical_report_conservatively_rearms_visibility(signal):
    row, d = live(8 * 3600)
    if signal == 'comment':
        d['comments'] = [comment(NOW - 100)]
    elif signal == 'bare_card_update':
        row['updated_at'] = iso(NOW - 10)
    else:
        kind = {'phase': 'run.phase_changed', 'progress_credit': 'card.progress_credit',
                'unknown_event': 'future.producer.report'}[signal]
        d['events'] = [{'id': 10, 'run_id': 'r1', 'kind': kind, 'actor': 'worker',
                        'payload': {}, 'created_at': iso(NOW - 100)}]
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and not result['refusals']
    # We do NOT label unknown events, comments or credit markers semantic progress.
    assert result['progress'] == {} and result['_progress_snapshots'] == {}


@pytest.mark.parametrize('changes', [
    {'holds': [{'kind': 'spend', 'clear_authority': 'human'}]},
    {'budget': {'exceeded': True}}, {'circuit_breaker': {'tripped': True}},
    {'unmet_dependencies': 1}, {'admission_hold': {'reason': 'quota'}},
    {'blocking_question': 'approve?'}, {'metadata': {'no_followup': True}},
    {'metadata': {'spend': {'approved': False}}},
])
def test_runtime_ceiling_never_overrides_hold_spend_or_admission(changes):
    row, d = live()
    row.update(copy.deepcopy(changes))
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and result['refusals']


@pytest.mark.parametrize('change', ['run', 'worker', 'lease', 'second_run', 'ended',
    'stale_beat', 'future_beat', 'pre_admission_beat', 'missing_card_beat', 'mismatched_card_beat',
    'expired_lease', 'missing_run_beat', 'wait', 'null_worker', 'empty_worker'])
def test_visibility_requires_exact_fresh_current_runtime_custody(change):
    row, d = live()
    run = d['runs'][0]
    if change == 'run': run['id'] = 'foreign'
    if change == 'worker': run['worker_id'] = 'foreign'
    if change == 'lease': run['lease_expires_at'] = iso(NOW + 61)
    if change == 'second_run': d['runs'].append({**run, 'id': 'other'})
    if change == 'ended': run['ended_at'] = iso(NOW-1)
    if change == 'stale_beat': run['last_heartbeat_at'] = row['last_heartbeat_at'] = iso(NOW-301)
    if change == 'future_beat': run['last_heartbeat_at'] = iso(NOW+1)
    if change == 'pre_admission_beat': run['last_heartbeat_at'] = iso(NOW-14401)
    if change == 'missing_card_beat': row.pop('last_heartbeat_at')
    if change == 'mismatched_card_beat': row['last_heartbeat_at'] = iso(NOW-31)
    if change == 'expired_lease': run['lease_expires_at'] = row['lease_expires_at'] = iso(NOW-1)
    if change == 'missing_run_beat': run.pop('last_heartbeat_at')
    if change == 'wait': row['waits'] = [{'state': 'waiting', 'kind': 'ci'}]
    if change == 'null_worker': row['lease_owner'] = run['worker_id'] = None
    if change == 'empty_worker': row['lease_owner'] = run['worker_id'] = ''
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and (result['error_count'] or result['refusals'])


@pytest.mark.parametrize('history', [None, {}, '[]', [None], [{'id': 1}],
    [comment(NOW+1)], [comment(NOW-1), comment(NOW-2)],
    [{**comment(NOW-1), 'id': True}], [{**comment(NOW-1), 'body': None}],
    [{**comment(NOW-1), 'author': None}], [{**comment(NOW-1), 'author_kind': None}]])
def test_comment_coverage_cannot_be_missing_malformed_future_or_duplicate(history):
    row, d = live()
    d['comments'] = history
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and result['error_count']
    assert result['coverage'][RULE] == 'unavailable'


def test_missing_comment_key_is_unavailable_not_empty():
    row, d = live()
    d.pop('comments', None)
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and result['coverage'][RULE] == 'unavailable'


def test_comment_without_event_suppresses_old_review_silence_and_is_immutable():
    row = card(status='review', updated_at=iso(NOW-7200))
    d = detail(row)
    d['comments'] = [comment(NOW-1)]
    result = run_scan(row, d, ['BS-review-no-reviewer'])
    assert not result['findings'] and not result['error_count']
    with wire([row], d) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        assert src.load()
        e = src.detail('t_owned')
        assert e.comments[0]['body'] == 'A board report'
        with pytest.raises(TypeError):
            e.comments[0]['body'] = 'rewritten'


@pytest.mark.parametrize('body,author_kind', [('[session-repair] own notice', 'agent'),
                                            ('system report', 'system'), ('human report', 'human')])
def test_report_age_is_conservative_not_semantic_progress(body, author_kind):
    row, d = live(8*3600)
    d['comments'] = [comment(NOW-1, body=body, author_kind=author_kind)]
    result = run_scan(row, d, [RULE])
    assert not result['findings'] and not result['progress']


@pytest.mark.parametrize('rule', ['BS-unexplained-wait', 'BS-long-wait', 'BS-parent-done'])
def test_comment_without_card_event_resets_each_shared_activity_grace(rule):
    if rule == 'BS-unexplained-wait':
        from test_current_unexplained_wait import case
        row, data = case()
        rows, histories = [row], {row['id']: data}
    elif rule == 'BS-long-wait':
        from test_current_producer_wait import producer
        row, data = producer()
        rows, histories = [row], {row['id']: data}
    else:
        from test_current_card_wait import case
        rows, histories = case()
        data = histories['t_target']
    # A positive control first: absence assertions cannot pass on unavailable
    # histories or a constructor that never had a candidate diagnosis.
    with wire(rows, details=histories) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        before = S.current_scan(rules=[rule], source=src, now=NOW)
    assert len(before['findings']) == 1, before
    data['comments'] = [comment(NOW-1)]
    with wire(rows, details=histories) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        after = S.current_scan(rules=[rule], source=src, now=NOW)
    assert not after['findings'] and not after['refusals']


@pytest.mark.parametrize('kind', ['producer', 'card'])
@pytest.mark.parametrize('contradiction', ['satisfied_at', 'satisfied_by', 'satisfied_reason', 'state'])
def test_projected_waiting_state_does_not_ignore_full_row_satisfaction_contradictions(kind, contradiction):
    if kind == 'producer':
        from test_current_producer_wait import producer
        row, data = producer()
        rows, histories, rule = [row], {row['id']: data}, 'BS-long-wait'
    else:
        from test_current_card_wait import case
        rows, histories = case()
        rule = 'BS-parent-done'
    wait = rows[0]['waits'][0]
    assert not {'satisfied_at', 'satisfied_by', 'satisfied_reason'} & wait.keys()
    wait[contradiction] = 'satisfied' if contradiction == 'state' else iso(NOW-100)
    with wire(rows, details=histories) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        result = S.current_scan(rules=[rule], source=src, now=NOW)
    assert not result['findings'] and result['error_count']
