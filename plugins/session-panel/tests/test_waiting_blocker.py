"""Structured waits from real disposable CoreReaders hydration; no new source reads."""
import copy

import pytest

from test_core_readers import api
from test_model import NOW, bundle, human, model, request, task

URL = 'https://github.com/example/project/actions/runs/1234'
PR = 'https://github.com/example/project/pull/751'


@pytest.fixture
def hydrated(api, monkeypatch, tmp_path):
    from functools import partial
    aurora_kanban = pytest.importorskip('hermes_cli.aurora_kanban')
    session_card_detail_for_panel = pytest.importorskip(
        'hermes_cli.aurora_kanban_panel').session_card_detail_for_panel

    monkeypatch.setattr('time.time', lambda: NOW)
    monkeypatch.setenv('HERMES_GATEWAY_NAME', 'local')
    monkeypatch.setenv('HERMES_PROFILE', 'default')
    rows = {}

    class CP:
        def __init__(self):
            import uuid
            self.scope_key = uuid.uuid4().hex

        def _cache_scope(self):
            return self.scope_key

        def get_cards_summary(self, ids):
            return copy.deepcopy({cid: rows[cid]['card'] for cid in ids if cid in rows})

        def get_card(self, card_id):
            if card_id not in rows:
                raise aurora_kanban.AuroraKanbanError(404, 'Fixture card absent')
            return rows[card_id]

    monkeypatch.setattr(aurora_kanban, 'is_primary', lambda: True)
    monkeypatch.setattr(aurora_kanban, 'session_card_detail_for_panel',
                        partial(session_card_detail_for_panel, client=CP()))
    readers = api.CoreReaders(state_db=tmp_path / 'state.db')

    def make(status='scheduled', on_kind='ci', ref=PR, *, parents=(), due=600, title='Portable work'):
        cid = f't_{len(rows) + 1:012x}'
        card = {'id': cid, 'title': title, 'status': status, 'lane': 'default',
                'owning_session_id': 'chat'}
        if status == 'scheduled':
            meta = {'parked_at': NOW, 'awaiting': {'kind': on_kind, 'ref': ref, 'why': 'release soak'}}
            if on_kind == 'clock':
                card['scheduled_until'] = NOW + due
                meta.update(clock_only=True, schedule_reason='Release soak')
            if on_kind in ('external', 'chat'):
                meta['schedule_reason'] = 'Review handoff' if on_kind == 'chat' else f'External check {ref}'
            card['metadata'] = meta
        elif status == 'triage':
            card['metadata'] = {'parked_at': NOW, 'schedule_reason': 'Agent decision pending'}
        rows[cid] = {'card': card, 'dependencies': list(parents)}
        return cid

    def capture(cid, *, overlay=None):
        cards = {i: readers.card(i, 'default') for i in rows}
        row = copy.deepcopy(cards[cid]['detail']['task'])
        if overlay:
            row.update(overlay)
        return bundle(row, gateway='local', profile='default', cards=cards)

    try:
        yield make, capture
    finally:
        readers.release()


def painted(b, now=NOW):
    result = model.reduce_panel(b, now=now, wire=True)
    assert result['revision'] == model.reduce_panel(b, now=now, wire=True)['revision']
    assert result['revision'] == model.reduce_panel(b, now=now + 7, wire=True)['revision']
    assert result['sections']['waiting'], result
    row = result['sections']['waiting'][0]
    assert 'blocker' in row and 'waiting_since' in row
    return result, row


@pytest.mark.parametrize('kind,on_kind,ref', [('CI', 'ci', PR), ('DEPLOY', 'deploy', 'hub service'), ('TIMER', 'clock', '')])
def test_real_hydrated_delivery_kinds(hydrated, kind, on_kind, ref):
    make, capture = hydrated
    cid = make(on_kind=on_kind, ref=ref)
    b = capture(cid)
    assert b['tasks'][0]['wait']['waiting_on']
    a, row = painted(b)
    assert row['blocker']['kind'] == kind
    assert row['detail']
    assert a['revision'] == painted(b)[0]['revision'] == painted(b, NOW + 7)[0]['revision']
    assert row['waiting_since'] == NOW
    if kind == 'TIMER':
        status = row['blocker']['status']
        assert status['word'] == 'left' and status['since'] == NOW + 600
        assert status['clock_text']['text'][0] == {'timestamp': NOW + 600, 'format': 'remaining'}


