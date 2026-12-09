"""Normal CP ask -> durable exact witness -> settled-run enrollment.

Call both entry points under the job attachment lock. The embedding handler owns
execution authorization and MUST NOT open a window/dispatch a command until
``enroll_when_settled`` returns a binding (None means wait). ``capture`` is the
existing card_lifecycle.capture and ``enroll`` is terminal_reconcile.enroll;
explicit collaborators keep this module usable with the plugin's file loader.
No viewer owner registration, historical hold discovery or worker secrets on disk.
"""
import json
from pathlib import Path

WITNESS = 'terminal-structural-ask.json'
ATTEMPT = 'terminal-structural-ask-attempt.json'
OBSERVATION = 'terminal-structural-observation.json'


def attachment_observation(hold, ask):
    """Exact payload fields receipted by CP, excluding mutable lifecycle stamps."""
    return {'hold': {k: hold.get(k) for k in ('id', 'ask_id', 'kind', 'subreason', 'clear_authority', 'details')},
        'ask': {k: ask.get(k) for k in ('id', 'session_id', 'question', 'choices', 'ask_kind',
            'title', 'situation', 'tried', 'why_human', 'context')}}


def _identity(job, home):
    from hermes_cli.plugin_session import in_delegated_child
    if in_delegated_child(include_subprocesses=True):
        raise PermissionError('delegated child cannot create terminal asks')
    meta = json.loads((job / 'meta.json').read_text())
    owner = meta.get('owner') or {}
    if (Path(meta.get('home') or '').resolve() != Path(home).resolve()
            or owner.get('kind') != 'card' or owner.get('board_backend') != 'cp'):
        raise PermissionError('exact CP terminal job scope required')
    keys = ('store_id', 'profile_name', 'profile_home', 'session_id', 'task_id', 'run_id')
    if any(not isinstance(owner.get(k), str) or not owner[k] for k in keys):
        raise PermissionError('terminal ask origin identity missing')
    from persistence_assembly import profile_scope
    scope = profile_scope(home=Path(home).resolve())
    if (owner['profile_home'] != str(scope.profile_dir)
            or owner['profile_name'] != scope.name):
        raise PermissionError('terminal structural ask belongs to another profile')
    return meta, owner, {'job_id': job.name, **{k: owner[k] for k in keys}}


def _pending(job):
    if any((job / name).exists() for name in ('final.lock', 'start.lock', 'opened')):
        raise PermissionError('structural ask requires an unstarted pending job')


def _witness(job, identity):
    record = json.loads((job / WITNESS).read_text())
    if record.get('identity') != identity:
        raise PermissionError('terminal structural witness identity changed')
    if not record.get('hold_id') or not record.get('ask_id'):
        raise PermissionError('terminal structural witness incomplete')
    return record


# Structural writes have one authority: the public profile-bound repository.
REQUEST = 'terminal-structural-request.json'
COMPENSATION = 'terminal-structural-compensation.json'
CANCEL = 'terminal-structural-cancel.json'


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False)


def _digest(value):
    import hashlib
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def preflight(owner, home):
    """Observe all downstream capabilities before publishing a structural intent."""
    from persistence_assembly import open_persistence_reader, profile_scope, store_location
    scope = profile_scope(home=Path(home).resolve())
    target = scope.profile_dir
    if (target.name == 'state.db' or target.is_file() or store_location(scope) is not None
            or owner['profile_home'] != str(scope.profile_dir)
            or owner['profile_name'] != scope.name):
        raise PermissionError('terminal structural preflight profile/backend mismatch')
    with open_persistence_reader(scope.profile_dir) as store:
        caps = store.completions.capabilities()
        if not caps.store_id or caps.store_id != owner['store_id']:
            raise PermissionError('terminal structural preflight store mismatch')
        for name in ('coherent_card_snapshot_v1', 'current_run_attachment_v1',
                     'current_run_transfer_v1', 'terminal_reconciliations_v1',
                     'structural_ask_requests_v1'):
            if getattr(caps, name, False) is not True:
                raise PermissionError('terminal structural preflight unsupported: ' + name)


