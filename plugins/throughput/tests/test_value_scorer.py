"""Objective settlement evidence, independent of the judge's prose."""
import json

import pytest

from throughput_under_test import value_scorer as S, value_store as V

# Exercise production scoring and SQL transaction logic through the test-only CP
# reference backend. Routing/outage controls live in separate, uninjected tests.
pytestmark = pytest.mark.usefixtures('sqlite_stores')

NOW = 1_800_000_000.0


@pytest.mark.parametrize('facts,expected', [
    ({'status': 'archived'}, 0),
    ({'status': 'cancelled'}, 0),
    ({'completion_outcome': 'failed', 'merged_sha': 'abc123'}, 0),
    ({'merged_pr': True, 'merged_sha': 'abc123'}, 1),
    ({'merged_pr': 'https://github.com/example/project/pull/1'}, .25),
    ({'pr_state': 'open'}, .25),
    ({'draft': True}, .25),
    ({'is_code': False, 'completion_outcome': 'passed'}, 1),
    ({'work_type': 'research', 'completion_outcome': 'passed'}, 1),
    ({'is_code': True, 'completion_outcome': 'passed'}, .8),
    ({'status': 'archived', 'merged_sha': 'abc123'}, 1),
])
def test_objective_delivery(facts, expected):
    assert S.objective_delivery({'kind': 'card', 'status': 'done', **facts}, .8) == expected


@pytest.mark.parametrize('facts,expected', [
    ({'is_self_regression': True}, False),
    ({'reverted': 'true'}, False),
    ({'reverted': True}, True),
    ({'fixup_of_pr': 42}, False),
    ({'fixup_of_pr': {'merged_at': NOW-100}}, False),
    ({'main_red_incident': True}, False),
    ({'fixup_of_pr': {'number': 42, 'merged_at': NOW - 100}}, True),
    ({'fixup_of_pr': {'number': 42, 'merged_at': NOW - 48 * 3600}}, False),
    ({'fixup_of_pr': {'number': 42, 'merged_at': NOW + 100}}, False),
    ({'main_red_incident': 'incident-42'}, True),
])
def test_objective_regression(facts, expected):
    assert bool(S.objective_regression(facts, NOW)) is expected


