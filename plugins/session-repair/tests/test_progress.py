"""BS-no-progress (skill session-progress): one test per verdict, plus replays of the two real cases of 2026-11-27.

Each test runs the real scanner tick after tick over a board built with core's kanban_db, persisting the snapshots
between ticks as run.py does, and reads the per-chat verdict and the findings.
"""
import json

import pytest

pytest.importorskip('hermes_cli.kanban_db')

from sr_helpers import PLUGIN, Env, fixtures, load  # noqa: E402

F = fixtures()
P = load('_sr_progress', PLUGIN / 'progress.py')
RULE = 'BS-no-progress'
M = 60


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    # No live background processes unless a test says so (the host's own registry is not the fixture's).
    monkeypatch.setattr(e.scan_mod, '_process_chats', lambda src: set())
    monkeypatch.setattr(e.scan_mod, 'chat_processes', lambda src, chats: {})
    return e


def tick(env, now):
    r = env.scan(now=now, rules=[RULE])
    assert not [x for x in r['errors'] if 'progress' in x['where']], r['errors']
    P.persist(r.pop('_progress_snapshots'), env.home, now)
    return r


def verdict(r, chat=F.CHAT):
    return r['progress']['by_chat'].get(chat)


def hits(r, card=None, chat=None):
    return [f for f in r['findings'] if f['id'] == RULE and (card is None or f['card'] == card)
            and (chat is None or f['chat'] == chat)]


def running_with_event(conn, now, *, event_s):
    tid = F.running_healthy(conn, now)
    F.event(conn, tid, 'commented', {'author': 'default', 'comment_id': 1}, at=now - event_s)
    return tid


# ── the verdicts ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_terminal_restricted_parent_does_not_predict_promotion():
    # Current structural hold replaces legacy decision_hold_restricted authority.
    from sr_helpers import current_parent_control
    current_parent_control(restricted=True)


def test_terminal_unrestricted_parent_still_predicts_promotion():
    # Current static promotion investigation; semantic prediction remains pending.
    from sr_helpers import current_parent_control
    current_parent_control()


def test_fresh_current_run_liveness_defers_board_only_miss_without_claiming_progress():
    from sr_helpers import current_runtime_control, unavailable_live_contract
    from test_current_scan import NOW
    for elapsed in (31*60, 62*60):
        row, data, result = current_runtime_control(age=elapsed, now=NOW+elapsed)
        assert result['findings'] == []
        assert result['_progress_snapshots'] == {} and result['progress'] == {}
    unavailable_live_contract('BS-no-progress:semantic',
        original_case='test_fresh_current_run_liveness_defers_board_only_miss_without_claiming_progress')


def test_continuous_heartbeat_is_eventually_runtime_unverified_not_a_proven_stall():
    # Port the running visibility contract to the actual current producer.
    # Automatic CP heartbeat changes card.updated_at, not card_events. This
    # narrow port does not fabricate legacy progress snapshots or verdicts.
    from test_current_progress import live, iso, C, S, wire, NOW
    diagnosed = []
    for minutes in range(15, 481, 15):
        now = NOW + minutes * M
        row, data = live(minutes * M, now=now)
        assert data['runs'][0]['started_at'] == iso(NOW)
        with wire([row], data) as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: now) as src:
            r = S.current_scan(rules=[RULE], source=src, now=now)
        found = hits(r, card=row['id'])
        assert not r['progress'] and not r['_progress_snapshots']
        assert all(req[0] == 'GET' for req in requests)
        if minutes < 240:
            assert found == [], 'row-618 shape (~100min) must remain deferred'
        elif minutes == 240:
            assert found, 'automatic liveness must not hide board silence forever'
        if found:
            diagnosed.extend(found)
            for f in found:
                assert f['variant'] == 'runtime_unverified'
                assert f['fix']['kind'] == 'card', 'investigate; do not wake/reclaim an active worker'
                assert f['evidence']['runtime_live'] is True
                assert f['evidence']['runtime_progress'] == 'unknown'
                assert f['evidence']['board_silent_s'] >= 4 * 3600
                assert 'runtime progress unknown' in f['summary']
    assert diagnosed


def test_runtime_ceiling_survives_a_snapshot_restart_and_real_progress_rearms_it(tmp_path):
    from test_current_progress import live, comment, iso, C, S, wire, NOW
    # No carried snapshot can grant another four hours to an old live run.
    # Current producer comments are separately acquired, not synthetic events.
    def observe(now, report_at=None):
        row, data = live(now - (NOW - 4 * 3600), now=now)
        if report_at is not None:
            data['comments'] = [comment(report_at)]
        assert data['runs'][0]['started_at'] == iso(NOW - 4 * 3600)
        with wire([row], data) as (client, _), C.CanonicalSources({'owned'}, client=client, clock=lambda: now) as src:
            result = S.current_scan(rules=[RULE], source=src, now=now)
        assert not result['_progress_snapshots'] and not result['progress']
        return result
    for minutes in (0, 15):
        r = observe(NOW + minutes * M)
        assert hits(r)[0]['variant'] == 'runtime_unverified'
    assert P.load_snapshot(tmp_path, 'owned') is None
    for minutes in (30, 61, 120):
        assert hits(observe(NOW + minutes * M, NOW + 20 * M)) == []
    assert hits(observe(NOW + 260 * M, NOW + 20 * M))[0]['variant'] == 'runtime_unverified'