def _request_fields(identity, request):
    return dict(store_id=identity['store_id'], session_id=identity['session_id'],
        card_id=identity['task_id'], run_id=identity['run_id'], job_id=identity['job_id'],
        request_key=request['request_key'])


def _check_public(witness, identity, request):
    from dataclasses import asdict
    value = asdict(witness)
    expected = {**_request_fields(identity, request), 'profile_name': identity['profile_name'],
                'payload_digest': _digest(request['payload_json'])}
    if any(value.get(k) != v for k, v in expected.items()):
        raise PermissionError('terminal structural witness identity/payload changed')
    return value


def _intent(meta, identity):
    payload = {'ask': {'ask_kind': 'user_terminal', 'title': 'Complete terminal job ' + identity['job_id'],
        'question': 'Complete terminal job ' + identity['job_id'],
        'situation': str(meta.get('reason') or 'An interactive terminal command is staged.'),
        'tried': 'Command staged only; execution deferred until exact enrollment.',
        'why_human': 'The command needs the user’s interactive terminal.',
        'context': {'job_id': identity['job_id']}}}
    payload_json = _json(payload)
    return {'identity': identity, 'payload_json': payload_json,
            'request_key': _digest({'identity': identity, 'payload_json': payload_json})}


def request_ask(job, home, *, env, save, capture, cli=None):
    """Freeze before POST; recover exact committed identity without a live lease.

    The legacy cli collaborator is not an authority and is never invoked. Unknown
    legacy attempts cannot be repaired by a new create. No credential goes on disk.
    """
    from persistence_assembly import open_persistence, profile_scope
    from persistence.authority.completions import CurrentRunCredential
    meta, owner, identity = _identity(job, home)
    _pending(job)
    if (job / ATTEMPT).exists():
        raise PermissionError('structural ask outcome unknown; legacy attempt has no public request witness')
    preflight(owner, home)
    wanted = _intent(meta, identity)
    path = job / REQUEST
    request = json.loads(path.read_text()) if path.exists() else None
    if request is not None:
        if (any(request.get(k) != v for k, v in wanted.items())
                or request.get('version') != 1
                or set(request) != {*wanted, 'version', 'worker_id', 'expected_card_version'}):
            raise PermissionError('terminal structural request identity/payload changed or unknown legacy request')
    elif (job / WITNESS).exists():
        raise PermissionError('terminal structural witness has no frozen public request')
    scope = profile_scope(home=Path(home).resolve())
    with open_persistence(scope) as store:
        if request is not None:
            observed = store.completions.structural_ask(**_request_fields(identity, request))
            if observed.compensated:
                raise PermissionError('terminal structural request already compensated')
            if observed.witness is not None:
                public = _check_public(observed.witness, identity, request)
                record = {'identity': identity, 'hold_id': public['hold_id'],
                          'ask_id': public['ask_id'], 'public_witness': public}
                if (job / WITNESS).exists() and _witness(job, identity) != record:
                    raise PermissionError('terminal structural witness changed')
                save(job / WITNESS, record)
                if (job / CANCEL).exists():
                    raise PermissionError('terminal structural setup cancellation pending')
                return record
        if (job / CANCEL).exists():
            raise PermissionError('terminal structural setup cancellation pending')
        if (env.get('HERMES_CONTROL_PLANE_CARD_ID') != owner['task_id']
                or env.get('HERMES_CONTROL_PLANE_RUN_ID') != owner['run_id']
                or env.get('HERMES_SESSION_ID') != owner['session_id']
                or not env.get('HERMES_CONTROL_PLANE_LEASE_TOKEN')):
            raise PermissionError('structural ask requires actual originating invocation lease')
        cut = capture(owner, home)
        origin = next(r for r in cut.runs if r['id'] == owner['run_id'])
        if (cut.card.get('current_run_id') != owner['run_id']
                or origin.get('status') != 'running' or origin.get('ended_at') is not None):
            raise PermissionError('originating run is no longer current/running')
        if request is None:
            request = {**wanted, 'version': 1, 'worker_id': origin['worker_id'],
                       'expected_card_version': cut.revision}
            save(path, request)
        elif request['worker_id'] != origin['worker_id']:
            raise PermissionError('terminal structural request worker changed')
        witness = store.completions.create_structural_ask(
            **{k: v for k, v in _request_fields(identity, request).items() if k != 'run_id'},
            payload_json=request['payload_json'], expected_card_version=request['expected_card_version'],
            credential=CurrentRunCredential(run_id=identity['run_id'], worker_id=request['worker_id'],
                lease_token=env['HERMES_CONTROL_PLANE_LEASE_TOKEN']))
        public = _check_public(witness, identity, request)
        record = {'identity': identity, 'hold_id': public['hold_id'],
                  'ask_id': public['ask_id'], 'public_witness': public}
        save(job / WITNESS, record)
        return record


