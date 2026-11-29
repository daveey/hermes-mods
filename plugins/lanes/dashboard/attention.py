"""Read-only attention from persisted SessionState and CardInventory.

No board reads, classification, request creation or consumer-owned freshness clock.
Inventory covers cards which have never belonged to a chat. Session publications
supply known memberships, not an authoritative negative membership census.
"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

try:
    from hermes_constants import get_hermes_home
except ImportError:  # core-free plugin test/install: no publication authority
    def get_hermes_home() -> Path:
        raise ImportError('Hermes home binding unavailable')


def unavailable(reason):
    return {'available': False, 'coverage': 'unknown', 'rows': [], 'reason': reason}


def persisted():
    # The isolated projector has no process-local store. Opening a writer here
    # would create a second producer; read the served home's publication only.
    home = Path(get_hermes_home())
    path = home / 'state.db'
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')  # inventory + memberships from one publication snapshot
        row = conn.execute('SELECT body FROM session_state_inventory WHERE id=1').fetchone()
        states = [json.loads(row[0]) for row in conn.execute('SELECT body FROM session_state ORDER BY rev')]
        inventory = json.loads(row[0]) if row else None
    profile = home.name if home.parent.name == 'profiles' else 'default'
    if inventory is not None and inventory.get('identity', {}).get('profile') != profile:
        raise ValueError('Card inventory profile mismatch')
    if any(state.get('identity', {}).get('profile') != profile for state in states):
        raise ValueError('SessionState profile mismatch')
    return inventory, states


def attach(view):
    """Fresh canonical read at delivery, never part of a cached lane projection."""
    current = project()
    if not current['available'] and 'attention' not in view:
        # Older/no-core metric-only responses have no status contract. Absence
        # is unknown, never an authoritative empty inventory.
        return view
    return {**view, 'attention': current}


def project(cards=(), evidence=None, *, board=None, inventory=None, sessions=None):
    # ``cards`` supplies lane labels only. Neither the legacy reason nor the raw
    # attention payload can grant attention authority.
    if inventory is None or sessions is None:
        try:
            inventory, sessions = persisted()
        except (ImportError, AttributeError, OSError, RuntimeError, ValueError, sqlite3.Error):
            return unavailable('Canonical attention is unavailable')
    if not isinstance(inventory, dict) or inventory.get('version') != 2:
        return unavailable('Card inventory has not been captured')
    if inventory.get('coverage') != 'known':
        return unavailable('Card inventory coverage is unknown')
    if any(str(key).startswith('requests:') for key in inventory.get('errors', {})):
        return unavailable('Canonical request coverage is unknown')
    if not isinstance(inventory.get('cards'), dict) or not isinstance(sessions, list):
        return unavailable('Canonical attention snapshot is incompatible')

    memberships = {}
    for state in sessions:
        identity = state.get('identity') or {}
        if state.get('version') != 2:
            return unavailable('Session state snapshot is incompatible')
        owner = (identity.get('gateway'), identity.get('profile'), identity.get('tip'))
        if not all(owner):
            return unavailable('Session owner is unavailable')
        for key, card in state.get('cards', {}).items():
            if card.get('linked'):
                # Map keys can be local board/id in one home and qualified in
                # another; the published view key preserves the card owner.
                memberships.setdefault(card.get('view', {}).get('key'), set()).add(owner)

    rows = []
    for key, card in inventory['cards'].items():
        if board is not None and card.get('board') != board:
            continue
        # Consume the canonical category; do not infer from lifecycle, age or
        # human_request. Red stuck/triage cards are not invented human asks.
        if card.get('section') != 'needs_you' or not card.get('red'):
            continue
        view = card.get('view') or {}
        target = next((a.get('target') for a in view.get('actions', [])
                       if a.get('kind') == 'open_card' and not a.get('role')), None)
        if not isinstance(target, dict) or not all(target.get(k) for k in ('id', 'gateway', 'profile', 'board')):
            return unavailable('Card owner navigation is unavailable')
        lane = next((c.get('lane') for c in cards if c.get('id') == card['id']
                     and c.get('board', board) == card['board']
                     and c.get('gateway', inventory['identity']['gateway']) == card['gateway']), None)
        links = [{'chat_gateway': g, 'chat_profile': p, 'chat_session': s}
                 for g, p, s in sorted(memberships.get(view['key'], ()))]
        rows.append({'id': card['id'], 'key': view['key'], 'title': view['title'],
                     'lane': lane, 'links': links, 'unlinked': False if links else None,
                     'links_coverage': 'known' if links else 'unknown', 'target': dict(target)})
    return {'available': True, 'coverage': 'known', 'rows': rows,
            'inventory_rev': inventory.get('rev')}