def test_runtime_ceiling_cannot_override_an_execution_hold():
    now = 50_000
    obs = _obs(held='spend_decision', runtime_liveness_at=now - 30, runtime_started_at=1)
    cur = {'chat': 'c', 'cards': {'t': obs}, 'last_message_id': 1, 'processes': {}}
    a = P.evaluate(None, cur, now, long_wait={})
    obs['runtime_liveness_at'] = now + 900 - 30
    b = P.evaluate(a['snapshot'], cur, now + 900, long_wait={})
    assert not b['missed']
    assert b['snapshot']['cards']['t']['prediction']['terminal'] == 'held'


@pytest.mark.parametrize('offset', [-301, 1])
def test_stale_or_future_heartbeat_does_not_defer_running_miss(offset):
    from sr_helpers import current_runtime_control, current_wire_scan
    from test_current_scan import NOW, iso
    row, data, positive = current_runtime_control()
    row['last_heartbeat_at'] = data['runs'][0]['last_heartbeat_at'] = iso(NOW+offset)
    row['updated_at'] = row['last_heartbeat_at']
    denied = current_wire_scan([row], {row['id']:data}, ['BS-no-progress'], now=NOW)
    assert denied['findings'] == []
    if offset > 0:
        # Canonical inventory chronology refuses before a card can be acquired.
        assert denied['error_count'] and denied['coverage']['BS-no-progress'] == 'unavailable'
    else:
        assert denied['refusals']
    assert denied['_progress_snapshots'] == {}
    # Invalid runtime custody is not evidence for an old semantic miss.
    assert not denied['progress']


@pytest.mark.parametrize('invalid', ['ended', 'foreign'])
def test_ended_or_foreign_run_heartbeat_cannot_defer(invalid):
    from sr_helpers import current_runtime_control, current_wire_scan
    from test_current_scan import NOW, iso
    row, data, positive = current_runtime_control()
    if invalid == 'ended':
        data['runs'][0].update(status='done', ended_at=iso(NOW-1))
    else:
        data['runs'][0]['id'] = 'foreign-run'
    denied = current_wire_scan([row], {row['id']:data}, ['BS-no-progress'], now=NOW)
    assert denied['findings'] == [] and denied['refusals']
    assert denied['coverage']['BS-no-progress'] == 'unavailable'
    assert denied['_progress_snapshots'] == {}


def test_first_sight_is_a_baseline_and_judges_nothing():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_first_sight_is_a_baseline_and_judges_nothing', parameters={})


def test_progress_card_done():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_progress_card_done', parameters={})


def test_progress_non_heartbeat_event_resets_the_window():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_progress_non_heartbeat_event_resets_the_window', parameters={})


def test_healthy_running():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_healthy_running', parameters={})


def test_healthy_ci_wait():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_healthy_ci_wait', parameters={})


def test_clock_park_not_due():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_clock_park_not_due', parameters={})


def test_valid_red():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_valid_red', parameters={})


def test_triage_card_is_a_decision_queue_not_a_miss():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_triage_card_is_a_decision_queue_not_a_miss', parameters={})


def test_invalid_red_is_not_terminal():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_invalid_red_is_not_terminal', parameters={})


def test_missed_once_nudges():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_missed_once_nudges', parameters={})


def test_missed_twice_files_a_fix_card():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_missed_twice_files_a_fix_card', parameters={})


def test_progress_between_misses_resets_the_count():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_progress_between_misses_resets_the_count', parameters={})


def test_a_chat_turn_is_progress():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:transcript', original_case='test_a_chat_turn_is_progress', parameters={})


def test_session_repairs_own_nudge_is_not_progress():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:transcript', original_case='test_session_repairs_own_nudge_is_not_progress', parameters={})


def test_process_only():
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:process', original_case='test_process_only')


def test_chat_with_cards_ignores_its_processes_for_misses():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:process', original_case='test_chat_with_cards_ignores_its_processes_for_misses', parameters={})


def test_another_rules_finding_on_the_card_wins():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_another_rules_finding_on_the_card_wins', parameters={})


def test_stale_snapshot_is_a_new_baseline():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_stale_snapshot_is_a_new_baseline', parameters={})


def test_scan_writes_no_snapshot(tmp_path):
    from sr_helpers import current_runtime_control
    before = list(tmp_path.rglob('*'))
    _, _, out = current_runtime_control()
    assert out['_progress_snapshots'] == {} and out['progress'] == {}
    assert list(tmp_path.rglob('*')) == before, 'read-only current scan writes no progress snapshot'