def compensate_setup(job, home, *, save):
    """Cancel only a public exact witness. Persist cancellation intent before I/O.

    Server successor, payload and enrollment fences are never retried with a new
    revision or a different witness. Unknown network outcomes stay recoverable.
    """
    from dataclasses import asdict
    path = job / REQUEST
    if not path.exists():
        return None
    request = json.loads(path.read_text())
    # This local marker grants no authority. Write it even if current runtime
    # observation is unavailable, so finalization cannot erase cancellation.
    if request.get('version') != 1:
        raise PermissionError('unknown legacy structural cancellation request')
    save(job / CANCEL, {'identity': request['identity'], 'request_key': request['request_key']})
    from persistence_assembly import open_persistence, profile_scope
    _, owner, identity = _identity(job, home)
    if (request.get('identity') != identity
            or request['request_key'] != _intent(json.loads((job / 'meta.json').read_text()), identity)['request_key']):
        raise PermissionError('unknown or changed structural cancellation request')
    save(job / CANCEL, {'identity': identity, 'request_key': request['request_key']})
    preflight(owner, home)
    with open_persistence(profile_scope(home=Path(home).resolve())) as store:
        observed = store.completions.structural_ask(**_request_fields(identity, request))
        if observed.witness is None:
            return None  # qualified absence, not permission to issue another create
        public = _check_public(observed.witness, identity, request)
        if (job / WITNESS).exists() and _witness(job, identity).get('public_witness') != public:
            raise PermissionError('terminal compensation witness changed')
        result = store.completions.compensate_structural_ask(witness=observed.witness)
        if (result.witness != observed.witness or result.execution_authorized is not False
                or result.state != 'compensated'):
            raise PermissionError('invalid nonexecuting compensation result')
        confirmed = store.completions.structural_ask(**_request_fields(identity, request))
        if not confirmed.compensated or confirmed.witness != observed.witness:
            raise PermissionError('terminal compensation readback missing')
        save(job / COMPENSATION, asdict(result))
        return asdict(result)

