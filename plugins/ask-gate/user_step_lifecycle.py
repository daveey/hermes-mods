"""Conservative retirement suppression for retired ``::user-step`` directives.

Integration: call preflight with the runtime-owned session_id and complete draft
before any ask is delivered. None means continue ordinary gates, NOT permission.
The legacy user-steps ledger is retired; any ``::user-step`` directive in a draft
is held and stripped rather than delivered.
"""
from __future__ import annotations

import re

_MARKER = re.compile(r"::user-step(?=\{|\s|$)")
# Match the retired directive grammar, without trimming, repairing or interpreting IDs.
_DIRECTIVE = re.compile(
    r'::user-step\{id="([^"{}\n]*)" s="[A-Za-z0-9_.-]*"(?: t="[^"{}]*")?\}')
_ID = re.compile(r"us_[0-9a-f]{6,32}\Z")
_MAX_DRAFT = 256 * 1024
_MAX_IDS = 128


def _hold(retired: bool) -> dict:
    reason = "user_step_retired" if retired else "user_step_unavailable"
    text = ("This exact user step is retired. Do not ask again or recreate it under a new ID."
            if retired else "User-step state could not be reconciled. Use agent-owned recovery, not a new human ask.")
    message = "ask-gate: " + text + " This is not execution authorization and does not satisfy OS authentication."
    return {"action": "block", "reason": reason, "message": message, "retry_message": message}


def preflight(context: dict) -> dict | None:
    """Reject and suppress any ``::user-step`` directive in ``draft``."""
    draft = context.get("draft")
    if not isinstance(draft, str) or not _MARKER.search(draft):
        return None
    if len(draft) > _MAX_DRAFT:
        return _hold(False)
    ids = []
    failed = False
    consumed = 0
    for marker in _MARKER.finditer(draft):
        if marker.start() < consumed:  # a marker inside escaped t is not another directive
            continue
        match = _DIRECTIVE.match(draft, marker.start())
        if match is None:
            failed = True
            continue
        consumed = match.end()
        directive_ids = match[1].split(',')
        if any(not _ID.fullmatch(step_id) for step_id in directive_ids):
            failed = True
            continue  # Never salvage a valid prefix from an invalid ID list.
        for step_id in directive_ids:
            if step_id not in ids:
                ids.append(step_id)
        if len(ids) > _MAX_IDS:
            return _hold(False)
    if not ids or failed:
        return _hold(False)
    return _hold(True)
