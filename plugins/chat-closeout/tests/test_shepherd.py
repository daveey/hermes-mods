"""Remote shepherd rows (core ``_read_remote_links`` via='shepherd'): fresh, owner-attested finished rows settle; stale,
unfinished and unbound origin rows never do. Table-driven over every key shape the ledger holds. All databases are
temporary SQLite fixtures; no Hermes home, board or hub is touched."""
import json
import sqlite3

import pytest
from test_closeout import HUMAN_REQUEST, plugin, core

SK = 'hub/default/build/t_shep'


def shepherd(status='done', stale=False, unfinished=False, **kw):
    return {'id': 't_shep', 'key': SK, 'gateway': 'hub', 'profile': 'default', 'board': 'build', 'remote': True,
            'status': status, 'stale': stale, 'unfinished': unfinished, 'via': 'shepherd',
            'released': not unfinished and status in core.DONE_STATUSES, **kw}


def origin(status='done', stale=False, unfinished=False, binding='binding-0001', **kw):
    card = {**shepherd(status, stale, unfinished), 'via': 'origin', **kw}
    if binding:
        card['binding_id'] = binding
    return card


# (shape, card, settled, finished): finished = done/archived, so a close-out removes it from the batch.
SHAPES = [
    *[(f'local-{s}', {'status': s}, False, False) for s in ('todo', 'ready', 'running', 'scheduled')],
    ('local-review', {'status': 'review'}, True, False),
    ('local-done', {'status': 'done'}, True, True),
    ('local-archived', {'status': 'archived'}, True, True),
    ('local-blocked-human', {'status': 'blocked', 'block_kind': None, 'human_request': HUMAN_REQUEST}, True, False),
    ('local-blocked-needs-input-unverified', {'status': 'blocked', 'block_kind': 'needs_input'}, False, False),
    ('local-blocked-transient', {'status': 'blocked', 'block_kind': 'transient'}, False, False),
    ('local-triage-capability', {'status': 'triage', 'block_kind': 'capability'}, False, False),
    ('local-triage-plain', {'status': 'triage', 'block_kind': None}, False, False),
    ('origin-bound-done', origin(), True, True),
    ('origin-bound-archived', origin('archived'), True, True),
    ('origin-unbound-done', origin(binding=None), False, False),
    ('origin-stale-done', origin(stale=True), False, False),
    ('origin-unfinished-done', origin(unfinished=True), False, False),
    ('origin-review', origin('review', unfinished=True), False, False),
    ('shepherd-fresh-done', shepherd(), True, True),
    ('shepherd-fresh-archived', shepherd('archived'), True, True),
    ('shepherd-stale-done', shepherd(stale=True), False, False),
    ('shepherd-stale-unknown', shepherd(stale=None), False, False),
    ('shepherd-unfinished-done', shepherd(unfinished=True), False, False),
    ('shepherd-running', shepherd('running', unfinished=True), False, False),
    ('shepherd-review', shepherd('review', unfinished=True), False, False),
    ('shepherd-blocked-needs-input', shepherd('blocked', unfinished=True, block_kind='needs_input'), True, False),
    ('missing', None, False, False),
]


@pytest.mark.parametrize('shape,card,settled,finished', SHAPES, ids=[s[0] for s in SHAPES])
def test_settlement_table(shape, card, settled, finished):
    assert core.is_settled(card) is settled


def _ledger(tmp_path, monkeypatch):
    """An isolated ledger for direct wake tests."""
    led = core.Ledger(tmp_path / 'ledger.db')
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(plugin, '_lineage', lambda sid: [sid])
    monkeypatch.setattr(plugin, '_session_source', lambda sid: 'desktop')
    return led


def _tick(cards, now, calls, proof=lambda *a: False):
    def wake(sid, prompt, **kw):
        calls.append((sid, prompt, kw))
        return 'started'
    return plugin.wake_tick(now=now, wake=wake, unseen={}, last_user=lambda _: 0,
                            read=lambda ids: {k: v for k, v in cards.items() if k in ids and v is not None},
                            proof=proof)


@pytest.mark.parametrize('shape,card,settled,finished', SHAPES, ids=[s[0] for s in SHAPES])
def test_wake_and_close_once_per_shape(tmp_path, monkeypatch, shape, card, settled, finished):
    led = _ledger(tmp_path, monkeypatch)
    key = SK if card is not None and card.get('remote') else 'default/t_local'
    led.write('chat', batch=[key], open=[key])
    cards = {key: card}
    calls = []
    _tick(cards, 1000, calls)
    assert len(calls) == (1 if settled else 0)
    core.record_turn_end(led, 'chat', [], lambda ids: {k: v for k, v in cards.items() if v is not None}, now=1010)
    row = led.get('chat')
    if finished:
        assert row['batch'] == [] and row['covered'] == []      # the row closes
    elif settled:
        assert row['batch'] == [key] and row['covered'] == [key]  # human-parked: covered, stays until it moves
    else:
        assert row['batch'] == [key] and row['covered'] == []
    _tick(cards, 5000, calls)
    assert len(calls) == (1 if settled else 0)  # never a second close-out for the same state


def test_shepherd_reopened_is_uncovered_and_closes_again(tmp_path, monkeypatch):
    led = _ledger(tmp_path, monkeypatch)
    led.write('chat', batch=[SK], open=[], covered=[SK], done_sig='old', claim_sig='old')
    cards = {SK: shepherd('running', unfinished=True)}
    calls = []
    _tick(cards, 1000, calls)
    row = led.get('chat')
    assert row['covered'] == [] and row['batch'] == [SK] and not row['done_sig'] and not calls
    cards[SK] = shepherd()
    _tick(cards, 2000, calls)
    assert len(calls) == 1 and calls[0][2]['display_metadata']['task_ids'] == [SK]


def test_origin_without_binding_never_wakes(tmp_path, monkeypatch):
    led = _ledger(tmp_path, monkeypatch)
    led.write('chat', batch=[SK], open=[SK])
    calls = []
    _tick({SK: origin(binding=None)}, 1000, calls)
    assert not calls and led.get('chat')['batch'] == [SK]
