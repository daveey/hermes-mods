"""Legacy and Aurora decision-card presentation and bound options."""
from __future__ import annotations

from _panel_model_cards import (
    _aliases,
)
from _panel_model_common import (
    _brief,
    clean,
    flat,
    json,
    obj,
    parse_brief,
    re,
    row_view,
    text,
)


def _is_aurora_ask(row, request):
    return (
        obj(request).get('target') == 'aurora'
        or obj(request).get('source') == 'aurora'
        or obj(row).get('source') == 'aurora'
    )


def _legacy_ask(row, request=None):
    request = request or {}
    hr = obj(row.get('human_request'))
    step = text(obj(row.get('wait')).get('owner_step'))
    if not hr and not request and step:
        # Compatibility attention for a hidden physical wait, not a new consent request.
        # Pure/keyed by the card: no request is posted again on each probe tick.
        hr = {'action': step, 'why_human': 'Only you can: confirm device access or correct this wait.',
              'scope': 'The card was scheduled on device availability without a visible owner step.'}
    scope = obj(request.get('scope'))
    if not hr:
        markdown = text(scope.get('markdown'))
        why = re.search(r'(?:^|\n)(Tried:[\s\S]*?)(?=\n\s*\n|\n\s*Situation:|$)', markdown, re.I)
        hr = {'action': request.get('title'), 'scope': markdown, 'choices': request.get('choices') or [],
              'why_human': why[1] if why else ''}
    # Canonical choices control ordering/IDs; descriptions remain joined by their OWN letters.
    if request.get('choices'):
        hr = {**hr, 'choices': request['choices']}
    parsed = parse_brief(hr)
    out = row_view(row, 'card' if row.get('id') else 'question')
    if not row.get('id'):
        out['key'] = 'question:' + ':'.join(str(obj(request.get('owner')).get(k) or '') for k in ('gatewayId', 'profile', 'storedSessionId')) + ':' + str(request.get('requestId') or '')
    action = text(hr.get('action'))
    title = re.split(r'\b(?:unblock|yes)\s*(?:\([^)]*\))?\s*=', action, maxsplit=1, flags=re.I)[0].strip()
    out.update(source='card' if row.get('id') else 'question', id=row.get('id') or request.get('requestId'),
               title=clean(title or request.get('title')) or 'The exact step isn’t shown here.',
               situation=parsed['situation'], only_you=parsed['only_you'], options=[],
               details=[s for s in (parsed.get('tried'), text(hr.get('evidence')), text(hr.get('scope'))) if s])
    choices = request.get('choices') or hr.get('choices') or []
    for i, option in enumerate(parsed['options']):
        choice = choices[i] if i < len(choices) else {}
        recommended = option['letter'] == parsed['recommend_letter']
        out['options'].append({**option, 'recommended': recommended,
                               'reason': parsed['reason'] if recommended else '',
                               'choice_id': choice.get('id') if request else None})
    if request.get('state') == 'needs_context':
        # An approval asked without a written plan offers only "Request changes" (a text reply), and
        # nothing can be approved. Drawing that lone revise choice as "A · Request changes / Choose A" under an
        # "Approve ..." title read as a one-button approve/reject card. Show no choices and say what is missing.
        out['options'] = []
        parsed = {**parsed, 'recommend_letter': '', 'reason': ''}
        out['situation'] = ('The agent asked for your approval but posted no plan, so there is nothing to approve '
                            'yet. Ask it for the plan in the chat, or ignore this if the work no longer needs it.')
    out['recommend_letter'], out['reason'] = parsed['recommend_letter'], parsed['reason']
    out['request_id'] = request.get('requestId')
    out['request_revision'] = request.get('revision')
    if request:
        # The Desktop no longer renders a second full request. Preserve every
        # consent boundary in the single model, including card-backed requests
        # whose human_request.scope differs from the canonical plan.
        full_scope = text(scope.get('markdown'))
        if full_scope and full_scope not in out['details']:
            out['details'].append(full_scope)
        for limit in request.get('limits') or []:
            limit = obj(limit)
            flag = limit.get('permissionRequired')
            out['details'].append('Limit: ' + text(limit.get('key')) + ': ' + str(limit.get('value', '')) + (
                ' · permission: granted if you approve' if flag is True else
                ' · permissionRequired: ' + json.dumps(flag, ensure_ascii=False)))
        for exclusion in request.get('exclusions') or []:
            out['details'].append('Not included: ' + text(exclusion))
        for effect, outcome in obj(request.get('outcomes')).items():
            if text(outcome):
                out['details'].append(str(effect) + ': ' + text(outcome))
        for choice in choices:
            if text(obj(choice).get('explain')):
                out['details'].append(text(choice.get('label')) + ': ' + text(choice.get('explain')))
        out['gateway'] = obj(request.get('owner')).get('gatewayId') or out['gateway']
        out['actions'].append({'kind': 'decide', 'label': 'Answer', 'request_id': request['requestId'],
                               'revision': request.get('revision'), 'owner': request.get('owner'),
                               'admission': {'state': request.get('state'), 'resolved': bool(request.get('resolution')),
                                             'scope_complete': scope.get('complete') is True and bool(full_scope.strip()),
                                             'choices': [{k: obj(c).get(k) for k in ('id', 'effect', 'label')} for c in choices]}})
    return out


