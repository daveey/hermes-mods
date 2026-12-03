"""Display-only fallback for canonical human controls absent from the request mirror."""

_NON_ASK_INPUT_ERROR_PREFIXES = (
    'rentals unavailable',
    'subagent_session_activity unavailable',
    'process_session_activity unavailable',
    'subagent title unavailable',
    'subagent inventory ',
    'process inventory ',
    'rental inventory ',
)


def project(status, bundle, requests, *, now, matches_status_identity=None):
    if not status or status.get('kind') != 'decision':
        return []
    if status['coverage']['state'] != 'complete' or 'human_ask' not in status['presentation']['reason_codes']:
        return []
    identity = status['identity']
    # A failed/stale capture or another chat's envelope cannot supply current attention.
    has_ask_input_error = any(
        not str(e).startswith(_NON_ASK_INPUT_ERROR_PREFIXES)
        for e in (bundle.get('input_errors') or ())
    )
    if has_ask_input_error or bundle.get('stale') or bundle.get('partial_source_unknown'):
        return []
    stamp = bundle.get('computed_at')
    if type(stamp) not in (int, float) or not 0 <= now - stamp <= 60:
        return []
    gateways = {bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])} - {None, ''}
    if matches_status_identity is not None:
        if not matches_status_identity(status, bundle, gateways):
            return []
    else:
        if bundle.get('session') and bundle['session'] != identity['session_id']:
            return []
        if bundle.get('profile') and bundle['profile'] != identity['profile']:
            return []
        if gateways and identity['gateway'] not in gateways:
            return []
    items = status.get('items')
    if not isinstance(items, list):
        return []
    rows, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or item.get('card_id'):
            # Card asks already project through owner-qualified task hydration.
            continue
        ident, question = item.get('id'), item.get('question')
        if not isinstance(ident, str) or not ident or not isinstance(question, str) or not question.strip():
            continue
        if item.get('state') not in ('open', 'needs_context') or ident in seen:
            continue
        seen.add(ident)
        ref = item.get('request_ref')
        matched = False
        for request in requests:
            owner = request.get('owner') or {}
            exact_ref = {'request_id': request.get('requestId'), **owner}
            if isinstance(ref, dict) and ref == exact_ref:
                matched = True
                break
            # Older ledgers lack a request_ref. Only same-owner user-step aliases
            # can retire/deduplicate them; titles and choice labels are not identity.
            if not ref and owner.get('storedSessionId') == identity['session_id'] and owner.get('profile') == identity['profile']:
                own_gateways = gateways | {identity['gateway']}
                if owner.get('gatewayId') in own_gateways and any(
                    a.get('type') == 'user_step' and a.get('id') == ident
                    and a.get('gatewayId') == owner.get('gatewayId') and a.get('profile') == owner.get('profile')
                    for a in request.get('aliases') or [] if isinstance(a, dict)
                ):
                    matched = True
                    break
        if matched:
            # Applies to answered/withdrawn requests too. A stale control must not
            # revive the human ask after responsibility transferred to the agent.
            continue
        choices = item.get('choices')
        choices = choices if isinstance(choices, list) else []
        options = [{'letter': str(i + 1), 'name': choice['label'], 'detail': '',
                    'recommended': False, 'reason': '', 'choice_id': None}
                   for i, choice in enumerate(choices) if isinstance(choice, dict)
                   and isinstance(choice.get('label'), str) and choice['label'].strip()]
        rows.append({'kind': 'control', 'source': 'control', 'id': ident,
                     'key': 'control:' + ':'.join([identity['gateway'], identity['profile'], identity['session_id'], ident]),
                     'gateway': identity['gateway'], 'profile': identity['profile'], 'board': None,
                     'title': question, 'detail': 'Answer unavailable until the exact owner ask is mirrored.',
                     'details': [], 'situation': '', 'only_you': '', 'options': options,
                     'recommend_letter': '', 'reason': '', 'actions': [],
                     'request_id': None, 'request_revision': None})
    return rows