def test_advisory_flag_never_claws_back_and_context_is_supplied(tmp_path):
    prompts = []
    def llm(system, user):
        prompts.append((system, user))
        return json.dumps(dict(score=5, delivery_factor=.5, is_self_regression=True,
                               caused_by='PR42', rationale='A normal follow-up')), 'fake'
    store = V.ValueStore(tmp_path / 'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, llm=llm)
    item = dict(item_id='card:t_fix', kind='card', title='Fix a bug', status='done',
                created_at=NOW-100, completed_at=NOW, gateway='hub', merged_sha='abc123',
                total_tokens=1000, merged_pr_count=1, linked_sibling_count=3)
    assert scorer._score_settle(item, [], NOW)
    assert store.item_net_delta(item['item_id']) == 5
    saved = store.get_item(item['item_id'])
    assert saved['is_self_regression'] == 0
    assert 'advisory' in saved['rationale'].lower()
    for field in ('merged_pr_count', 'linked_sibling_count', 'total_tokens'):
        assert field in prompts[0][0] and field in prompts[0][1]
    assert scorer._score_settle({**item, 'reverted': True}, [], NOW)
    assert store.item_net_delta(item['item_id']) == 0


def test_late_revert_is_reconciled_once_by_real_ticks(tmp_path, monkeypatch):
    facts = {'merged_pr': True, 'merged_sha': 'abc123', 'reverted': False}
    def fetch(path, params=None):
        if path == '/v1/cards/efficiency-ledger':
            return {'cards_by_id': {'t_ship': dict(facts)}}
        if path == '/v1/cards':
            return {'cards': [dict(id='t_ship', title='Ship feature', status='done',
                                   created_at=NOW-100, completed_at=NOW-1,
                                   updated_at=NOW, result='Done', lease_owner='hub')]}
        return {}
    store = V.ValueStore(tmp_path / 'value.sqlite')
    calls = []
    def llm(*args):
        calls.append(1)
        return json.dumps({'score': 5, 'delivery_factor': 1}), 'fake'
    scorer = S.ValueScorer(tmp_path, store,
                          aurora_fetcher=fetch, clock=lambda: NOW, llm=llm)
    scorer.tick()
    assert store.item_net_delta('card:t_ship') == 5
    assert len(calls) == 1
    facts['reverted'] = True
    store._efficiency_cache.clear()
    scorer.tick()
    assert store.item_net_delta('card:t_ship') == 0
    scorer.tick()
    assert store.item_net_delta('card:t_ship') == 0
    assert len(calls) == 1
    assert len([e for e in store.item_events('card:t_ship') if e['event_kind'] == 'regression_clawback']) == 1
    # Chart retention must not erase lifetime penalty idempotency or resurrect credit.
    from throughput_under_test import value_series
    monkeypatch.setattr(value_series, '_linked_cards_for_session', lambda *a, **kw: [
        {'item_id': 'card:t_ship', 'task_id': 't_ship', 'title': 'Ship feature', 'task_status': 'done'}])
    assert value_series.item_detail(store, 'session:s_owner')['linked_net_delta'] == 0
    store.prune(NOW + 15 * 86400)
    assert store.item_events('card:t_ship') == []
    assert store.get_item('card:t_ship')['is_self_regression'] == 1
    assert value_series.item_detail(store, 'session:s_owner')['linked_net_delta'] == 0
    scorer.tick()
    assert store.item_events('card:t_ship') == []


@pytest.mark.parametrize('status', ['done', 'archived'])
def test_verified_cp_boolean_merge_without_sha(tmp_path, status):
    def fetch(path, params=None):
        if path == '/v1/cards/efficiency-ledger':
            return {'cards_by_id': {'t_ship': {'merged_pr': True, 'merged_sha': None}}}
        if path == '/v1/cards':
            return {'cards': [dict(id='t_ship', title='Ship feature', status=status,
                                   created_at=NOW-100, completed_at=NOW-1,
                                   result='Done', lease_owner='hub')]}
        return {}
    store = V.ValueStore(tmp_path / 'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, aurora_fetcher=fetch,
                          llm=lambda *_: (json.dumps({'score': 5, 'delivery_factor': .1}), 'fake'))
    cards, *_ = scorer._read_cards_aurora(NOW-1000, NOW)
    assert scorer._score_settle(cards[0], [], NOW)
    assert store.get_item('card:t_ship')['delivery_factor'] == 1


@pytest.mark.parametrize('late_facts,expected', [
    ({'merged_sha': 'abc123'}, 1),
    ({'completion_outcome': 'failed'}, 0),
])
def test_late_delivery_evidence_adjusts_credit_once(tmp_path, late_facts, expected):
    facts = {'pr_state': 'draft'}
    def fetch(path, params=None):
        if path == '/v1/cards':
            return {'cards': [dict(id='t_ship', title='Ship feature', status='done',
                                   created_at=NOW-100, completed_at=NOW-1, result='Done',
                                   lease_owner='hub', **facts)]}
        return {}
    store = V.ValueStore(tmp_path / 'value.sqlite')
    calls = []
    def llm(*args):
        calls.append(1)
        return json.dumps({'score': 6, 'delivery_factor': .8}), 'fake'
    scorer = S.ValueScorer(tmp_path, store,
                          aurora_fetcher=fetch, clock=lambda: NOW, llm=llm)
    scorer.tick()
    assert store.item_net_delta('card:t_ship') == 1.5
    facts.update(late_facts)
    scorer.tick()
    scorer.tick()
    assert store.get_item('card:t_ship')['delivery_factor'] == expected
    assert store.item_net_delta('card:t_ship') == 6 * expected
    assert len(calls) == 1


def test_top_level_pr_url_caps_real_tick(tmp_path):
    def fetch(path, params=None):
        if path == '/v1/cards':
            return {'cards': [dict(id='t_pr', title='Ship feature', status='done',
                created_at=NOW-100, completed_at=NOW-1, result='Done', lease_owner='hub',
                pr_url='https://github.com/example/project/pull/1')]}
        return {}
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, aurora_fetcher=fetch,
                          clock=lambda: NOW, llm=lambda *_: (json.dumps({'score': 6, 'delivery_factor': .8}), 'fake'))
    scorer.tick()
    assert store.get_item('card:t_pr')['delivery_factor'] == .25