@pytest.mark.parametrize('checks', [None, {'passed': 7, 'failed': 1, 'running': 2, 'total': 10}])
def test_ci_external_overlay_with_optional_checks(hydrated, checks):
    make, capture = hydrated
    cid = make()
    b = capture(cid)
    # Older installed cores omit checks; companion core publishes this additive overlay.
    external = {'job': 'running', 'url': URL, 'observed_at': NOW - 20}
    if checks is not None:
        external['checks'] = checks
    b['tasks'][0]['wait']['external'] = external
    _, row = painted(b)
    blocker = row['blocker']
    assert blocker['kind'] == 'CI'
    assert blocker['target'] == {'label': 'example/project PR #751', 'repo': 'example/project', 'number': 751, 'run_id': '1234'}
    assert blocker['url'] == URL
    assert blocker['status'] == {'word': 'running'}  # observed_at is not a state transition
    assert blocker.get('checks') == checks


def test_pr_wait_uses_existing_hydration(hydrated):
    make, capture = hydrated
    b = capture(make())
    b['tasks'][0]['wait']['waiting_on'] = 'PR ' + PR
    _, row = painted(b)
    assert row['blocker']['kind'] == 'PR'
    assert row['blocker']['target']['number'] == 751
    assert row['blocker']['url'] == PR


def test_timer_overdue_uses_deadline_not_capture_clock(hydrated):
    make, capture = hydrated
    cid = make(on_kind='clock', ref='', due=-600)
    _, row = painted(capture(cid))
    status = row['blocker']['status']
    assert status['word'] == 'overdue' and status['since'] == NOW - 600
    assert status['clock_text']['text'] == ['overdue by ', {'timestamp': NOW - 600, 'format': 'elapsed'}]


@pytest.mark.parametrize('leaf_kind', ['AGENT', 'CI'])
def test_two_hop_card_keeps_immediate_target_and_resolves_leaf(hydrated, leaf_kind):
    make, capture = hydrated
    leaf = make(status='triage' if leaf_kind == 'AGENT' else 'scheduled', title='Leaf producer')
    middle = make(on_kind='card', ref=leaf, parents=[leaf], title='Middle producer')
    cid = make(on_kind='card', ref=middle, parents=[middle])
    _, row = painted(capture(cid))
    blocker = row['blocker']
    assert blocker['kind'] == 'CARD'
    assert blocker['target']['card'] == {'id': middle, 'title': 'Middle producer', 'gateway': 'local', 'profile': 'default', 'board': 'default'}
    assert blocker['then']['kind'] == leaf_kind
    assert blocker['then']['status']['word'] == ('pending' if leaf_kind == 'AGENT' else 'unknown')


def test_agent_hold_and_unknown_entry_age(hydrated):
    make, capture = hydrated
    cid = make(status='triage')
    _, row = painted(capture(cid))
    assert row['blocker']['kind'] == 'AGENT'
    assert row['blocker']['status'] == {'word': 'pending', 'since': NOW}
    b = capture(cid)
    b['tasks'][0].pop('triage_entered_at', None)
    b['tasks'][0]['wait'].pop('waiting_since', None)
    b['tasks'][0]['events'] = []
    b['cards'] = {}
    _, row = painted(b)
    assert 'since' not in row['blocker']['status']
    assert row['waiting_since'] is None


def test_retired_human_wait_you_projection_does_not_reopen_ask(hydrated):
    make, capture = hydrated
    cid = make(status='blocked')
    b = capture(cid, overlay={'human_request': human(), 'wait': {'wait_state': 'human', 'waiting_since': NOW - 50}})
    r = request(state='dismissed')
    r['scope']['sourceRefs'][0].update(id=cid, gatewayId='local')
    b['requests'] = [r]
    result, row = painted(b)
    assert not result['sections']['needs_you']
    assert row['blocker']['kind'] == 'AGENT'
    assert row['waiting_since'] == NOW - 50


def test_running_unknown_fallback_keeps_known_run_clock(hydrated):
    make, capture = hydrated
    b = capture(make(status='running'), overlay={'current_run_id': 'run-1', 'current_run_started_at': NOW - 90})
    _, row = painted(b)
    assert row['blocker']['kind'] == 'RUNNING'
    assert row['blocker']['last_known'] is True
    assert row['blocker']['status'] == {'word': 'running', 'since': NOW - 90}
    assert row['waiting_since'] is None


@pytest.mark.parametrize('overlay', [{'stale': True}, {'partial_source_unknown': 'owner unavailable'}])
def test_last_known_is_structured_without_changing_palette(hydrated, overlay):
    make, capture = hydrated
    _, row = painted(capture(make(), overlay=overlay))
    assert row['blocker']['kind'] == 'CI' and row['blocker']['last_known'] is True
    assert row['last_wait_kind'] == 'ci' and 'wait_kind' not in row
    assert row['detail'].startswith('status unknown')


