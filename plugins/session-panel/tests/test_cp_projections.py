"""Tests for Aurora CP canonical projections in session-panel (panel_bucket, materialized asks)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load(mod_name: str, filename: str):
    path = PANEL_ROOT / filename
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_model_consumes_cp_panel_bucket_directly():
    model = _load('_sp_cp_proj_model', 'model.py')
    now = 10_000.0
    tasks = [
        # CP says needs_you -> sections['needs_you'] without client block_kind guessing
        {
            'id': 'c_needs',
            'title': 'Needs approval',
            'status': 'blocked',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'needs_you',
        },
        # CP says stuck -> sections['stuck'] even without wait_state='stalled'
        {
            'id': 'c_stuck',
            'title': 'Circuit breaker tripped',
            'status': 'blocked',
            'block_kind': 'transient',
            'last_error': 'max runs exceeded',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'stuck',
        },
        # CP says waiting on a blocked card -> sections['waiting'] even if stale red/block_kind is set
        {
            'id': 'c_wait_dep',
            'title': 'Healthy dependency wait',
            'status': 'blocked',
            'block_kind': 'human',
            'red': True,
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'waiting',
        },
        # CP says running -> sections['running']
        {
            'id': 'c_run',
            'title': 'Active worker',
            'status': 'running',
            'activity_at': now - 30,
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'running',
        },
        # CP says ready -> sections['ready']
        {
            'id': 'c_ready',
            'title': 'Queued ready card',
            'status': 'ready',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'ready',
        },
        # CP says terminal -> excluded from active sections
        {
            'id': 'c_term',
            'title': 'Cancelled card',
            'status': 'cancelled',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'terminal',
        },
    ]
    done = [
        # CP says failed_done -> surfaced in stuck even without outcome.failures
        {
            'id': 'c_failed_done',
            'title': 'QA failed card',
            'status': 'done',
            'completed_at': now - 60,
            'completion_outcome': 'failed',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'failed_done',
        },
        {
            'id': 'c_done_ok',
            'title': 'Passed card',
            'status': 'done',
            'completed_at': now - 30,
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'done',
        },
    ]
    panel = model.reduce_panel(
        {
            'session': 'sess_cp',
            'gateway': 'hub',
            'profile': 'default',
            'tasks': tasks,
            'done': done,
            'cards': {},
            'requests': [],
        },
        now=now,
    )
    assert [r['id'] for r in panel['sections']['needs_you']] == ['c_needs']
    assert [r['id'] for r in panel['sections']['stuck']] == ['c_stuck', 'c_failed_done']
    assert [r['id'] for r in panel['sections']['waiting']] == ['c_wait_dep']
    assert [r['id'] for r in panel['sections']['running']] == ['c_run']
    assert [r['id'] for r in panel['sections']['ready']] == ['c_ready']
    assert [r['id'] for r in panel['sections']['done']] == ['c_done_ok']
    failed_view = next(r for r in panel['sections']['stuck'] if r['id'] == 'c_failed_done')
    assert failed_view['reason'] == 'unsuccessful_outcome'
    assert failed_view['completion_outcome'] == 'failed'


def test_failure_rows_deduplicates_materialized_turn_failed_and_stuck_card_asks():
    model = _load('_sp_cp_proj_model_dedup', 'model.py')
    outcome = {
        'status': {
            'version': 1,
            'kind': 'unresolved',
            'reason': 'turn_failed',
            'revision': 5,
            'identity': {'gateway': 'hub', 'profile': 'default', 'session_id': 'sess_1'},
            'coverage': {'state': 'complete', 'reasons': []},
            'presentation': {'stripe': 'attention', 'reason_codes': ['turn_failed', 'linked_work_unsuccessful']},
            'failures': [
                {'id': 'own_turn', 'state': 'failed', 'generation': 2},
                {'id': 'card:c_stuck_1', 'state': 'failed', 'generation': 2},
            ],
        },
    }
    requests = [
        {
            'source': 'aurora',
            'target': 'aurora',
            'requestId': 'turn_failed:sess_1',
            'ask_id': 'turn_failed:sess_1',
            'ask_kind': 'turn_failed',
            'state': 'open',
            'title': 'Last turn failed',
            'question': 'Retry or dismiss failed turn?',
            'owner': {'gatewayId': 'hub', 'profile': 'default', 'storedSessionId': 'sess_1'},
            'aliases': [],
            'choices': [{'id': 'dismiss', 'label': 'Dismiss', 'action': 'dismiss'}],
        },
        {
            'source': 'aurora',
            'target': 'aurora',
            'requestId': 'stuck:c_stuck_1',
            'ask_id': 'stuck:c_stuck_1',
            'card_id': 'c_stuck_1',
            'ask_kind': 'stuck_card',
            'state': 'open',
            'title': 'Card c_stuck_1 is stuck',
            'question': 'Retry or archive?',
            'owner': {'gatewayId': 'hub', 'profile': 'default', 'storedSessionId': 'sess_1'},
            'aliases': [],
            'choices': [{'id': 'retry', 'label': 'Retry', 'action': 'retry'}],
        },
    ]
    panel = model.reduce_panel(
        {
            'session': 'sess_1',
            'gateway': 'hub',
            'profile': 'default',
            'outcome_json': outcome,
            'tasks': [],
            'done': [],
            'cards': {},
            'requests': requests,
        },
        now=10_000.0,
    )
    assert len(panel['sections']['needs_you']) == 2
    assert panel['sections']['stuck'] == []


def test_aurora_asks_consumes_panel_bucket_and_passthrough_normalized_asks():
    aa = _load('_sp_cp_proj_aa', 'aurora_asks.py')

    # 1. _extract_asks_from_state trusts CP's panel_bucket over stale red/block_kind
    asks, _, _ = aa._extract_asks_from_state(
        {
            'asks': [],
            'cards': [
                {'id': 'c_wait', 'status': 'blocked', 'red': True, 'block_kind': 'human', 'panel_bucket': 'waiting'},
                {'id': 'c_need', 'status': 'blocked', 'red': False, 'panel_bucket': 'needs_you', 'title': 'Need input'},
            ],
        },
        'sess_1',
    )
    assert [a['card_id'] for a in asks] == ['c_need']

    # 2. Server-normalized ask passes through to_panel_request + normalize_attention_ask intact
    server_ask = {
        'id': 'ask_srv_1',
        'session_id': 'sess_1',
        'card_id': 'c_srv_1',
        'ask_kind': 'stuck_card',
        'attention_normalized': True,
        'category': 'decisions',
        'archetype_label': 'Stuck Card',
        'origin': 'acme · c_srv_1',
        'impact': 'Waiting on you',
        'title': 'Retry stalled worker',
        'situation': 'Worker hit a transient API outage on step 3.',
        'step_list': [],
        'if_skipped': 'Card remains paused.',
        'choices': [
            {
                'id': 'retry',
                'label': 'Retry now',
                'consequence': '',
                'hasExplicitConsequence': False,
                'action': 'retry',
                'recommended': True,
            },
        ],
        'recommendation': {
            'id': 'retry',
            'choice_id': 'retry',
            'label': 'Retry now',
            'why': 'Upstream API recovered 5 minutes ago.',
            'action': 'retry',
        },
    }
    panel_req = aa.to_panel_request(server_ask, profile='default', gateway='hub')
    assert panel_req['attention_normalized'] is True
    assert panel_req['recommendation']['why'] == 'Upstream API recovered 5 minutes ago.'
    assert aa._can_passthrough_normalized_ask(panel_req) is True
    norm = aa.normalize_attention_ask(panel_req)
    assert norm['archetype_label'] == 'Stuck Card'
    assert norm['recommendation']['why'] == 'Upstream API recovered 5 minutes ago.'


def test_waiting_rows_preserve_effectively_deferred_and_transitively_stuck_and_wait_summary_treats_as_deferred():
    model = _load('_sp_cp_proj_model_liveness', 'model.py')
    hm = _load('_sp_cp_proj_hm_liveness', 'health_momentum.py')
    now = 10_000.0
    tasks = [
        {
            'id': 'c_eff_def',
            'title': 'Blocked on deferred root',
            'status': 'blocked',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'waiting',
            'effectively_deferred': True,
            'transitively_stuck': False,
        },
        {
            'id': 'c_trans_stuck',
            'title': 'Blocked on stuck root',
            'status': 'blocked',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'waiting',
            'effectively_deferred': False,
            'transitively_stuck': True,
        },
        {
            'id': 'c_plain_wait',
            'title': 'Legacy card without flags',
            'status': 'blocked',
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'waiting',
        },
        {
            'id': 'c_running',
            'title': 'Active worker',
            'status': 'running',
            'activity_at': now - 20,
            'source': 'aurora',
            'gateway': 'hub',
            'profile': 'default',
            'board': 'default',
            'panel_bucket': 'running',
            'effectively_deferred': False,
            'transitively_stuck': False,
        },
    ]
    bundle = {
        'gateway': 'hub',
        'profile': 'default',
        'computed_at': now,
        'tasks': tasks,
        'done': [],
        'cards': {},
        'requests': [],
    }
    panel = model.reduce_panel(bundle, now=now)
    by_id = {v['id']: v for v in panel['sections']['waiting']}
    assert by_id['c_eff_def']['effectively_deferred'] is True
    assert by_id['c_eff_def']['transitively_stuck'] is False
    assert by_id['c_trans_stuck']['effectively_deferred'] is False
    assert by_id['c_trans_stuck']['transitively_stuck'] is True
    assert 'effectively_deferred' not in by_id['c_plain_wait']
    assert 'transitively_stuck' not in by_id['c_plain_wait']
    run_row = panel['sections']['running'][0]
    assert 'effectively_deferred' not in run_row
    assert 'transitively_stuck' not in run_row

    # session_wait_summary treats effectively_deferred the same as is_deferred (deprioritized behind active waits)
    sections = {
        'needs_you': [],
        'stuck': [],
        'running': [],
        'waiting': [
            {
                'key': 'card:c_eff_def',
                'title': 'Deferred CI wait',
                'effectively_deferred': True,
                'waiting_since': now - 600,
                'blocker': {'kind': 'CI', 'target': {'label': 'PR #42', 'number': 42}, 'status': {'word': 'pending'}},
            },
            {
                'key': 'card:c_active',
                'title': 'Active card wait',
                'effectively_deferred': False,
                'waiting_since': now - 60,
                'blocker': {'kind': 'CARD', 'target': {'label': 'Upstream work'}, 'status': {'word': 'running'}},
            },
        ],
        'ready': [],
        'done': [],
    }
    summary = hm.session_wait_summary(sections, {}, ref_now=now)
    assert summary is not None
    assert summary['kind'] == 'CARD'
    assert summary['label'] == 'Upstream work'