def test_delivery_reconciliation_is_atomic_retention_safe_and_preserves_human(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    path = tmp_path / 'value.sqlite'
    stores = [V.ValueStore(path), V.ValueStore(path)]
    stores[0].upsert_item('card:t_once', kind='card', title='Ship feature', gateway='hub',
        created_at=NOW-100, completed_at=NOW-1, settled_value=6, delivery_factor=.25,
        status='settled', scorer_model='fake', now=NOW)
    # No retained original event: only the factor increment is credited.
    barrier = threading.Barrier(2)
    def update(store):
        barrier.wait()
        return store.reconcile_delivery('card:t_once', 1, now=NOW)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(update, stores))
    assert sorted(results) == [False, True]
    assert stores[0].item_net_delta('card:t_once') == 4.5
    assert stores[0].reconcile_delivery('card:t_once', 0, now=NOW+1)
    assert stores[0].reconcile_delivery('card:t_once', 1, now=NOW+2)
    assert stores[0].item_net_delta('card:t_once') == 4.5
    stores[0].apply_override('card:t_once', 9, now=NOW+3)
    assert stores[0].reconcile_delivery('card:t_once', 0, now=NOW+4) is False
    assert stores[0].get_item('card:t_once')['delivery_factor'] == 1


def test_late_clawback_preserves_human_override(tmp_path):
    store = V.ValueStore(tmp_path/'value.sqlite')
    store.upsert_item('card:t_human', kind='card', title='Ship feature', gateway='hub',
        created_at=NOW-100, completed_at=NOW-1, settled_value=5, delivery_factor=1,
        status='settled', scorer_model='fake', now=NOW)
    store.apply_override('card:t_human', 9, now=NOW+1)
    scorer = S.ValueScorer(tmp_path, store)
    assert not scorer._record_regression_clawback(
        dict(item_id='card:t_human', kind='card', gateway='hub', title='Ship feature'),
        5, 'verified revert', NOW+2, '')
    assert store.get_item('card:t_human')['is_self_regression'] == 0
    assert not store.existing_clawback_ids(['clawback:card:t_human'])
    assert not [e for e in store.item_events('card:t_human') if e['event_kind'] == 'regression_clawback']


def test_fixup_recency_uses_evidence_discovery_not_card_creation(tmp_path):
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store,
        llm=lambda *_: (json.dumps({'score': 5, 'delivery_factor': 1}), 'fake'))
    item = dict(item_id='card:t_fixup', kind='card', title='Fix feature', status='done',
                gateway='hub', created_at=NOW-100, completed_at=NOW,
                merged_sha='fix-sha', fixup_of_pr={'number': 42, 'merged_at': NOW-20})
    assert scorer._score_settle(item, [], NOW)
    assert store.item_net_delta('card:t_fixup') == 0


@pytest.mark.parametrize('facts,ledger,expected', [
    ({'completion_outcome': 'failed'}, {}, 0),
    ({'completion_outcome': 'failed', 'metadata': {'source': 'legacy_replica'}}, {}, 0),
    ({'pr_state': 'draft'}, {}, 1.25),
    ({'pr_url': 'https://github.com/example/project/pull/1'}, {}, 1.25),
    ({'completion_outcome': 'passed', 'is_code': False}, {}, 5),
    ({'metadata': {'merged_pr': True}}, {}, 1.25),
    ({}, {'merged_pr': True}, 5),
    ({'metadata': {'completion': {'metadata': {'merged_sha': 'abc123'}}}}, {}, 5),
    ({'reverted': True}, {'merged_pr': True}, 0),
    ({'status': 'cancelled', 'completed_at': None}, {}, 0),
])
def test_ondemand_settlement_uses_objective_evidence(tmp_path, facts, ledger, expected):
    prompts = []
    def llm(system, user):
        prompts.append(user)
        return json.dumps({'score': 5, 'delivery_factor': .8}), 'fake'
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, clock=lambda: NOW, llm=llm,
        aurora_fetcher=lambda path, params=None: {
            'cards_by_id': {'t_focus': {**ledger, 'total_tokens': 321, 'linked_sibling_count': 2}}
        } if path == '/v1/cards/efficiency-ledger' else {})
    card = dict(id='t_focus', title='Ship feature', status='done', created_at=NOW-100,
                completed_at=NOW-1, updated_at=NOW, result='Done', lease_owner='hub')
    card.update(facts)
    assert scorer._score_aurora_cards_ondemand([card], NOW)
    assert store.item_net_delta('card:t_focus') == expected
    assert store.get_item('card:t_focus')['status'] == 'settled'
    for field in ('"total_tokens": 321', '"linked_sibling_count": 2', '"merged_pr_count":'):
        assert field in prompts[0]