@pytest.mark.parametrize('at', [None, True, -1, float('nan'), float('inf'), NOW + 100])
def test_unknown_wait_age_is_not_creation_or_read_time(at):
    _, row = painted(bundle(task(status='scheduled', created_at=NOW - 999,
                              wait={'waiting_on': 'ci example/project', 'waiting_since': at})))
    assert row['waiting_since'] is None
    assert 'since' not in row['blocker']['status']


def test_unknown_blocker_keeps_unknown_age_through_hydration(hydrated):
    make, capture = hydrated
    _, row = painted(capture(make(status='blocked')))
    assert row['blocker']['kind'] == 'UNKNOWN'
    assert row['blocker']['status']['word'] == 'unknown'
    assert row['waiting_since'] is None


def test_projection_does_not_mutate_inputs_or_add_io(monkeypatch):
    b = bundle(task(status='scheduled', wait={'waiting_on': 'ci example/project', 'waiting_since': NOW - 30}))
    before = copy.deepcopy(b)
    def forbidden(*a, **kw):
        raise AssertionError('projection performed source I/O')
    import sqlite3
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    _, row = painted(b)
    assert row['blocker']['kind'] == 'CI'
    assert b == before


def test_running_category_is_not_relabelled_agent_and_status_clock_is_real(hydrated):
    make, capture = hydrated
    b = capture(make(status='running'), overlay={'current_run_id': 17, 'current_run_started_at': NOW - 90})
    view = {'last_wait_kind': 'agent', 'evidence_state': 'unknown'}
    result, _ = model.waiting_blocker(b['tasks'][0], view, b, NOW, wire=True)
    assert result['kind'] == 'RUNNING'
    assert result['target']['run_id'] == '17'
    assert result['status']['since'] == NOW - 90


def test_human_leaf_projects_you_only_while_canonical_request_open(hydrated):
    make, capture = hydrated
    leaf = make(status='blocked', title='Human decision')
    cid = make(on_kind='card', ref=leaf, parents=[leaf])
    b = capture(cid)
    b['cards'][leaf]['detail']['task'].update(human_request=human(), wait={'wait_state': 'human'})
    r = request()
    r['scope']['sourceRefs'][0].update(id=leaf, gatewayId='local')
    b['requests'] = [r]
    _, row = painted(b)
    assert row['blocker']['then']['kind'] == 'YOU'
    b['requests'][0]['state'] = 'dismissed'
    _, row = painted(b)
    assert row['blocker']['then']['kind'] != 'YOU'


def test_status_observation_does_not_reset_state_age(hydrated):
    make, capture = hydrated
    b = capture(make())
    b['tasks'][0]['wait']['external'] = {'job': 'running', 'state_since': NOW - 70, 'observed_at': NOW - 20}
    _, row = painted(b)
    assert row['blocker']['status'] == {'word': 'running', 'since': NOW - 70}
    b['tasks'][0]['wait']['external']['observed_at'] = NOW
    _, row = painted(b)
    assert row['blocker']['status']['since'] == NOW - 70


@pytest.mark.parametrize('on_kind,ref', [('chat', ''), ('external', 'job-42'), ('card', 't_deadbeef0000')])
def test_published_wait_names_target_not_unpublished(hydrated, on_kind, ref):
    make, capture = hydrated
    cid = make(on_kind=on_kind, ref=ref)
    _, row = painted(capture(cid))
    blocker = row['blocker']
    assert blocker['target']['label'] != 'unpublished blocker'
    if on_kind == 'chat':
        assert blocker['kind'] == 'UNKNOWN'


def test_running_card_with_unfinished_parent_is_not_card_chain(hydrated):
    make, capture = hydrated
    parent = make(on_kind='ci')
    child = make(status='running', parents=[parent])
    result = model.reduce_panel(capture(child), now=NOW, wire=True)
    rows = [r for s in ('running', 'waiting') for r in result['sections'][s] if r.get('blocker')]
    assert not [r for r in rows if r['blocker']['kind'] == 'CARD'
                and r['blocker']['target'].get('card', {}).get('id') == parent and r.get('key', '').endswith(child)]


@pytest.mark.parametrize('why', ['ci required checks build/test', 'merge window 11/29', 'ci.example.com/job'])
def test_prose_never_invents_repo(why):
    row = task(status='scheduled', wait={'waiting_on': why, 'waiting_since': NOW - 60})
    out = model.reduce_panel(bundle(row), now=NOW, wire=True)
    for r in out['sections']['waiting']:
        assert 'repo' not in r['blocker']['target']
