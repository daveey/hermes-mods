"""Settled retained disposition through the real board adapter, not event-tail guesses."""
import json
import pytest
from test_core_readers import api, board, readers_for, kanban_db
from test_model import model, task, bundle, NOW, human

TEXT = 'stopped · incomplete · evidence retained · no action needed'


from retained_fixture import retained_bundle


def one(b):
    return next(r for rows in model.reduce_panel(b, now=NOW)['sections'].values() for r in rows)


def test_historical_retention_does_not_end_current_spend_review(api, board, monkeypatch):
    path, conn = board
    value = retained_bundle(api, conn, readers_for(api, path, monkeypatch))
    row = one(value)
    assert 'owner has not decided' in row['detail']
    assert 'retained_disposition' not in row
    assert not model.reduce_panel(value, now=NOW)['sections']['done']


@pytest.mark.parametrize('case', ['pending', 'human', 'newer', 'missing', 'foreign', 'running'])
def test_retained_stop_does_not_mask_live_or_unknown_evidence(api, board, monkeypatch, case):
    path, conn = board
    b = retained_bundle(api, conn, readers_for(api, path, monkeypatch), pending=case == 'pending', newer=case == 'newer')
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
