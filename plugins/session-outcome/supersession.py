"""Suppression-only retirement of this producer's answered-in-chat asks.

A later outcome is not a choice or execution approval. Canonical withdrawal wins
before the ledger mirror is retired; migrate_step cannot reopen a withdrawal.
"""
import importlib.util
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time


def _chat_mod():
    key = 'session_outcome_user_steps_chat'
    path = (Path(__file__).resolve().parents[1] / 'user-steps' / 'chat.py').resolve()
    existing = sys.modules.get(key)
    if existing is not None and not getattr(existing, '_hermes_loading', False) and Path(getattr(existing, '__file__', '')).resolve() == path:
        return existing
    with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        existing = sys.modules.get(key)
        if existing is not None and not getattr(existing, '_hermes_loading', False) and Path(getattr(existing, '__file__', '')).resolve() == path:
            return existing
        spec = importlib.util.spec_from_file_location(key, path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        mod._hermes_loading = True
        prev_mod = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            if prev_mod is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = prev_mod
            raise
        finally:
            mod.__dict__.pop('_hermes_loading', None)
    return mod


def messages(us, session_id):
    chat = _chat_mod()
    if chat is not None and callable(getattr(us, 'ActionStore', None)):
        store = us.ActionStore(read_only=True)
        store_path = getattr(store, 'path', None)
        pg_bridge = getattr(chat, '_pg_bridge', None)
        cfg = pg_bridge.aurora_user_steps_config(store_path) if (pg_bridge and store_path) else None
        if cfg is not None:
            rows = chat._load_aurora_messages(cfg[0], cfg[1], session_id)
            if rows is None:
                raise OSError('Aurora session messages unavailable')
            return rows
    conn = us._ro_connect(us._state_db())
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            'SELECT id,role,content,timestamp,display_kind,tool_calls FROM messages '
            'WHERE session_id=? AND active=1 ORDER BY id', (session_id,))]
    finally:
        conn.close()


def user_rows(us, rows):
    out = []
    for row in rows:
        raw = row['content']
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            pass
        text = (raw if isinstance(raw, str) else '\n'.join(
            p.get('text', '') for p in raw if isinstance(p, dict) and p.get('type') == 'text'
        ) if isinstance(raw, list) else '').strip()
        if (row['role'] == 'user' and not row['display_kind'] and not row['tool_calls']
                and text and not us._runtime_message(text)
                and not re.match(r'^[\Wℹ]*\[[^\]]*\]\s*@\S+\s+Kanban\s+t_', text)
                and not text.startswith(('Canonical user decision.', 'Go\n\nCanonical user decision.'))):
            out.append(row)
    return out


def mark_declared(us, session_id, steps):
    """Stamp re-declarations too: add_step may return an older equal question."""
    lg = us.Ledger()
    token = us.current_publication_turn(lg, session_id)
    try:
        users = user_rows(us, messages(us, session_id))
        boundary = users[-1]['id'] if users else None
    except Exception:
        boundary = None
    ids = {s['id'] for s in steps}
    with lg.edit(lg.root(session_id)) as data:
        for step in data['steps']:
            if step.get('id') in ids and step.get('session') == session_id:
                step['outcome_turn_message_id'] = boundary
                step['outcome_publication_turn'] = token


def retire(us, session_id, kind):
    """Keep all asks on unavailable evidence; ActionStore atomically fences clicks/revisions."""
    if us is None:
        return []
    owner = us.server_owner(session_id)
    if not owner or owner.get('storedSessionId') != session_id:
        return []
    rows = messages(us, session_id)
    users = user_rows(us, rows)
    if not users:
        return []
    latest = users[-1]['id']
    # Persisted calls in the current reply turn count as citations, not just a
    # re-declaration. Include arguments and results; false positives retain asks.
    current = json.dumps([r for r in rows if r['id'] > latest and r['role'] in ('assistant', 'tool')])
    lg, store = us.Ledger(), us.ActionStore()
    token = us.current_publication_turn(lg, session_id)
    reason = f'superseded by later {kind} outcome'
    closed = []
    with lg.edit(lg.root(session_id)) as data:
        for step in data['steps']:
            if (step.get('status') != 'open' or step.get('session') != session_id
                    or step.get('source') != 'session_outcome'):
                continue
            created = step.get('created')
            if type(created) not in (int, float) or not math.isfinite(created):
                continue
            evidence = [r['id'] for r in users if r['timestamp'] > created]
            if (not evidence or step.get('outcome_turn_message_id') == latest
                    or (token and token in (step.get('publication_turn'), step.get('outcome_publication_turn')))
                    or step['id'] in current):
                continue
            request = store.migrate_step(owner, step)
            rid = request['requestId']
            if rid in current or any(a.get('type') == 'kanban' for a in request.get('aliases', [])):
                continue
            try:
                view = store.withdraw(owner, rid, by='agent', reason=reason,
                                      evidence='user message ids: ' + ', '.join(map(str, evidence)),
                                      expected_revision=request['revision'])
            except us.ActionError:
                continue  # recorded/pending button choice or newer revision wins
            if view['state'] != 'withdrawn':
                continue
            step.update(status='resolved', resolution=us.NO_LONGER_NEEDED + ': ' + reason,
                        resolved_by='agent', resolved_at=time.time())
            closed.append({'stepId': step['id'], 'requestId': rid, 'messageIds': evidence})
    return closed
