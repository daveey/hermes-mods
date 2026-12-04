"""Pure projection of canonical status.failures into visible PanelModel stuck rows.

Ensures that whenever Aurora's canonical session status carries unresolved
failures (card:*, subagent:*, process:*, own_turn), the panel body visibly
explains every failure instead of showing an attention header over an empty list.
"""
from __future__ import annotations


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ''


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def extract(status, bundle, same_gateway, *, matches_status_identity):
    """Extract owner-qualified card and non-card failures from a validated status envelope."""
    cards: dict[str, str] = {}
    non_cards: dict[tuple[str, str], str] = {}
    if not status or not isinstance(status.get('failures'), list):
        return {'cards': cards, 'non_cards': []}
    if not matches_status_identity(status, bundle, same_gateway):
        return {'cards': cards, 'non_cards': []}
    for entry in status['failures']:
        if not isinstance(entry, dict):
            continue
        fid = entry.get('id')
        if not isinstance(fid, str) or not fid:
            continue
        fstate = _text(entry.get('state')) or 'failed'
        if fid.startswith('card:') and len(fid) > 5:
            cards[fid[5:]] = fstate
        elif fid.startswith('subagent:') and len(fid) > 9:
            non_cards[('subagent', fid[9:])] = fstate
        elif fid.startswith('process:') and len(fid) > 8:
            non_cards[('process', fid[8:])] = fstate
        elif fid == 'own_turn':
            non_cards[('turn', 'own_turn')] = fstate
        else:
            non_cards[('failure', fid)] = fstate
    return {'cards': cards, 'non_cards': [(k, i, s) for (k, i), s in non_cards.items()]}


def _is_turn_failed_view(v: dict) -> bool:
    if v.get('ask_kind') == 'turn_failed':
        return True
    for field in ('ask_id', 'request_id', 'id'):
        if _text(v.get(field)).startswith('turn_failed:'):
            return True
    return False


def project_missing(
    extracted,
    *,
    status,
    bundle,
    same_gateway,
    sections,
    rows_by_key,
    seen,
    surfaced_cards,
    owned_card,
    matches_owner,
    row_view,
    diagnostic_rows,
    terminal,
):
    """Append visible stuck rows for canonical failures not already surfaced in active sections."""
    failed_cards = extracted['cards']
    non_cards = extracted['non_cards']
    if not failed_cards and not non_cards:
        return
    ident = _obj(status.get('identity')) if isinstance(status, dict) else {}
    gw = ident.get('gateway') or bundle.get('gateway') or ''
    prof = ident.get('profile') or bundle.get('profile') or 'default'

    visible_views = [
        v
        for s in ('needs_you', 'stuck', 'running', 'waiting', 'ready')
        for v in sections.get(s) or []
        if isinstance(v, dict)
    ]

    if failed_cards:
        active_card_ids = {
            str(r.get('id') or '')
            for k, r in rows_by_key.items()
            if k in seen and matches_owner(r, ident, same_gateway)
        }
        # Also skip cards already surfaced as materialized stuck_card/human asks in needs_you/stuck.
        for v in visible_views:
            if matches_owner(v, ident, same_gateway):
                for cid_field in ('card_id', 'id'):
                    val = _text(v.get(cid_field))
                    if val and (cid_field == 'card_id' or v.get('kind') == 'card' or v.get('source') == 'card'):
                        active_card_ids.add(val)
        for cid, fstate in failed_cards.items():
            if cid in surfaced_cards or cid in active_card_ids:
                continue
            probe = {'id': cid, 'gateway': gw, 'profile': prof, 'board': 'default'}
            rec = owned_card(probe, bundle)
            task = _obj(_obj(rec.get('detail')).get('task'))
            if not (matches_owner(rec, ident, same_gateway) and matches_owner(task, ident, same_gateway)):
                rec, task = {}, {}
            task_status = task.get('status') if task.get('status') in terminal else 'done'
            fallback_row = {
                'id': cid,
                'status': task_status,
                'title': task.get('title') or cid,
                'gateway': gw,
                'profile': prof,
                'board': task.get('board') or rec.get('board') or 'default',
            }
            v = row_view(fallback_row)
            v['reason'] = 'unsuccessful_outcome'
            v['completion_outcome'] = fstate
            v['detail'] = f'completed · {fstate}'
            v['details'].append(f'Unresolved completion outcome: {fstate}')
            sections['stuck'].append(v)
            diagnostic_rows[v['key']] = fallback_row

    if non_cards:
        visible_runtime = {
            (v.get('kind'), str(v.get('id') or ''))
            for v in visible_views
            if matches_owner(v, ident, same_gateway)
        }
        has_turn_failed_ask = any(_is_turn_failed_view(v) for v in visible_views)
        subagent_meta = {
            str(r.get('id') or r.get('subagent_id') or r.get('session_id') or ''): r
            for r in (bundle.get('subagents') or [])
            if isinstance(r, dict) and matches_owner(r, ident, same_gateway)
        }
        process_meta = {
            str(r.get('id') or r.get('work_id') or ''): r
            for r in (bundle.get('processes') or [])
            if isinstance(r, dict) and matches_owner(r, ident, same_gateway)
        }
        session_id = ident.get('session_id') or bundle.get('session') or ''
        for kind, fid, fstate in non_cards:
            if (kind, fid) in visible_runtime or (kind == 'turn' and has_turn_failed_ask):
                continue
            if kind == 'subagent':
                src = subagent_meta.get(fid) or {}
                title = _text(src.get('title') or src.get('goal') or src.get('name')) or f'Subagent {fid}'
                detail, note = f'subagent · {fstate}', f'Unresolved subagent failure: {fstate}'
            elif kind == 'process':
                src = process_meta.get(fid) or {}
                title = _text(src.get('title') or src.get('command') or src.get('name')) or f'Background process {fid}'
                detail, note = f'process · {fstate}', f'Unresolved process failure: {fstate}'
            elif kind == 'turn':
                title, detail, note = 'Last turn failed', f'turn · {fstate}', f'Unresolved turn failure: {fstate}'
            else:
                title, detail, note = fid, f'failed · {fstate}', f'Unresolved linked failure: {fstate}'
            row = {'id': fid, 'title': title, 'gateway': gw, 'profile': prof, 'board': 'default'}
            v = row_view(row, kind)
            v['key'] = f'{kind}:{gw}:{prof}:{session_id}:{fid}' if kind == 'turn' else f'{kind}:{v["key"]}'
            v['reason'] = 'unsuccessful_outcome'
            v['completion_outcome'] = fstate
            v['detail'] = detail
            v['details'].append(note)
            sections['stuck'].append(v)
