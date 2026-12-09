"""Settled retained disposition through the real board adapter, not event-tail guesses."""
import json
import pytest
from test_direct_aurora_asks import fake_cp, _load, _make_reader
from test_model import model, task, bundle, NOW, human

TEXT = 'stopped · incomplete · evidence retained · no action needed'


from retained_fixture import retained_bundle


def one(b):
    return next(r for rows in model.reduce_panel(b, now=NOW)['sections'].values() for r in rows)


@pytest.mark.parametrize('normal_reader', [False, True], ids=['direct-fallback', 'normal-reader'])
@pytest.mark.parametrize('wire_dates', [False, True], ids=['epoch', 'iso-wire'])
def test_historical_retention_does_not_end_current_spend_review(fake_cp, tmp_path, monkeypatch, normal_reader, wire_dates):
    api = _load('_retained_cp_api', 'dashboard/plugin_api.py')
    reader = _make_reader(api, tmp_path)
    value = retained_bundle(api, fake_cp, reader, normal_reader=normal_reader, wire_dates=wire_dates)
    row = one(value)
    assert 'owner has not decided' in row['detail']
    assert 'retained_disposition' not in row
    assert not model.reduce_panel(value, now=NOW)['sections']['done']


@pytest.mark.parametrize('case', ['pending', 'human', 'newer', 'missing', 'foreign', 'running'])
@pytest.mark.parametrize('normal_reader', [False, True], ids=['direct-fallback', 'normal-reader'])
def test_retained_stop_does_not_mask_live_or_unknown_evidence(fake_cp, tmp_path, monkeypatch, case, normal_reader):
    api = _load('_retained_cp_api', 'dashboard/plugin_api.py')
    reader = _make_reader(api, tmp_path)
    b = retained_bundle(api, fake_cp, reader, pending=case == 'pending', newer=case == 'newer',
                        normal_reader=normal_reader)
    raw = b['tasks'][0]; detail = b['cards'][raw['id']]['detail']
    if case == 'human':
        raw.update(human_request=human(), block_kind='needs_input', wait={'wait_state': 'human'})
    if case == 'missing':
        detail['task'].pop('retained_stop', None)
    if case == 'foreign':
        raw['gateway'] = 'another-owner'
    if case == 'running':
        raw['status'] = 'running'
    row = one(b)
    assert 'retained_disposition' not in row
    assert not row['detail'].startswith(TEXT)
    if case == 'human':
        assert model.reduce_panel(b, now=NOW)['sections']['needs_you']
    if case == 'pending':
        assert 'owner has not decided' in row['detail']


def test_normal_reader_preserves_bounded_cp_events_without_second_read(fake_cp, tmp_path):
    pytest.importorskip('hermes_cli.aurora_kanban')
    api = _load('_retained_cp_api', 'dashboard/plugin_api.py')
    reader = _make_reader(api, tmp_path)
    events = [{'id': str(i), 'kind': 'comment', 'created_at': NOW - 100 + i,
               'payload': {'sequence': i}} for i in range(40)]
    fake_cp.cards['retained-card'] = {
        'card': {'id': 'retained-card', 'status': 'triage', 'lane': 'default'},
        'events': events}
    detail = reader.card('retained-card', 'default')['detail']
    assert detail['events'] == events[-reader._MAX_CARD_EVENTS:]
    assert len([req for req in fake_cp.requests_log
                if req['path'] == '/v1/cards/retained-card']) == 1
    detail['events'][0]['payload']['sequence'] = -1
    again = reader.card('retained-card', 'default')['detail']
    assert again['events'] == events[-reader._MAX_CARD_EVENTS:]
    # The core transport may serve this repeat from its bounded read cache.
    assert len([req for req in fake_cp.requests_log
                if req['path'] == '/v1/cards/retained-card']) <= 2


@pytest.mark.parametrize('stamp,expected', [
    ('2026-01-01T00:00:00Z', 1767225600),
    ('2026-01-01T01:00:00+01:00', 1767225600),
    ('2026-01-01T00:00:00', 1767225600),
    ('not-a-timestamp', None), ('', None), ('2026-01-01Z', None),
    ('2026-01-01T01:00:00+00:99', None), ('2026-01-01T00:60:00Z', None),
    ('2026-02-30T00:00:00Z', None),
])
def test_cp_event_wire_dates_are_normalized_without_mutating_source(stamp, expected):
    api = _load('_retained_cp_api', 'dashboard/plugin_api.py')
    events = [{'kind': 'spend_review_escalated', 'created_at': stamp}]
    normalized = api.CoreReaders._cp_card_events(events)
    assert normalized[0]['created_at'] == expected
    assert events[0]['created_at'] == stamp
    if expected is None:
        assert not model.spend_escalation_overdue({'events': normalized}, {}, NOW)