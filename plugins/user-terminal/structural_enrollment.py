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


# Public completion capabilities do not attest structural creation, request-key
# lookup or witness-scoped compensation. Registry dispatch alone cannot recover
# a hold committed before a failed exit-envelope stamp. Never create then guess.
MISSING_STRUCTURAL_CONTRACT = (
    'public idempotent structural ask creation with immutable payload CAS; '
    'authoritative request-key to exact hold/ask lookup after lost response; '
    'exact-witness nonexecuting compensation with successor protection'
)
REQUEST = 'terminal-structural-request.json'


def preflight(owner, home):
    """Check every advertised downstream capability before any structural write.

    This is observation only, not execution authority. Even a fully capable
    completion repository does not supply the missing structural contract.
    """
    from persistence_assembly import open_persistence_reader, profile_scope, store_location
    scope = profile_scope(home=Path(home).resolve())
    if (store_location(scope) is not None or owner['profile_home'] != str(scope.profile_dir)
            or owner['profile_name'] != scope.name):
        raise PermissionError('terminal structural preflight profile/backend mismatch')
    with open_persistence_reader(scope.profile_dir) as store:
        caps = store.completions.capabilities()
        if not caps.store_id or caps.store_id != owner['store_id']:
            raise PermissionError('terminal structural preflight store mismatch')
        for name in ('coherent_card_snapshot_v1', 'current_run_attachment_v1',
                     'current_run_transfer_v1', 'terminal_reconciliations_v1'):
            if getattr(caps, name) is not True:
                raise PermissionError('terminal structural preflight unsupported: ' + name)


def request_ask(job, home, *, env, save, capture, cli=None):
    """Refuse new creates until a public exact-witness contract is available.

    ``cli`` is accepted only to retain old caller/test compatibility; it is never
    invoked. A public registry dispatch is not a durability/idempotency boundary.
    Existing exact returned witnesses remain readable for typed enrollment. Old
    ambiguous attempts remain unknown; neither prose scans nor a second create
    may replace authoritative recovery. No hold/ask IDs are fabricated here.
    """
    import hashlib
    meta, owner, identity = _identity(job, home)
    _pending(job)
    if (job / WITNESS).exists():
        return _witness(job, identity)
    if (job / ATTEMPT).exists():
        raise PermissionError('structural ask outcome unknown; exact public witness lookup unavailable')
    if (env.get('HERMES_CONTROL_PLANE_CARD_ID') != owner['task_id']
            or env.get('HERMES_CONTROL_PLANE_RUN_ID') != owner['run_id']
            or env.get('HERMES_SESSION_ID') != owner['session_id']
            or not env.get('HERMES_CONTROL_PLANE_LEASE_TOKEN')):
        raise PermissionError('structural ask requires actual originating invocation lease')
    preflight(owner, home)
    cut = capture(owner, home)
    origin = next(r for r in cut.runs if r['id'] == owner['run_id'])
    if (cut.card.get('current_run_id') != owner['run_id']
            or origin.get('status') != 'running' or origin.get('ended_at') is not None):
        raise PermissionError('originating run is no longer current/running')
    payload = {'ask_kind': 'user_terminal', 'title': 'Complete terminal job ' + job.name,
        'situation': str(meta.get('reason') or 'An interactive terminal command is staged.'),
        'tried': 'Command staged only; execution deferred until exact enrollment.',
        'why_human': 'The command needs the user’s interactive terminal.',
        'context': {'job_id': job.name}}
    frozen = {'identity': identity, 'payload': payload}
    key = hashlib.sha256(json.dumps(frozen, sort_keys=True, separators=(',', ':'),
                                   ensure_ascii=False).encode('utf-8')).hexdigest()
    request = {**frozen, 'request_key': key, 'state': 'refused_before_create',
               'missing_contract': MISSING_STRUCTURAL_CONTRACT}
    path = job / REQUEST
    if path.exists():
        if json.loads(path.read_text()) != request:
            raise PermissionError('terminal structural request identity/payload changed')
    else:
        save(path, request)
    raise PermissionError('CP terminal structural creation unavailable: ' + MISSING_STRUCTURAL_CONTRACT)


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