@pytest.mark.parametrize('merge_facts', [
    {'merged_pr': True}, {'merged_sha': 'abc123'},
    {'merged_pr': {'merged': True, 'merged_at': NOW-10}},
])
def test_verified_merge_survives_efficiency_outage_and_window_expiry(tmp_path, merge_facts):
    state = {'ledger': {'cards_by_id': {'t_ship': dict(merge_facts)}}}
    def fetch(path, params=None):
        if path == '/v1/cards/efficiency-ledger':
            if state['ledger'] is None:
                raise TimeoutError('fixture endpoint outage')
            return state['ledger']
        if path == '/v1/cards':
            return {'cards': [dict(id='t_ship', title='Ship feature', status='done',
                created_at=NOW-100, completed_at=NOW-1, result='Done', lease_owner='hub',
                pr_url='https://github.com/example/project/pull/1')]}
        return {}
    path = tmp_path/'value.sqlite'
    store = V.ValueStore(path)
    scorer = S.ValueScorer(tmp_path, store,
        aurora_fetcher=fetch, clock=lambda: NOW,
        llm=lambda *_: (json.dumps({'score': 6, 'delivery_factor': .8}), 'fake'))
    scorer.tick()
    assert store.item_net_delta('card:t_ship') == 6
    for unavailable in (None, {'cards_by_id': {}}):
        state['ledger'] = unavailable
        # New store proves merge provenance survives process restart, not just cache.
        scorer.store = V.ValueStore(path)
        scorer.tick()
        assert scorer.store.get_item('card:t_ship')['delivery_factor'] == 1
        assert scorer.store.item_net_delta('card:t_ship') == 6
        assert len(scorer.store.item_events('card:t_ship')) == 1


def test_retained_delivery_adjustments_use_current_item_balance(tmp_path, monkeypatch):
    from throughput_under_test import value_series
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store,
        llm=lambda *_: (json.dumps({'score': 6, 'delivery_factor': .8}), 'fake'))
    item = dict(item_id='card:t_balance', kind='card', title='Ship feature', status='done',
        gateway='hub', created_at=NOW-100, completed_at=NOW, pr_state='draft')
    assert scorer._score_settle(item, [], NOW)
    monkeypatch.setattr(value_series, '_linked_cards_for_session', lambda *a, **kw: [
        {'item_id': item['item_id'], 'task_id': 't_balance', 'title': item['title'], 'task_status': 'done'}])
    later = NOW + 15 * 86400
    store.prune(later)
    assert store.item_events(item['item_id']) == []
    assert store.reconcile_delivery(item['item_id'], 1, now=later)
    assert store.item_net_delta(item['item_id']) == 4.5  # Chart books only the increment.
    assert value_series.item_detail(store, 'session:s_owner')['linked_net_delta'] == 6
    assert value_series.item_detail(store, 'card:t_balance')['net_delta'] == 6
    assert store.reconcile_delivery(item['item_id'], 0, now=later+1)
    assert store.item_net_delta(item['item_id']) == -1.5
    assert value_series.item_detail(store, 'session:s_owner')['linked_net_delta'] == 0
    store.record_event('failure:balance', item_id=item['item_id'], item_kind='card',
        event_kind='failure', delta=-1, raw_score=1, gateway='hub', title=item['title'],
        rationale='Failed quality check', created_at=later+2)
    assert value_series.item_detail(store, 'session:s_owner')['linked_net_delta'] == -1
    store.apply_override(item['item_id'], 9, now=later+3)
    # Human overrides use the original retained-event contract, not reconstruction.
    assert store.delivery_display_deltas([item['item_id']]) == {}


@pytest.mark.parametrize('regression', [False, True])
def test_archived_cp_evidence_preserves_delivery(tmp_path, regression):
    # Archived delivery remains covered through canonical evidence, not the
    # retired replica engine. Objective revert, never advisory judge prose,
    # controls the clawback on CP paths.
    def fetch(path, params=None):
        if path == '/v1/cards':
            return {'cards': [dict(id='t_legacy', title='Ship feature', status='archived',
                created_at=NOW-100, completed_at=NOW-1, result='Done', lease_owner='hub')]}
        if path == '/v1/cards/efficiency-ledger':
            return {'cards_by_id': {'t_legacy': {'merged_sha': 'abc123', 'reverted': regression}}}
        return {}
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, aurora_fetcher=fetch, clock=lambda: NOW,
        llm=lambda *_: (json.dumps({'score': 6, 'delivery_factor': 1}), 'fake'))
    cards, *_ = scorer._read_cards_aurora(NOW-1000, NOW)
    assert len(cards) == 1
    assert scorer._score_settle(cards[0], [], NOW)
    assert store.get_item('card:t_legacy')['delivery_factor'] == 1
    assert store.item_net_delta('card:t_legacy') == (0 if regression else 6)
    assert bool(store.get_item('card:t_legacy')['is_self_regression']) == regression


