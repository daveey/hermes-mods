# Feed, decision, and lane HTTP routes.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
class ChangesBody(BaseModel):
    subscriber: Optional[str] = Field(default=None, max_length=128)
    visible_session: Optional[str] = Field(default=None, max_length=256)
    sessions: list[str] = Field(default_factory=list, max_length=200)
    since: int = 0
    epoch: Optional[str] = None
    # Body negotiation survives Desktop's IPC bridge, unlike renderer headers.
    # Old clients omit it; old servers ignore it. Never alter the JSON model.
    response_encoding: Optional[str] = Field(default=None, max_length=16)


router = APIRouter()
_WIRE_PREFIX = json.dumps({'feed': FEED_ID, 'profile': LAUNCH_PROFILE},
                          ensure_ascii=False, separators=(',', ':')).encode()[:-1] + b','


@_producer_entry
def start_publication() -> bool:
    """Start (or resume) the process's feed on its own thread; True when a start was launched. Disk restore and the
    feed lifecycle locks never run on an interactive request. One start in flight per process."""
    running = _LOADER.__dict__.get('starting')
    if running is not None and running.is_alive():
        return False
    t = threading.Thread(target=feed, name='session-panel-start', daemon=True)
    _LOADER.starting = t
    t.start()
    return True


def _serves_desktop(name: str = __name__, role: str = FEED_ROLE) -> bool:
    """True only for a mounted API in a backend serving web/Desktop requests.

    Gateway backends also mount the plugin router (and serve the Orchestration
    Console), even before a Desktop has subscribed to /changes. Core's app uses
    a lifespan, so router startup hooks never fire; import is the owner startup
    boundary. start_publication() still refuses legacy startup in external mode.
    """
    return name.startswith('hermes_dashboard_plugin_') and role.split('-', 1)[0] in ('serve', 'dashboard', 'gateway')


if not _HANDOFF_PREPARING and _serves_desktop():
    # The producer runs before the first click: a restarted backend restores its saved bundles and recomputes them
    # while Desktops reconnect, instead of starting on (and making wait) the first request.
    start_publication()


def _gzip_changes(wire):
    # Electron's existing gunzip decoder has a 16 MiB expansion limit. A POST
    # cannot retry as identity after receipt, so fall back before compressing.
    if not 16 * 1024 <= len(wire) <= 16 * 1024 * 1024:
        return None
    encoded = gzip.compress(wire, compresslevel=1, mtime=0)
    return encoded if len(encoded) < len(wire) else None


async def _changes_response(wire, encoding, request):
    if encoding == 'gzip' and 16 * 1024 <= len(wire) <= 16 * 1024 * 1024:
        try:
            # Optional CPU work: never block the event loop or wait behind a
            # busy feed lane. Saturation retains the existing identity answer.
            encoded = await _on_lane('feed', _gzip_changes, wire, request=request, deadline=.05)
        except HTTPException as error:
            if error.status_code != 503:
                raise
            encoded = None
        if encoded is not None:
            return Response(encoded, media_type='application/json', headers={'Content-Encoding': 'gzip'})
    return Response(wire, media_type='application/json')


@router.post('/changes')
async def changes(body: ChangesBody, request: Request):
    profile = _request_profile()
    if profile != LAUNCH_PROFILE:
        return {'feed': FEED_ID, 'profile': profile, 'profile_unsupported': True}
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None or not hasattr(f, 'changes_bytes'):
        # Not running in this process yet (a host process that did not start it at import): start it off this
        # request and say so. Never compute here. A stopped feed (plugin unload) keeps answering with what it
        # holds; register() resumes it.
        start_publication()
        return Response(b'{"detail":"Session panel starting"}', status_code=503,
                        media_type='application/json', headers={'Retry-After': '1'})
    wire = f.changes_bytes(body.sessions, since=body.since, epoch=body.epoch,
                           subscriber=body.subscriber, visible_session=body.visible_session)
    return await _changes_response(_WIRE_PREFIX + wire[1:], body.response_encoding, request)


@router.get('/status')
def status():
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None:
        return {'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'running': False}
    return json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'running': not f.stopped.is_set(), **f.status()})


class DecisionRefreshBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)


@router.post('/decision-refresh')
async def decision_refresh(body: DecisionRefreshBody):
    # Server reads canonical state; the caller cannot submit a model or receipt
    # as presentation authority. Never join the background sweep or feed lane.
    from fastapi import HTTPException
    if _request_profile() != LAUNCH_PROFILE:
        raise HTTPException(409, 'Panel profile unavailable')
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None or f.stopped.is_set():
        raise HTTPException(503, 'Session panel starting')
    def read():
        readers = CoreReaders()
        try:
            result = f.refresh_decision(body.session, readers=readers)
            b = result['bundle']
            # Decision repaint must not enqueue megabytes of historical raw card
            # details on the same Desktop tunnel as the next interactive click.
            projected = f.decision_projection(b)
            if isinstance(projected.get('model'), dict):
                fresh = f._bundle_fresh(body.session, f.clock())
                projected = {**projected, 'model': {**projected['model'],
                    'freshness': {'trusted': bool(fresh), 'computed_at': b['computed_at'],
                                  'ttl_s': f.full_every_s}}}
            result['bundle'] = projected
            return json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, **result})
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            getattr(readers, 'retire', readers.release)()
    return await _on_decision(read)


class DecideBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)
    askId: Optional[str] = Field(default=None, max_length=256)
    ask_id: Optional[str] = Field(default=None, max_length=256)
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    choiceId: Optional[str] = Field(default=None, max_length=256)
    choice_id: Optional[str] = Field(default=None, max_length=256)
    choiceAction: Optional[str] = Field(default=None, max_length=64)
    choice_action: Optional[str] = Field(default=None, max_length=64)
    answerText: Optional[str] = Field(default=None, max_length=16384)
    answer_text: Optional[str] = Field(default=None, max_length=16384)
    revisionText: Optional[str] = Field(default=None, max_length=16384)
    revision_text: Optional[str] = Field(default=None, max_length=16384)
    idempotencyKey: Optional[str] = Field(default=None, max_length=256)
    idempotency_key: Optional[str] = Field(default=None, max_length=256)


class WithdrawBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)
    askId: Optional[str] = Field(default=None, max_length=256)
    ask_id: Optional[str] = Field(default=None, max_length=256)


class CardActionBody(BaseModel):
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    action: str = Field(min_length=1, max_length=32)
    session: Optional[str] = Field(default=None, max_length=512)
    note: Optional[str] = Field(default=None, max_length=4096)


class LaneControlBody(BaseModel):
    lane: str = Field(min_length=1, max_length=256)
    action: str = Field(pattern='^(pause|resume)$')
    expected_epoch: int = Field(ge=0, strict=True)
    reason: str = Field(default='', max_length=4096)


class SteerCardBody(BaseModel):
    card_id: str = Field(min_length=1, max_length=256, strict=True)
    text: str = Field(min_length=1, max_length=16384, strict=True)
    actor: str = Field(default='human:desktop', min_length=1, max_length=256, strict=True)


class DirectiveBody(BaseModel):
    card_id: str = Field(min_length=1, max_length=256)
    body: str = Field(min_length=1, max_length=16384)
    session: Optional[str] = Field(default=None, max_length=512)


def _cp_http_error(exc):
    code = exc.status if exc.status is not None and 400 <= exc.status < 500 else 502
    detail = exc.detail
    if isinstance(detail, dict) and isinstance(detail.get('detail'), dict):
        detail = detail['detail']
    if isinstance(detail, dict) and detail.get('error') == 'card_running_locked':
        detail = {**detail, 'message': 'This card is running. Its contract cannot be edited; use Send Directive to guide the worker.'}
    return HTTPException(code, detail if isinstance(detail, dict) else str(exc))


@router.get('/lane-control')
async def get_lane_control(lane: str = Query(..., min_length=1, max_length=256)):
    aa = _aurora_asks_module()

    def _read():
        try:
            return json_safe(aa.default_client().lane_control(lane))
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc

    return await _on_decision(_read)


@router.post('/lane-control')
async def post_lane_control(body: LaneControlBody):
    aa = _aurora_asks_module()

    def _submit():
        try:
            return json_safe(aa.default_client().lane_control(
                body.lane, action=body.action, expected_epoch=body.expected_epoch, reason=body.reason))
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc

    return await _on_decision(_submit)


@router.post('/steer-card')
async def post_steer_card(body: SteerCardBody):
    aa = _aurora_asks_module()

    def _submit():
        try:
            return json_safe(aa.default_client().steer_card(body.card_id, body.text, actor=body.actor))
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc

    return await _on_decision(_submit)


@router.post('/directive')
async def post_directive(body: DirectiveBody):
    aa = _aurora_asks_module()

    def _submit():
        try:
            return json_safe(aa.default_client().send_directive(body.card_id, body.body))
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc

    return await _on_decision(_submit)


@router.get('/asks')
async def get_asks(session: str = Query(..., min_length=1, max_length=512)):
    """Zero-LLM direct read of active asks from Aurora Control Plane."""
    aa = _aurora_asks_module()

    def _read():
        try:
            res = aa.get_session_asks(session, include_lineage=True)
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc
        return json_safe({
            'ok': True,
            'session_id': res['session_id'],
            'asks': res['asks'],
            'counts': res['counts'],
        })

    return await _on_decision(_read)


@router.post('/decide')
async def post_decide(body: DecideBody):
    """Zero-LLM direct decision delivery to Aurora Control Plane POST /v1/state/actions."""
    aa = _aurora_asks_module()
    ask_id = body.askId or body.ask_id
    card_id = body.cardId or body.card_id
    choice_id = body.choiceId or body.choice_id
    choice_action = body.choiceAction or body.choice_action
    answer_text = (
        body.answerText if body.answerText is not None
        else (body.answer_text if body.answer_text is not None
              else (body.revisionText if body.revisionText is not None else body.revision_text))
    )
    idempotency_key = body.idempotencyKey or body.idempotency_key
    if not ask_id and not card_id:
        raise HTTPException(400, 'decide requires askId or cardId')

    def _submit():
        try:
            res = aa.submit_decide(
                session_id=body.session,
                ask_id=ask_id,
                card_id=card_id,
                choice_id=choice_id,
                choice_action=choice_action,
                answer_text=answer_text,
                idempotency_key=idempotency_key,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc
        return json_safe(res)

    return await _on_decision(_submit)


@router.post('/withdraw')
async def post_withdraw(body: WithdrawBody):
    """Zero-LLM direct ask withdrawal to Aurora Control Plane POST /v1/state/actions."""
    aa = _aurora_asks_module()
    ask_id = body.askId or body.ask_id
    if not ask_id:
        raise HTTPException(400, 'withdraw requires askId')

    def _submit():
        try:
            res = aa.withdraw(
                session_id=body.session,
                ask_id=ask_id,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc
        return json_safe({
            'ok': True,
            'state': 'withdrawn',
            'ask_id': ask_id,
            'session': body.session,
            'result': res,
        })

    return await _on_decision(_submit)


