"""SessionState's mutation door delegates to the existing fenced decision/outbox."""
import json


def answer(load, request, *, store, producer, owner_for, hint_delivery):
    """No caller-supplied owner, card alias or display label is write authority."""
    core = load('core')
    own = request.get('request_owner')
    if not isinstance(own, dict) or not isinstance(own.get('storedSessionId'), str):
        raise core.ActionError('Exact request owner is required', 422)
    if owner_for(own['storedSessionId']) != own:
        raise core.ActionError('Request owner does not match serving profile', 403)
    revision, choice, idem = (request.get(k) for k in ('request_revision', 'choice_id', 'idempotency_key'))
    if type(revision) is not int or revision < 1 or not isinstance(choice, str) or not choice:
        raise core.ActionError('Exact request revision and choice are required', 422)
    if not isinstance(idem, str) or not idem or len(idem) > 255:
        raise core.ActionError('A stable idempotency key is required', 422)
    rid = request.get('request_id')
    if not isinstance(rid, str) or not rid:
        raise core.ActionError('Request id is required', 422)
    binding = producer.binding(own, rid)
    if binding is None:
        raise core.ActionError('Exact server card projection binding required', 409)
    remote = json.loads(binding['snapshot']).get('remote')
    target = (remote or {}).get('target') or {}
    card = ('/'.join(target[k] for k in ('ownerGateway', 'ownerProfile', 'board', 'task'))
            if remote else binding['board'] + '/' + binding['task'])
    if request.get('card') != card:
        raise core.ActionError('Exact server card projection binding required', 409)
    frozen = json.loads(binding['request'])
    if frozen['owner'] != own or frozen['revision'] != revision:
        raise core.ActionError('Stale request binding', 409)
    selected = next((c for c in frozen['choices'] if c['id'] == choice), None)
    if selected is None:
        raise core.ActionError('Unknown bound choice', 422)
    payload = dict(requestId=rid, expectedRevision=revision, choiceId=choice, idempotencyKey=idem)
    if selected['effect'] == 'answer':
        payload['revisionText'] = selected['label']
    elif selected['effect'] == 'revise':
        payload['revisionText'] = request.get('text')

    # ActionStore checks replay identity before this precondition, and the card
    # receiver rechecks its immutable projection inside the actual board write.
    # A retry after delivery must recover the same operation, not decide again.
    def precondition():
        request['_precondition']()
    with core.defer_controls_refresh():
        recorded = store.decide(own, payload, precondition=precondition,
            provenance=dict(type='session_state', version=1, card=request['card'], episode=request['episode']))
        hint_delivery()
    op = recorded['operation']
    return dict(ok=True, operation=op, request=recorded.get('request'),
                delivery='committed' if op['dispatchState'] == 'delivered' else 'pending',
                label=selected['label'])
