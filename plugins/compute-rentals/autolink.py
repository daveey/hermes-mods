"""Pure evidence matching for the retired compute rental backfill.

Live ownership is explicit via compute_rentals_attach. Tool-call mentions are
weak evidence and inventory reads do not infer or attach owners.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

MIN_ID_LEN = 6
MIN_LABEL_LEN = 8
# Tools whose arguments mention a machine without using it (editing files,
# notes, searches) are not evidence of renting/operating that machine.
NON_EVIDENCE_TOOLS = frozenset({
    'write_file', 'patch', 'read_file', 'search_files', 'skill_manage', 'skill_view',
    'memory', 'context_notes', 'todo', 'clarify', 'kanban_comment', 'kanban_complete',
    'kanban_create', 'session_search', 'web_search', 'web_extract',
})


def machine_tokens(m: dict) -> list[str]:
    # Any status: evidence ties even a stopped machine (still billing storage)
    # to the session that rented it.
    if m.get('resource_kind') == 'physical_node' or m.get('billing_class') == 'internal_prepaid':
        return []
    tokens = []
    pid = m.get('provider_id') or ''
    if len(pid) >= MIN_ID_LEN:
        tokens.append(pid)
    label = m.get('display_name') or ''
    if len(label) >= MIN_LABEL_LEN and label != pid:
        tokens.append(label)
    ssh = m.get('ssh') or ''
    if ssh:
        tokens.append(ssh)
    return tokens


def _token_re(token: str):
    return re.compile(r'(?<![A-Za-z0-9_\-.])' + re.escape(token) + r'(?![A-Za-z0-9_\-])')


def _call_text(tool_calls_json: str) -> str:
    try:
        calls = json.loads(tool_calls_json)
    except (TypeError, ValueError):
        return ''
    parts = []
    for call in calls if isinstance(calls, list) else []:
        fn = (call or {}).get('function') or {}
        name = str(fn.get('name', ''))
        if name.startswith('compute_rentals_') or name in NON_EVIDENCE_TOOLS:
            continue
        args = fn.get('arguments')
        if isinstance(args, str):
            try:  # unescape JSON-encoded arguments so tokens match literally
                args = json.dumps(json.loads(args), ensure_ascii=False)
            except ValueError:
                pass
        parts.append(str(args))
    return '\n'.join(parts)


def _ro_connect(path, timeout=10):
    """Refuse legacy transcript opens."""
    raise RuntimeError("Compute rental auto-link backfill is retired")


def evidenced_machines(machines, text: str) -> list[str]:
    keys = []
    if not text:
        return keys
    for m in machines:
        if any(_token_re(t).search(text) for t in machine_tokens(m)):
            keys.append(m['key'])
    return keys


def auto_link(service, session_id: str, profile: str, home: Path | None = None) -> list[str]:
    """Refuse historical auto-link without reading evidence or writing bindings."""
    raise RuntimeError("Compute rental auto-link backfill is retired; use compute_rentals_attach for live ownership")
