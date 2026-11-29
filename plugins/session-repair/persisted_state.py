"""Read-only SessionState publications. No producer, polling, TTL or raw-board fallback.

The path is the caller's served profile home, never a cross-profile search. Card
keys remain owner-qualified; a bare id is not sufficient to choose an owner.
"""
import json
import sqlite3
from pathlib import Path
from contextlib import closing


def read_states(path, session_id=None):
    path = Path(path)
    # Match core hermes_state_session_status_snapshot._identity: the served
    # SessionDB home determines profile, not a process-wide HERMES_PROFILE.
    profile = path.parent.name if path.parent.parent.name == 'profiles' else 'default'
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        conn.execute('PRAGMA query_only=ON')
        if session_id is None:
            rows = conn.execute('SELECT body, next_change_at FROM session_state ORDER BY rev').fetchall()
        else:
            rows = conn.execute('SELECT body, next_change_at FROM session_state WHERE lineage=COALESCE('
                                '(SELECT lineage FROM session_state_alias WHERE session_id=?), ?)',
                                (session_id, session_id)).fetchall()
        objects = []
        for row in rows:
            obj = json.loads(row[0])
            if not isinstance(obj, dict):
                raise ValueError('invalid SessionState publication')
            objects.append({**obj, 'next_change_at': row[1]})
    for obj in objects:
        if (obj.get('version') != 2 or not isinstance(obj.get('identity'), dict)
                or obj['identity'].get('profile') != profile):
            raise ValueError('SessionState owner/version mismatch')
        if (not isinstance(obj.get('cards'), dict) or not isinstance(obj.get('header'), dict)
                or not isinstance(obj.get('sources'), dict) or not isinstance(obj.get('session'), dict)
                or not isinstance(obj.get('asks'), list)):
            raise ValueError('invalid SessionState publication')
    return objects


def known(obj):
    sources = obj.get('sources') or {}
    required = {'cards', 'controls', 'turn', 'subagents', 'processes', 'goals'}
    return (bool(obj.get('header', {}).get('status'))
            and obj['header']['status'] != 'unknown'
            and isinstance(sources, dict) and required <= sources.keys()
            and all(isinstance(s, dict) and s.get('coverage') == 'complete' for s in sources.values()))


def red_known(obj):
    """Unknown execution phase does not erase core's positive overdue-triage diagnosis.

    This exception is ONLY the producer's execution-status marker. Acquisition
    failures, unknown inbox/turn/runtime coverage and unknown headers still fail
    closed; each target must additionally be published red and source-live.
    """
    cards = obj.get('sources', {}).get('cards', {})
    if cards == {'coverage': 'unknown', 'reason': 'card_status_unavailable'}:
        obj = {**obj, 'sources': {**obj['sources'], 'cards': {'coverage': 'complete'}}}
    return known(obj)


def card_rows(obj):
    asks = {a.get('card'): a for a in obj.get('asks', []) if a.get('state') == 'open'}
    gateway = obj['identity']['gateway']
    for key, card in obj['cards'].items():
        if not card.get('linked', True):
            continue
        fresh = card.get('source', {}).get('freshness') == 'live'
        ask = asks.get(key)
        # Human ownership is selected by core, never inferred from block prose.
        hr = ({'action': ask['question'], 'choices': ask.get('choices', [])} if ask else None)
        yield {**card, 'key': key, 'status': card['lifecycle'] if fresh else 'unknown',
               'remote': card.get('gateway') != gateway, 'db': None,
               'created': None, 'completed': None, 'human_request': hr,
               'block_kind': card.get('blocked_on'), 'pinned': bool(card.get('red')),
               'notice_only': False, 'watch': False, 'stale': not fresh,
               'session_state_rev': obj['rev']}