def enroll_when_settled(job, home, *, save, capture, enroll):
    """One bounded watchdog step: None until settled, otherwise exact binding.

    Every new/rejected CAS attempt uses a fresh coherent cut. Unknown attempts
    replay only their already frozen request through the existing journal. This
    function never dispatches commands and never creates a retrospective ask.
    """
    _, owner, identity = _identity(job, home)
    witness = _witness(job, identity)
    if (job / 'terminal-enrollment-confirmed.json').exists():
        binding = json.loads((job / 'terminal-enrollment-confirmed.json').read_text())
        _check_binding(binding, identity, witness)
        return binding
    if (job / 'final.lock').exists() and not (job / 'terminal-enrollment.json').exists():
        raise PermissionError('cannot enroll an unbound already-final terminal job')
    if (job / CANCEL).exists():
        raise PermissionError('terminal structural setup cancellation pending')
    cut = capture(owner, home)
    origin = next(r for r in cut.runs if r['id'] == owner['run_id'])
    if (origin.get('status') == 'running' or origin.get('ended_at') is None
            or cut.card.get('current_run_id') == owner['run_id']):
        return None
    if cut.card.get('current_run_id') is not None:
        raise PermissionError('terminal enrollment superseded by another current run')
    # Index exact returned IDs only: never select by prose or matching job text.
    hold = {h['id']: h for h in cut.holds}.get(witness['hold_id'])
    ask = {a['id']: a for a in cut.asks}.get(witness['ask_id'])
    if (not hold or not ask or hold.get('ask_id') != witness['ask_id']
            or hold.get('kind') != 'human_physical_step' or hold.get('state') != 'active'
            or hold.get('cleared_at') is not None
            or ask.get('ask_kind') != 'user_terminal' or ask.get('state') != 'open'
            or (ask.get('context') or {}).get('job_id') != job.name):
        raise PermissionError('exact terminal hold/ask is no longer active')
    public = witness.get('public_witness')
    request_record = json.loads((job / REQUEST).read_text())
    from persistence.authority.completions import StructuralAskWitness
    from persistence_assembly import open_persistence_reader
    meta = json.loads((job / 'meta.json').read_text())
    if any(request_record.get(k) != v for k, v in _intent(meta, identity).items()):
        raise PermissionError('terminal structural request identity/payload changed')
    preflight(owner, home)
    with open_persistence_reader(Path(home).resolve()) as store:
        historical = store.completions.structural_ask(**_request_fields(identity, request_record))
        if (historical.compensated or historical.witness is None
                or _check_public(historical.witness, identity, request_record) != public):
            raise PermissionError('terminal enrollment lacks authoritative public witness')
    if (public is None or _check_public(StructuralAskWitness(**public), identity, request_record) != public
            or public['hold_id'] != witness['hold_id'] or public['ask_id'] != witness['ask_id']):
        raise PermissionError('terminal enrollment lacks exact public witness')
    for row, digest_key, ignored in (
            (hold, 'hold_digest', {'state', 'cleared_at', 'cleared_by', 'clear_note'}),
            (ask, 'ask_digest', {'state', 'answered_at', 'answer', 'answered_by', 'updated_at'})):
        immutable = {k: v for k, v in row.items() if k not in ignored}
        # Public snapshot HTTP encodes UTC as Z; the published witness digest
        # uses ISO-8601 +00:00. Normalize only the typed row timestamp, never
        # user payload strings (which remain byte-for-byte digest inputs).
        if isinstance(immutable.get('created_at'), str) and immutable['created_at'].endswith('Z'):
            immutable['created_at'] = immutable['created_at'][:-1] + '+00:00'
        if _digest(immutable) != public[digest_key]:
            raise PermissionError('structural attachment payload changed before enrollment')
    request = dict(card_id=owner['task_id'], job_id=job.name, hold_id=witness['hold_id'],
        originating_run_id=owner['run_id'], expected_card_version=cut.revision,
        expected_current_run_id=None)
    observation = attachment_observation(hold, ask)
    observed_path = job / OBSERVATION
    if observed_path.exists() and json.loads(observed_path.read_text()) != observation:
        raise PermissionError('structural attachment payload changed before enrollment')
    if not observed_path.exists():
        save(observed_path, observation)
    prior_path = job / 'terminal-enrollment.json'
    if prior_path.exists():
        prior = json.loads(prior_path.read_text())
        attempt_path = job / 'terminal-enrollment-attempt.json'
        attempt = json.loads(attempt_path.read_text()) if attempt_path.exists() else None
        if attempt != {'request': prior, 'state': 'rejected'}:
            request = prior['enrollment']
        for key in ('card_id', 'job_id', 'hold_id', 'originating_run_id'):
            if request[key] != dict(card_id=owner['task_id'], job_id=job.name,
                    hold_id=witness['hold_id'], originating_run_id=owner['run_id'])[key]:
                raise PermissionError('enrollment intent does not match structural witness')
    binding = enroll(job, home, request, save)
    _check_binding(binding, identity, witness)
    return binding


def _check_binding(binding, identity, witness):
    expected = dict(profile_name=identity['profile_name'], job_id=identity['job_id'],
        card_id=identity['task_id'], originating_run_id=identity['run_id'],
        hold_id=witness['hold_id'], ask_id=witness['ask_id'])
    if any(binding.get(k) != v for k, v in expected.items()):
        raise PermissionError('enrolled terminal binding differs from structural witness')
