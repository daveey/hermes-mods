"""Card-keyed sidebar attention from the SAME evidence as the lane totals.

These are read-only Open-card rows, never canonical decision controls. A skipped
or withdrawn consent request is not recreated by exposing its still-blocked card.
"""
import importlib.util
import sqlite3
from pathlib import Path


def panel_model():
    path = Path(__file__).resolve().parents[2] / 'session-panel' / 'model.py'
    spec = importlib.util.spec_from_file_location('_lanes_attention_model', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def project(cards, evidence, *, board=None, local_connection=None):
    model = panel_model()
    rows = []
    for card in cards:
        if card.get('reason') != 'you':
            continue
        raw = card.get('attention')
        if not isinstance(raw, dict):
            return {'available': False, 'rows': [], 'reason': 'Attention needs the companion core update'}
        # Flow attention omits source coordinates. Recover them from the SAME
        # selected card as its history/membership, not the serving gateway or a
        # linked chat (a foreign chat can shepherd this owner's card).
        source = evidence.row(card['id'])
        source = dict(source) if source is not None else {}
        db = evidence.connection(card['id'])
        gateway = source.get('created_on')
        if not gateway:
            # created_on is Board-written: pending native rows are NULL until
            # echoed. Only the selected LOCAL source may use its own identity.
            local = (local_connection if local_connection is not None
                     else getattr(evidence, 'local', getattr(evidence, 'conn', db)))
            if db is not local or not source:
                return {'available': False, 'rows': [], 'reason': 'Attention source owner is unavailable'}
            has_identity = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kanban_sync_state'").fetchone()
            identity = (db.execute('SELECT gateway_id, board_id FROM kanban_sync_state LIMIT 1').fetchone()
                        if has_identity else None)
            # install_or_remove seeds an unenrolled local: board and provisional
            # gateway. It is not a routable owner until ensure_identity enrolls it.
            # Board-less/unenrolled installs retain the serving-local contract.
            # Other SQL failures propagate, not mistaken for missing identity.
            gateway = identity[0] if identity and not str(identity[1]).startswith('local:') else None
        # tasks rows have no profile/gateway fields. Shared boards are in the
        # default-profile home; chat profiles never qualify the card owner.
        raw = {**raw, 'gateway': gateway, 'profile': 'default',
               'board': board if board is not None else raw.get('board', 'default')}
        if not model.human_owned(raw):
            return {'available': False, 'rows': [], 'reason': 'Attention snapshot is incompatible'}
        # Membership is not a creator session_id: automation and worker sessions
        # can have those without a user-facing chat. Ignore released subscriptions.
        # One chat holds a created and a shepherd row per card: list each chat once.
        try:
            links = [dict(r) for r in db.execute(
                'SELECT chat_gateway,chat_profile,chat_session FROM task_chat_links '
                'WHERE task_id=? AND released=0 GROUP BY chat_gateway,chat_profile,chat_session '
                'ORDER BY MIN(rowid)', (card['id'],))]
        except sqlite3.Error:
            return {'available': False, 'rows': [], 'reason': 'Chat membership is unavailable'}
        view = model.ask(raw)
        rows.append({'id': card['id'], 'key': view['key'], 'title': view['title'],
                     'lane': card['lane'], 'links': links, 'unlinked': not links,
                     'target': model.target(raw)})
    return {'available': True, 'rows': rows}
