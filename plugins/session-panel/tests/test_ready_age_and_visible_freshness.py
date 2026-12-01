"""Tests for READY wait-time surfacing (`ready_since`) and visible-panel freshness."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import model
from test_feed import Readers, feedmod, make

NOW = 1_800_000_000.0


def _bundle(tasks, *, cards=None, computed_at=NOW):
    return {
        'session': 'S1',
        'gateway': 'hermes-hub',
        'profile': 'default',
        'computed_at': computed_at,
        'tasks': list(tasks),
        'done': [],
        'cards': cards or {},
        'requests': [],
    }


def test_ready_card_exposes_explicit_ready_since_even_when_reason_unknown():
    ready_at = NOW - 14 * 60
    row = {
        'id': 't_ready_1',
        'title': 'Ready waiting task',
        'source': 'aurora',
        'status': 'ready',
        'board': 'default',
        'ready_since': ready_at,
        'created_at': NOW - 3600,
    }
    reduced = model.reduce_panel(_bundle([row]), now=NOW)
    assert len(reduced['sections']['ready']) == 1
    out = reduced['sections']['ready'][0]
    assert out['detail'] == 'ready · execution reason unknown'
    assert out['ready_since'] == ready_at


def test_ready_card_derives_ready_since_from_detail_task_events_or_updated_at():
    unblocked_at = NOW - 45 * 60
    row_ev = {
        'id': 't_ready_ev',
        'title': 'Unblocked task',
        'source': 'aurora',
        'status': 'ready',
        'board': 'default',
        'created_at': NOW - 7200,
    }
    cards = {
        't_ready_ev': {
            'detail': {
                'task': {'id': 't_ready_ev', 'source': 'aurora', 'status': 'ready', 'created_at': NOW - 7200},
                'events': [
                    {'id': 1, 'kind': 'created', 'created_at': NOW - 7200, 'payload': {'status': 'blocked'}},
                    {'id': 2, 'kind': 'unblocked', 'created_at': unblocked_at, 'payload': {'to': 'ready'}},
                ],
            }
        }
    }
    reduced = model.reduce_panel(_bundle([row_ev], cards=cards), now=NOW)
    assert reduced['sections']['ready'][0]['ready_since'] == unblocked_at

    # Fallback to updated_at / created_at when no explicit ready_since or transition event exists
    updated_at = NOW - 130 * 60
    row_fb = {
        'id': 't_ready_fb',
        'title': 'Fallback ready task',
        'source': 'aurora',
        'status': 'ready',
        'board': 'default',
        'updated_at': updated_at,
        'created_at': NOW - 10_000,
    }
    reduced_fb = model.reduce_panel(_bundle([row_fb]), now=NOW)
    assert reduced_fb['sections']['ready'][0]['ready_since'] == updated_at


def test_ready_card_rejects_future_ready_since_and_accepts_iso_strings():
    row_future = {
        'id': 't_ready_future',
        'title': 'Clock skew task',
        'source': 'aurora',
        'status': 'ready',
        'board': 'default',
        'ready_since': NOW + 300,
    }
    reduced_future = model.reduce_panel(_bundle([row_future]), now=NOW)
    assert 'ready_since' not in reduced_future['sections']['ready'][0]

    row_iso = {
        'id': 't_ready_iso',
        'title': 'ISO timestamp task',
        'source': 'aurora',
        'status': 'ready',
        'board': 'default',
        'ready_since': '2026-11-30T00:00:00Z',
    }
    reduced_iso = model.reduce_panel(_bundle([row_iso]), now=1_800_000_000.0)
    assert reduced_iso['sections']['ready'][0]['ready_since'] == 1795996800.0


def test_visible_mounted_panel_with_blocked_cards_stays_fresh_without_polling_background_chats():
    f, r, pushed, t = make()
    blocked_card = {
        'id': 't_blocked_1',
        'title': 'Needs your decision',
        'status': 'blocked',
        'board': 'default',
        'human_request': {
            'action': 'approve_plan',
            'why_human': 'Choose rollout option',
            'interaction': 'decision',
        },
    }
    r.links = {'S_visible': [blocked_card], 'S_background': [blocked_card]}
    f.changes(['S_visible', 'S_background'])
    f.tick()  # complete initial bootstrap pass (self._stamps is None)
    # Mount only S_visible on a visible panel (no running cards in either chat).
    f._panel_subscribers['win-1'] = ('S_visible', t['now'] + 600)

    bg_before = f.bundles['S_background']['bundle']['computed_at']
    assert f._running_deadlines() == {}
    assert f._visible_deadlines(t['now']) == {'S_visible': t['now'] + f.full_every_s * 0.75}

    # Advance to 50s (past 45s visible deadline, before 60s TTL): tick refreshes S_visible ONLY.
    t['now'] += 50
    f.tick()
    assert f.bundles['S_visible']['bundle']['computed_at'] == t['now']
    assert f._bundle_fresh('S_visible', t['now'])
    assert f.bundles['S_background']['bundle']['computed_at'] == bg_before

    # Advance another 20s (total 70s > 60s TTL): S_visible is STILL fresh, S_background aged out untouched.
    t['now'] += 20
    assert f._bundle_fresh('S_visible', t['now'])
    assert not f._bundle_fresh('S_background', t['now'])


def test_focusing_a_stale_chat_wakes_feed_for_refresh():
    f, r, pushed, t = make()
    r.links = {'S1': [{'id': 't_1', 'title': 'Blocked', 'status': 'blocked', 'board': 'default'}]}
    f.changes(['S1'])
    t['now'] += f.full_every_s + 5
    f._wake.clear()
    f.changes_bytes([], subscriber='panel-1', visible_session='S1')
    assert f._wake.is_set()