def ask(row, request=None):
    # Keep the shared core/SQLite presentation contract unchanged. The new
    # brief schema and direct Aurora decide binding apply only to Aurora asks.
    if not _is_aurora_ask(row, request):
        return _legacy_ask(row, request)
    request = request or {}
    row_hr = obj(row.get('human_request'))
    hr = dict(row_hr)
    stale_hr_scope = text(row_hr.get('scope'))
    step = text(obj(row.get('wait')).get('owner_step'))
    if not hr and not request and step:
        # Compatibility attention for a hidden physical wait, not a new consent request.
        # Pure/keyed by the card: no request is posted again on each probe tick.
        hr = {'action': step, 'why_human': 'Only you can: confirm device access or correct this wait.',
              'scope': 'The card was scheduled on device availability without a visible owner step.'}
    if not hr and not request and (row.get('blocking_question') or row.get('blocking_choices') or row.get('title')):
        hr = {'action': text(row.get('title') or row.get('blocking_question')),
              'scope': text(row.get('blocking_question') or row.get('last_error') or row.get('title')),
              'choices': row.get('blocking_choices') or [],
              'why_human': ''}
    scope = obj(request.get('scope'))
    if request:
        # Explicit Aurora CP request fields always take precedence over stale row.human_request.
        for k in (
            'ask_kind',
            'title',
            'question',
            'situation',
            'tried',
            'why_human',
            'if_skipped',
            'unblock_effect',
            'archive_effect',
            'recommended_choice_id',
            'recommendation_reason',
        ):
            val = request.get(k)
            if isinstance(val, str) and val.strip():
                hr[k] = val.strip()
        if isinstance(request.get('context'), dict) and request['context']:
            base_ctx = hr.get('context') if isinstance(hr.get('context'), dict) else {}
            hr['context'] = {**base_ctx, **request['context']}
    has_v1_struct = _brief._has_v1_structural(
        request if isinstance(request, dict) else {},
        hr if isinstance(hr, dict) else {},
        [c for c in (request.get('choices') or hr.get('choices') or []) if isinstance(c, dict)],
    )
    if request:
        markdown = text(scope.get('markdown') or request.get('question'))
        req_action = text(request.get('title') or request.get('question')).strip()
        if req_action:
            hr['action'] = req_action
        if markdown:
            hr['scope'] = markdown
        if not text(hr.get('why_human')).strip() and not has_v1_struct and markdown:
            why = re.search(r'(?:^|\n)(Tried:[\s\S]*?)(?=\n\s*\n|\n\s*Situation:|$)', markdown, re.I)
            if why:
                hr['why_human'] = why[1]
    # Canonical choices control ordering/IDs; descriptions remain joined by their OWN letters.
    if request.get('choices'):
        hr = {**hr, 'choices': request['choices']}
    elif row.get('blocking_choices') and not hr.get('choices'):
        hr = {**hr, 'choices': row['blocking_choices']}
    aurora_card_id = row.get('id') or request.get('card_id')
    is_card = bool(aurora_card_id)
    out = row_view(row, 'card' if is_card else 'question')
    if not row.get('id'):
        if aurora_card_id:
            own = obj(request.get('owner'))
            board = next((a.get('board') for a in _aliases(request) if a.get('board')), None) or 'default'
            out['key'] = 'card:' + ':'.join(str(x or '') for x in (own.get('gatewayId') or 'aurora', own.get('profile') or 'default', board, aurora_card_id))
            out['status'] = 'blocked'
            out['board'] = board
            out['profile'] = own.get('profile') or 'default'
            out['gateway'] = own.get('gatewayId') or 'aurora'
            if not any(a.get('kind') == 'open_card' for a in out['actions']):
                out['actions'].append({'kind': 'open_card', 'label': 'Open card', 'target': {
                    'id': aurora_card_id, 'gateway': out['gateway'], 'profile': out['profile'], 'board': board}})
        else:
            out['key'] = 'question:' + ':'.join(str(obj(request.get('owner')).get(k) or '') for k in ('gatewayId', 'profile', 'storedSessionId')) + ':' + str(request.get('requestId') or request.get('ask_id') or '')
    action = text(hr.get('action'))
    explicit_req_title = (
        clean(text(request.get('explicit_title')))
        if 'explicit_title' in request
        else (
            clean(text(request.get('title')))
            if clean(text(request.get('title'))) and flat(text(request.get('title'))) != flat(text(row.get('title')))
            else ''
        )
    )
    raw_req_question = text(request.get('question')).strip()
    clean_req_question = clean(raw_req_question)
    if has_v1_struct:
        title = text(explicit_req_title or request.get('title') or row_hr.get('title') or action or request.get('question')).strip()
    else:
        title = re.split(r'\b(?:unblock|yes)\s*(?:\([^)]*\))?\s*=', action, maxsplit=1, flags=re.I)[0].strip()
    if (
        is_card
        and not explicit_req_title
        and clean_req_question
        and '\n' not in raw_req_question
        and len(clean_req_question) <= 100
        and flat(clean_req_question).lower() != flat(title).lower()
    ):
        title = clean_req_question
    resolved_title = clean(title or request.get('title') or request.get('question')) or 'The exact step isn’t shown here.'
    # Pass choices via synthetic request shim when card-only Aurora row has blocking_choices
    # so brief.project_brief preserves real choice_ids on the projected options.
    brief_req = request if request else ({'choices': hr.get('choices') or []} if hr.get('choices') else {})
    projected = _brief.project_brief(brief_req, hr, title=resolved_title)

    situation = projected['situation']
    if raw_req_question and flat(clean_req_question).lower() != flat(resolved_title).lower():
        if has_v1_struct:
            q_prompt = _brief._flat(clean_req_question)
        else:
            q_prompt = _brief.synthesize_situation(
                raw_req_question,
                title=resolved_title,
                strip_questions=bool(projected.get('questions')),
            )
        if q_prompt and flat(q_prompt).lower() != flat(resolved_title).lower():
            if not situation:
                situation = q_prompt
            elif flat(q_prompt).lower() not in flat(situation).lower():
                situation = f'{q_prompt} — {situation}'

    tried = projected['tried']
    details: list[str] = []
    row_card_title = clean(text(row.get('title')))
    if is_card and row_card_title and flat(row_card_title).lower() != flat(resolved_title).lower():
        details.append(f'Card: {row_card_title}')
    if tried and (has_v1_struct or len(tried) > 160):
        details.append(f'Tried: {tried}' if has_v1_struct and not tried.lower().startswith('tried:') else tried)
    if projected.get('unblock_effect'):
        details.append(f"Unblock: {projected['unblock_effect']}")
    if projected.get('archive_effect'):
        details.append(f"Archive: {projected['archive_effect']}")
    evidence = text(hr.get('evidence'))
    if evidence:
        details.append(evidence)
    hr_scope = text(hr.get('scope'))
    if hr_scope and flat(hr_scope) != flat(situation) and flat(hr_scope) != flat(resolved_title):
        details.append(hr_scope)
    if (
        stale_hr_scope
        and stale_hr_scope not in details
        and flat(stale_hr_scope) != flat(hr_scope)
        and flat(stale_hr_scope) != flat(situation)
        and flat(stale_hr_scope) != flat(resolved_title)
    ):
        details.append(stale_hr_scope)

    choices = request.get('choices') or hr.get('choices') or []
    choices_by_id = {str(obj(c).get('id') or ''): obj(c) for c in choices if obj(c).get('id')}
    raw_options = [*projected['options'], *([projected['legacy_free_text_option']] if projected.get('legacy_free_text_option') else [])]
    enriched_options = []
    for opt in raw_options:
        entry = dict(opt)
        cid = str(entry.get('choice_id') or '')
        c_meta = choices_by_id.get(cid, {})
        c_action = entry.get('choice_action') or c_meta.get('choice_action') or c_meta.get('action')
        if c_action:
            entry['choice_action'] = c_action
        c_cost = entry.get('cost_estimate') or c_meta.get('cost_estimate')
        if c_cost:
            entry['cost_estimate'] = c_cost
        enriched_options.append(entry)

    synthesized_card_choices = False
    if (
        is_card
        and request.get('state') != 'needs_context'
        and request.get('kind') != 'input'
        and (
            not enriched_options
            or (
                len(enriched_options) == 1
                and _brief.is_free_text_choice({'id': enriched_options[0].get('choice_id'), 'label': enriched_options[0].get('name')})
            )
        )
    ):
        unblock_detail = projected.get('unblock_effect') or 'Unblocks and releases this card to continue'
        archive_detail = projected.get('archive_effect') or 'Archives this card without running again'
        enriched_options = [
            {
                'letter': 'A',
                'name': 'Done · Continue card',
                'detail': unblock_detail,
                'consequence': unblock_detail,
                'recommended': True,
                'reason': '',
                'choice_id': '__aurora_release__',
                'choice_action': 'release',
            },
            {
                'letter': 'B',
                'name': 'Skip · Archive card',
                'detail': archive_detail,
                'consequence': archive_detail,
                'recommended': False,
                'reason': '',
                'choice_id': '__aurora_archive__',
                'choice_action': 'archive',
            },
        ]
        if not projected.get('recommend_letter'):
            projected = {**projected, 'recommend_letter': 'A'}
        synthesized_card_choices = True

    brief_gaps = [text(g).strip() for g in (request.get('brief_gaps') or []) if isinstance(g, str) and text(g).strip()]
    out.update(
        source='card' if is_card else 'question',
        id=aurora_card_id or request.get('requestId') or request.get('ask_id'),
        title=resolved_title,
        ask_kind=projected['ask_kind'],
        situation=situation,
        only_you=projected['only_you'],
        why_you=projected['why_you'],
        tried=tried,
        if_skipped=projected['if_skipped'],
        questions=projected['questions'],
        allow_free_text=projected['allow_free_text'],
        free_text_choice_id=projected['free_text_choice_id'],
        free_text_label=projected['free_text_label'],
        brief_gaps=brief_gaps,
        needs_context=request.get('state') == 'needs_context',
        # Legacy desktop compatibility: keep the free-text choice as the trailing option (see brief.py).
        options=enriched_options,
        details=details,
    )
    if has_v1_struct:
        for extra_key in ('unblock_effect', 'archive_effect', 'recommended_choice_id', 'context'):
            if projected.get(extra_key):
                out[extra_key] = projected[extra_key]
    wsid = text(
        projected.get('worker_session_id')
        or request.get('worker_session_id')
        or obj(request.get('context')).get('worker_session_id')
        or hr.get('worker_session_id')
        or row.get('worker_session_id')
    ).strip()
    if wsid:
        out['worker_session_id'] = wsid
        for ws_key in ('wip_branch', 'wip_commit_sha', 'repo_url'):
            ws_val = text(
                projected.get(ws_key)
                or obj(request.get('context')).get(ws_key)
                or hr.get(ws_key)
                or obj(row.get('metadata')).get(ws_key)
            ).strip()
            if ws_val:
                out[ws_key] = ws_val
    if request.get('state') == 'needs_context':
        # Incomplete ask (plan-less approval, or hollow/contextless card or chat ask): hide misleading
        # fallback buttons (e.g. lone "Request changes" or generic Unblock/Archive when the text asks A/B/C)
        # and explain clearly what is missing.
        out['options'] = []
        projected = {**projected, 'recommend_letter': '', 'reason': ''}
        if request.get('kind') == 'approval' and not brief_gaps:
            out['situation'] = ('The agent asked for your approval but posted no plan, so there is nothing to approve '
                                'yet. Ask it for the plan in the chat, or ignore this if the work no longer needs it.')
        elif 'mismatched_fallback_choices' in brief_gaps or 'hollow_meta_reference' in brief_gaps:
            out['situation'] = ('This ask is missing its inline context and options (it points elsewhere instead of '
                                'stating the situation, options, and recommendation). Ask the agent to restate the '
                                'decision clearly in chat, or open the card details.')
        else:
            out['situation'] = ('This ask is missing the context or choices needed to answer from the panel. '
                                'Ask the agent to restate the question and options in chat, or dismiss it if no longer needed.')
    out['recommend_letter'], out['reason'] = projected['recommend_letter'], projected['reason']

    raw_ask_id = request.get('ask_id')
    if raw_ask_id is None and request.get('requestId') and not str(request.get('requestId')).startswith('card:'):
        raw_ask_id = request.get('requestId')
    aurora_session_id = (
        request.get('session_id')
        or obj(request.get('owner')).get('storedSessionId')
        or row.get('owning_session_id')
        or row.get('session')
        or ''
    )
    req_id = request.get('requestId') or raw_ask_id or (f'card:{aurora_card_id}' if aurora_card_id else None)
    req_rev = request.get('revision') if isinstance(request.get('revision'), int) and not isinstance(request.get('revision'), bool) else 1
    out['request_id'] = req_id
    out['request_revision'] = req_rev
    out['ask_id'] = raw_ask_id
    out['card_id'] = aurora_card_id
    out['session_id'] = aurora_session_id or None

    full_scope = text(scope.get('markdown') or request.get('question') or row.get('blocking_question'))
    if (full_scope and full_scope not in out['details']
            and flat(full_scope) != flat(out['situation'])
            and flat(full_scope) != flat(resolved_title)):
        out['details'].append(full_scope)
    for limit in request.get('limits') or []:
        limit = obj(limit)
        flag = limit.get('permissionRequired')
        out['details'].append('Limit: ' + text(limit.get('key')) + ': ' + str(limit.get('value', '')) + (
            ' · permission: granted if you approve' if flag is True else
            ' · permissionRequired: ' + json.dumps(flag, ensure_ascii=False)))
    for exclusion in request.get('exclusions') or []:
        out['details'].append('Not included: ' + text(exclusion))
    for effect, outcome in obj(request.get('outcomes')).items():
        if text(outcome):
            out['details'].append(str(effect) + ': ' + text(outcome))
    for choice in choices:
        if text(obj(choice).get('explain')):
            out['details'].append(text(obj(choice).get('label')) + ': ' + text(obj(choice).get('explain')))

    owner = obj(request.get('owner')) or {
        'gatewayId': row.get('gateway') or out.get('gateway') or 'aurora',
        'profile': row.get('profile') or out.get('profile') or 'default',
        'storedSessionId': aurora_session_id,
    }
    out['gateway'] = owner.get('gatewayId') or out['gateway']
    effective_choices = list(choices)
    if synthesized_card_choices:
        effective_choices = [
            {
                'id': '__aurora_release__',
                'label': 'Done · Continue card',
                'effect': 'approve',
                'action': 'release',
                'choice_action': 'release',
            },
            {
                'id': '__aurora_archive__',
                'label': 'Skip · Archive card',
                'effect': 'decline',
                'action': 'archive',
                'choice_action': 'archive',
            },
        ]
    action_choices = [
        {k: obj(c).get(k) for k in ('id', 'effect', 'label', 'action', 'choice_action') if obj(c).get(k) is not None}
        for c in effective_choices
    ]
    can_withdraw = (
        bool(raw_ask_id)
        and (request.get('state') or 'open') in ('open', 'needs_context')
        and not request.get('resolution')
        and not any(isinstance(a, dict) and a.get('type') == 'kanban' for a in (request.get('aliases') or []))
    )
    if wsid and aurora_card_id and not any(a.get('kind') == 'open_working_session' for a in out['actions']):
        ws_target = {
            'id': aurora_card_id,
            'session': wsid,
            'gateway': row.get('gateway') or out.get('gateway') or '',
            'profile': row.get('profile') or out.get('profile') or 'default',
        }
        if out.get('wip_branch'):
            ws_target['wip_branch'] = out['wip_branch']
        out['actions'].append({
            'kind': 'open_working_session',
            'label': 'Open working session',
            'target': ws_target,
        })
    if can_withdraw:
        out['actions'].append({
            'kind': 'withdraw',
            'label': 'Not needed',
            'target': 'aurora',
            'ask_id': raw_ask_id,
            'card_id': aurora_card_id,
            'session_id': aurora_session_id or None,
            'request_id': req_id,
            'revision': req_rev,
            'owner': owner,
        })
    out['actions'].append({
        'kind': 'decide',
        'label': 'Answer',
        'target': 'aurora',
        'ask_id': raw_ask_id,
        'card_id': aurora_card_id,
        'session_id': aurora_session_id or None,
        'choices': action_choices,
        'request_id': req_id,
        'revision': req_rev,
        'owner': owner,
        'source_owner': True,
        'admission': {
            'state': request.get('state') or 'open',
            'resolved': bool(request.get('resolution')),
            'scope_complete': True if (not request or scope.get('complete') is not False) else False,
            'choices': [{k: obj(c).get(k) for k in ('id', 'effect', 'label')} for c in effective_choices],
        },
    })
    return out


def overdue_request(request):
    """An overdue-triage card (no human ask), not a person's question."""
    return obj(obj(request).get('presentation')).get('kind') == 'kanban-overdue'


def overdue_card(row, request):
    """The red Stuck card for overdue triage: same bound choices as an ask, never a Needs-you row."""
    out = ask(row, request)
    info = obj(obj(request.get('presentation')).get('overdue'))
    out.update(kind='overdue', reason='triage-overdue', attention='triage_overdue',
               detail='overdue triage · needs a decision: release, archive or keep parked')
    if not row.get('id'):
        ref = next(iter(_aliases(request)), {})
        if ref.get('id'):
            out.update(id=ref['id'], source='card')
    if text(info.get('holder')):
        out['details'].insert(0, 'Parked by ' + text(info['holder']))
    target = next(iter(_aliases(request)), {})
    if target.get('id') and not any(a.get('kind') == 'open_card' for a in out['actions']):
        # The card is a link, never an id to type.
        out['actions'].insert(0, {'kind': 'open_card', 'label': 'Open card', 'target': {
            'id': target['id'], 'gateway': target.get('gatewayId'), 'profile': target.get('profile'),
            'board': target.get('board') or 'default'}})
    return out


