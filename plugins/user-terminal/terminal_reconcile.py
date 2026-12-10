"""Explicit CP terminal binding and atomic receipted result publication.

Never infer a binding from historical text, create a hold, or restore a local
board schema. Old unbound jobs remain refused. The server is sole authority.
"""
from dataclasses import asdict
from pathlib import Path
import hashlib
import json

BINDING = 'terminal-enrollment.json'
PAYLOAD = 'terminal-result-payload.json'
RECEIPT = 'terminal-result-receipt.json'


def _scope(job, home):
    from persistence import CapabilityUnsupported
    from hermes_cli.plugin_session import in_delegated_child
    if in_delegated_child(include_subprocesses=True):
        raise PermissionError('delegated child cannot mutate terminal completion authority')
    meta = json.loads((job / 'meta.json').read_text())
    recorded = meta.get('home')
    if not recorded or Path(recorded).resolve() != Path(home).resolve():
        raise PermissionError('terminal job belongs to another profile home')
    from persistence_assembly import profile_scope, store_location
    scope = profile_scope(home=Path(home))
    target = scope.profile_dir
    if target.name == 'state.db' or target.is_file() or store_location(scope) is not None:
        raise CapabilityUnsupported('completions.physical_owner_cp_required')
    # Provider selection alone does not establish exact host/home reader policy.
    from persistence.aurora import AuroraBackend
    backend = AuroraBackend(read_only=True)
    try:
        if not backend.physical_owner_enabled(scope):
            raise CapabilityUnsupported('completions.physical_owner_cp_required')
    finally:
        backend.close()
    owner = meta.get('owner') or {}
    if owner.get('board_backend') == 'cp' and (
            owner.get('profile_home') != str(scope.profile_dir)
            or owner.get('profile_name') != scope.name
            or not owner.get('store_id') or not owner.get('session_id')):
        raise PermissionError('terminal job lacks exact original CP scope')
    return scope


def _capability(store, job):
    from persistence import CapabilityUnsupported
    caps = store.completions.capabilities()
    if not caps.terminal_reconciliations_v1:
        raise CapabilityUnsupported('completions.terminal_reconciliations_v1')
    owner = json.loads((job / 'meta.json').read_text()).get('owner') or {}
    if not owner.get('store_id') or caps.store_id != owner['store_id']:
        raise PermissionError('terminal completion store identity missing or changed')


def enroll(job, home, enrollment, save):
    """Explicit job/hold attachment, while pending; never called by result retry.

    Caller supplies all six server CAS fences (including explicit-null current
    run); enrollment neither invents a hold nor discovers one from prose.
    Call under the plugin's attachment lock, before publishing this attachment.
    """
    from persistence import AuthorityRefusal
    from persistence.authority.completions import TerminalEnrollment
    from persistence_assembly import open_persistence
    scope = _scope(job, home)
    meta = json.loads((job / 'meta.json').read_text())
    owner = meta.get('owner') or {}
    request = TerminalEnrollment(**enrollment)
    if (request.job_id != job.name or owner.get('kind') != 'card'
            or request.card_id != (owner.get('task_id') or owner.get('task'))
            or str(request.originating_run_id) != str(owner.get('run_id'))):
        raise PermissionError('terminal enrollment does not name the exact originating job/card/run')
    record = {'home': str(scope.profile_dir), 'profile_name': scope.name,
              'store_id': owner.get('store_id'), 'session_id': owner.get('session_id'),
              'enrollment': asdict(request)}
    path = job / BINDING
    attempt_path = job / 'terminal-enrollment-attempt.json'
    prior = json.loads(path.read_text()) if path.exists() else None
    attempt = json.loads(attempt_path.read_text()) if attempt_path.exists() else None
    # An old/ambiguous intent can NEVER be reclassified by a later refusal:
    # that refusal only describes its own transaction, not a previous commit.
    known_noncommit = (prior is None or attempt == {'request': prior, 'state': 'rejected'})
    if prior is not None and prior != record:
        def identity(value):
            return {**value, 'enrollment': {k: v for k, v in value['enrollment'].items()
                if k not in ('expected_card_version', 'expected_current_run_id')}}
        if (not known_noncommit or identity(prior) != identity(record)
                or (job / 'final.lock').exists()
                or (job / 'terminal-enrollment-confirmed.json').exists()):
            raise PermissionError('terminal enrollment is immutable')
    elif prior is None and (job / 'final.lock').exists():
        raise PermissionError('cannot enroll an unbound already-final terminal job')
    if prior != record:
        save(path, record)
    with open_persistence(scope, physical=True) as store:
        _capability(store, job)
        # Publish uncertainty BEFORE sending. A crash/lost response, including
        # one after a previous rejected attempt, requires exact replay forever.
        save(attempt_path, {'request': record, 'state': 'unknown'})
        try:
            binding = store.completions.enroll_terminal(enrollment=request)
        except AuthorityRefusal as exc:
            # These two endpoint-specific CAS checks precede INSERT inside the
            # CP terminal_tx transaction (terminal_reconciliations.lock_attachment).
            # HTTP refusal rolls back that transaction. No other error, generic
            # AuthorityRefusal, timeout or parse/readback loss proves noncommit.
            if known_noncommit and exc.reason in ('card_version_conflict', 'current_run_conflict'):
                save(attempt_path, {'request': record, 'state': 'rejected'})
            raise
        if (binding.profile_name != scope.name or binding.job_id != job.name
                or binding.card_id != request.card_id or binding.hold_id != request.hold_id
                or binding.originating_run_id != request.originating_run_id):
            raise PermissionError('terminal binding readback mismatch')
    save(job / 'terminal-enrollment-confirmed.json', asdict(binding))
    return asdict(binding)


