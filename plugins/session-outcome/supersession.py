"""Suppression-only retirement helper for answered-in-chat asks.

Legacy user-steps JSON ledgers and SQLite action stores are retired; Aurora
session message reads work without plugins/user-steps/chat.py.
"""
import json
import re


def messages(us, session_id):
    try:
        from hermes_cli import aurora_sessions as _as  # type: ignore

        if _as.is_aurora_primary_enabled():
            rows = _as.get_messages(session_id)
            if isinstance(rows, list):
                return rows
    except Exception:
        pass
    return []


def user_rows(us, rows):
    out = []
    runtime_msg = getattr(us, '_runtime_message', None)
    for row in rows:
        raw = row['content']
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            pass
        text = (raw if isinstance(raw, str) else '\n'.join(
            p.get('text', '') for p in raw if isinstance(p, dict) and p.get('type') == 'text'
        ) if isinstance(raw, list) else '').strip()
        if (row['role'] == 'user' and not row.get('display_kind') and not row.get('tool_calls')
                and text and not (callable(runtime_msg) and runtime_msg(text))
                and not re.match(r'^[\Wℹ]*\[[^\]]*\]\s*@\S+\s+Kanban\s+t_', text)
                and not text.startswith(('Canonical user decision.', 'Go\n\nCanonical user decision.'))):
            out.append(row)
    return out


def mark_declared(us, session_id, steps):
    return None


def retire(us, session_id, kind):
    """Legacy user-steps ledger retirement is removed; returns no retired legacy steps."""
    return []
