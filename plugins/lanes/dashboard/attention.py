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
    import sys as _hermes_sys, threading as _hermes_threading
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        module._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(spec.name)
        _hermes_sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(spec.name, None)
            else:
                _hermes_sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module


def project(cards, evidence, *, board=None):
    model = panel_model()
    rows = []
    for card in cards:
        if card.get('reason') != 'you':
            continue
        raw = card.get('attention')
        if not isinstance(raw, dict):
            return {'available': False, 'rows': [], 'reason': 'Attention needs the companion core update'}
        # The flow's raw attention object predates aggregate board stamping.
        # Qualify before ask/key/target projection, not after boards are merged.
        if board is not None:
            raw = {**raw, 'board': board}
        if not model.human_owned(raw):
            return {'available': False, 'rows': [], 'reason': 'Attention snapshot is incompatible'}
        db = evidence.connection(card['id'])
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