def reconcile(job, home, status, save):
    from persistence.authority.completions import TerminalEnrollment, TerminalPayload
    from persistence_assembly import open_persistence
    from persistence import CapabilityUnsupported
    scope = _scope(job, home)
    final = job / 'final.lock' / 'result.json'
    if not final.is_file() or json.loads(final.read_text()) != status:
        raise PermissionError('terminal result is not the committed final outcome')
    path = job / BINDING
    if not path.exists():
        raise CapabilityUnsupported('completions.explicit_terminal_enrollment_required')
    record = json.loads(path.read_text())
    if record['home'] != str(scope.profile_dir) or record['profile_name'] != scope.name:
        raise PermissionError('terminal enrollment belongs to another profile')
    enrollment = TerminalEnrollment(**record['enrollment'])
    meta = json.loads((job / 'meta.json').read_text())
    owner = meta.get('owner') or {}
    if (not record.get('store_id') or record['store_id'] != owner.get('store_id')
            or not record.get('session_id') or record['session_id'] != owner.get('session_id')):
        raise PermissionError('terminal enrollment store identity missing or changed')
    if (enrollment.job_id != job.name or owner.get('kind') != 'card'
            or enrollment.card_id != (owner.get('task_id') or owner.get('task'))
            or enrollment.originating_run_id != str(owner.get('run_id'))):
        raise PermissionError('terminal enrollment provenance changed')
    outcome = status['status']
    if outcome == 'withdrawn' and str(status.get('reason', '')).startswith('expired after '):
        outcome = 'expired-closed'
    if outcome not in {'ran', 'declined', 'failed', 'abandoned', 'expired-closed'}:
        if (job / PAYLOAD).exists() or (job / RECEIPT).exists():
            raise PermissionError('terminal final outcome changed after publication')
        return None
    payload_path = job / PAYLOAD
    from datetime import datetime
    from zoneinfo import ZoneInfo
    # Use the immutable final-file timestamp, not retry time, so audit payloads
    # and their digest remain stable across process/cold-response recovery.
    finished = datetime.fromtimestamp(final.stat().st_mtime, ZoneInfo('America/Los_Angeles'))
    proposed = {'outcome': outcome, 'summary': (
        f"Terminal job {job.name}: {outcome}, exit_code={status.get('exit_code')}. "
        f"{finished.isoformat()} ({finished:%H:%M %Z}). "
        + str(status.get('reason') or status.get('error') or 'Read the terminal result.'))[:20000]}
    if payload_path.exists():
        payload = json.loads(payload_path.read_text())
        if payload != proposed:
            raise PermissionError('terminal final result changed after publication')
    else:
        if (job / RECEIPT).exists():
            raise PermissionError('settled terminal receipt has no frozen payload')
        payload = proposed
        save(payload_path, payload)
    request = TerminalPayload(**payload)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    receipt_id = 'user-terminal:' + job.name + ':final'
    local_receipt = job / RECEIPT
    def validate(result):
        if (result.profile_name != scope.name or result.job_id != job.name
                or result.card_id != enrollment.card_id or result.hold_id != enrollment.hold_id
                or result.originating_run_id != enrollment.originating_run_id
                or result.receipt_id != receipt_id or result.payload_digest != digest
                or result.outcome != outcome):
            raise PermissionError('terminal receipt readback mismatch')
    if local_receipt.exists():
        from persistence.authority.completions import ReconciledTerminal
        # This local marker is published only after exact authoritative GET
        # readback. Freeze its enrollment/payload identity before treating it as
        # settled; corrupt or mismatched markers are never remote authority.
        cached_record = json.loads(local_receipt.read_text())
        if (cached_record['enrollment'] != asdict(enrollment) or cached_record['payload'] != payload):
            raise PermissionError('terminal receipt request identity changed')
        cached = ReconciledTerminal(**cached_record['receipt'])
        validate(cached)
        return cached
    with open_persistence(scope, physical=True) as store:
        _capability(store, job)
        result = store.completions.reconcile_terminal(enrollment=enrollment,
            receipt_id=receipt_id, payload=request)
        observed = store.completions.get_receipt(card_id=enrollment.card_id, receipt_id=receipt_id)
        if observed != result:
            raise RuntimeError('terminal receipt readback unavailable')
        validate(result)
    save(job / RECEIPT, {'enrollment': asdict(enrollment), 'payload': payload, 'receipt': asdict(result)})
    return result