def test_ondemand_reconciles_settled_merge_and_late_revert(tmp_path):
    facts = {'pr_state': 'open'}
    def fetch(path, params=None):
        return {'cards_by_id': {'t_focus': dict(facts)}} if path == '/v1/cards/efficiency-ledger' else {}
    store = V.ValueStore(tmp_path/'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, clock=lambda: NOW, aurora_fetcher=fetch,
        llm=lambda *_: (json.dumps({'score': 8, 'delivery_factor': 1}), 'fake'))
    card = dict(id='t_focus', title='Ship feature', status='done', created_at=NOW-100,
        completed_at=NOW-1, result='Done', lease_owner='hub')
    assert scorer._score_aurora_cards_ondemand([card], NOW)
    assert store.item_net_delta('card:t_focus') == 2
    facts['merged_pr'] = True
    store._efficiency_cache.clear()
    assert scorer._score_aurora_cards_ondemand([card], NOW+1)
    assert store.item_net_delta('card:t_focus') == 8
    facts['reverted'] = True
    store._efficiency_cache.clear()
    assert scorer._score_aurora_cards_ondemand([card], NOW+2)
    assert store.item_net_delta('card:t_focus') == 0
    scorer._score_aurora_cards_ondemand([card], NOW+3)
    assert store.item_net_delta('card:t_focus') == 0
    store.apply_override('card:t_focus', 9, now=NOW+4)
    before = store.item_events('card:t_focus')
    scorer._score_aurora_cards_ondemand([card], NOW+5)
    assert store.item_events('card:t_focus') == before


def test_aurora_card_evidence_reaches_settlement(tmp_path):
    def fetch(path, params=None):
        if path == '/v1/cards/efficiency-ledger':
            return {'cards_by_id': {'t_ship': {'merged_pr': True, 'merged_sha': 'abc123', 'total_tokens': 123}}}
        if path == '/v1/cards':
            return {'cards': [dict(id='t_ship', title='Ship feature', status='done',
                                   created_at=NOW-100, completed_at=NOW-1,
                                   result='Done', lease_owner='hub', completion_outcome='passed',
                                   metadata={'pr_state': 'open', 'linked_sibling_count': 2})]}
        return {}
    store = V.ValueStore(tmp_path / 'value.sqlite')
    scorer = S.ValueScorer(tmp_path, store, aurora_fetcher=fetch, clock=lambda: NOW,
                          llm=lambda *_: (json.dumps({'score': 5, 'delivery_factor': .1}), 'fake'))
    cards, *_ = scorer._read_cards_aurora(NOW-1000, NOW)
    assert cards[0]['merged_sha'] == 'abc123'
    assert cards[0]['total_tokens'] == 123
    assert scorer._score_settle(cards[0], [], NOW)
    assert store.get_item('card:t_ship')['delivery_factor'] == 1


def test_default_llm_leaves_headroom_and_minimizes_reasoning(tmp_path, monkeypatch):
    """Reasoning tokens share max_tokens; a tight budget truncated settlement JSON."""
    seen = {}

    def fake_request(base_url, method, path, payload=None, timeout=None):
        seen.update(path=path, payload=payload)
        return {'model': 'm', 'choices': [{'message': {'content': '{"score": 3.5}'}}]}

    monkeypatch.setattr(S.store_mod, 'resolve_hermes_llm_url', lambda *a, **k: 'http://llm')
    monkeypatch.setattr(S.store_mod, '_hermes_llm_request', fake_request)
    text, model = S.default_llm('sys', 'usr', root=tmp_path)
    assert (text, model) == ('{"score": 3.5}', 'm')
    assert seen['path'] == '/v1/chat/completions'
    assert seen['payload']['max_tokens'] >= 1024
    assert seen['payload']['reasoning_effort'] == 'low'
    assert seen['payload']['model'] == 'class:fast'