# ── replays of the real cases (2026-11-27, hub board) ────────────────────────────────────────────────────────────
REVIEW_DONE = 1795817942          # t_01a21f0f395684a1 (exact-head review) completed 22:19:02Z
PRODUCER_PARK = 1795817634        # t_01a214179dabda32 scheduled 22:13:54Z until 11-28 10:00Z, awaiting that review
CHAT_PARK = 1795818626            # t_01a21c00a2e628c8 (the chat's card) scheduled 22:30:26Z, awaiting the producer
WAKE_AT = 1795860000              # 2026-11-28T10:00:00Z, both parks


def test_replay_producer_parked_after_its_awaited_review_was_done():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_replay_producer_parked_after_its_awaited_review_was_done', parameters={})


def test_replay_chat_whose_only_waits_are_two_bare_hub_processes():
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-no-progress:process', original_case='test_replay_chat_whose_only_waits_are_two_bare_hub_processes')


def test_overdue_producer_park_with_a_fresh_healthy_receipt_is_not_a_miss():
    from sr_helpers import current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    rules = ['BS-long-wait','BS-no-progress']
    for kind in ('ci','external',None):
        row, data = producer()
        for k in (0,1,2,3,5):
            at = NOW+k*15*M
            payload = {'schema':1,'adapter':'shell','health':'ok','state':'external_running',
                'observed_at':at-100,'next_due_at':at+800,'every':900,
                'consecutive_failures':0,'failing_since':None}
            if kind is not None: payload['awaiting'] = {'kind':kind,'ref':'job'}
            data['events'].append({'id':21+k,'kind':'external_watch',
                'payload':payload,'created_at':iso(at-100)})
            out = current_wire_scan([row],{row['id']:data},rules,now=at)
            assert out['findings'] == [] and out['error_count']
            assert all(out['coverage'][r]=='unavailable' for r in rules)
            assert out['_progress_snapshots'] == {} and out['progress'] == {}
            assert any('retired receipt' in e['error'] for e in out['errors'])
    # Refreshing historical receipts cannot prove healthy_wait, functioning
    # monitoring, semantic progress or miss-rearm. Those original positive
    # contracts are explicitly unresolved, not made green by empty snapshots.


# ── the nudge lane (after the soak) ──────────────────────────────────────────────────────────────────────────────
def test_nudge_revalidates_and_words_a_no_progress_finding():
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused
    mod, finding = manual_nudge_target(progress=True)
    assert finding['variant'] == 'runtime_unverified'
    text = mod.message(finding, [])
    assert text.startswith('[session-repair] No progress seen for ')
    # Board visibility is not restored semantic prediction or nudge authority.
    assert_manual_nudge_refused(mod, finding, text=text)
    finding['evidence']['last_event'] = {'id':21,'kind':'card.comment_created'}
    assert_manual_nudge_refused(mod, finding, text=text)


# ── the pure evaluator ───────────────────────────────────────────────────────────────────────────────────────────
def _obs(**kw):
    base = {'board': 'default', 'status': 'running', 'title': 't', 'run_id': 1, 'event_id': 5, 'event_at': 0,
            'event_kind': 'claimed', 'last_event': {'id': 5}, 'human': False, 'held': None, 'park': None,
            'awaited': None, 'awaited_status': None, 'awaited_done_at': None, 'awaited_observed': False,
            'watch': None, 'healthy': None, 'parents_open': None, 'parents_done_at': None, 'skip': False}
    return {**base, **kw}


def test_merge_queue_position_change_is_progress():
    park = {'id': 9, 'at': 0, 'kind': 'scheduled', 'wake_at': 9e9, 'probe': True, 'expected_s': None,
            'reason': '', 'why': 'merge queue'}
    a = _obs(status='scheduled', park=park, awaited={'kind': 'external', 'ref': 'merge-queue/858'},
             watch=['external_running', 'position 4'])
    cur = {'chat': 'c', 'cards': {'t': a}, 'last_message_id': 1, 'processes': {}}
    first = P.evaluate(None, cur, 1000, long_wait={'external': 3 * 3600})
    assert first['snapshot']['cards']['t']['prediction']['expect'].startswith('merge-queue')
    b = dict(a, watch=['external_running', 'position 2'])
    res = P.evaluate(first['snapshot'], dict(cur, cards={'t': b}), 1000 + 15 * M, long_wait={'external': 3 * 3600})
    assert res['verdict'] == 'progress' and res['signals'][0]['signal'] == 'producer'


def test_snapshot_files_are_atomic_and_pruned(tmp_path):
    P.persist({'c': {'version': P.VERSION, 'chat': 'c', 'at': 1, 'cards': {}}}, tmp_path, 1)
    assert P.load_snapshot(tmp_path, 'c')['chat'] == 'c'
    assert P.load_snapshot(tmp_path, 'other') is None
    old = P.progress_dir(tmp_path) / 'gone.json'
    old.write_text('{}')
    import os
    os.utime(old, (1, 1))
    P.persist({'c': {'version': P.VERSION, 'chat': 'c', 'at': 1, 'cards': {}}}, tmp_path, P.KEEP_S + 10)
    assert not old.exists() and P.load_snapshot(tmp_path, 'c')
