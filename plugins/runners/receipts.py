"""Read-only verification of a recorded user decision (action_request receipt) for a repair chat.

A relayed "David approved this" is a chat claim and is never evidence. A recorded decision is: the user-steps
store holds the operation (effect, executionAuthorized, frozen request scope). This module only READS it, with a
read-only SQLite connection, and answers: does that receipt authorize management operations for this repair's
subject, and which ones. It cannot create, change or consume a decision, and it never executes anything.
"""
import json
import os
import re
import sqlite3
import time
from pathlib import Path

OPERATION_ID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
TOOL_KEYS = frozenset({'repair_id', 'operation_id'})
ACTIVE_REPAIR_STATES = ('active', 'verifying')
# Operations a receipt can authorize. diagnose is read-only; service_start needs the scope to say so.
START_WORDING = re.compile(r'\bservice_start\b|\brecover(?:s|ed|y)?\b|\bstart(?:s|ed)? (?:the|that|one) (?:canary|unit|service)\b', re.I)


def store_path():
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        home = Path(get_hermes_home())
    except Exception:
        home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes')
    return home / 'user-steps' / 'actions.sqlite3'


def _refuse(reason):
    return dict(verified=False, reason=reason, authorized_operations=[])


MAX_AGE_SECONDS = 14 * 86400
# Sections that restrict rather than grant: a name there is an EXCLUSION, never an authorization.
RESTRICTING = re.compile(r'^\W*(?:limits?|exclusions?|consequences?)\b', re.I | re.M)
LIVE_STATE = 'resolved'
NEGATION = re.compile(r"(?:\bnot|\bno|\bnever|\bwithout|n't|\bdon't|\bdo not)\W+(?:\w+\W+){0,3}$", re.I)


def split_scope(markdown):
    """(granting text, restricting text): text before the first Limits/Exclusions/Consequences heading, and the rest."""
    m = RESTRICTING.search(markdown)
    return (markdown[:m.start()], markdown[m.start():]) if m else (markdown, '')


def subject_names(repair, config, runners):
    """Names that identify this repair's subject: runner id, bound service ref, inventory display name."""
    entity = repair.get('entity_id')
    binding = next((b for b in config.get('bindings', []) if b.get('runner_id') == entity), {})
    runner = next((r for r in runners if r.get('id') == entity), {})
    return tuple(n for n in (entity, binding.get('service_ref'), runner.get('display_name')) if isinstance(n, str) and n)


def _grants_start(text):
    """True when a non-negated start/recover phrase appears in the granting text."""
    return any(not NEGATION.search(text[max(0, m.start() - 40):m.start()]) for m in START_WORDING.finditer(text))


def _names_subject(markdown, names):
    for name in names:
        if name and re.search(r'(?<![\w-])' + re.escape(name) + r'(?![\w-])', markdown):
            return True
    return False


def _ro_connect(path, timeout=5):
    """Read-only open of a live WAL db (or Postgres CP bridge when Aurora user-steps is active)."""
    try:
        import importlib.util
        bridge_path = Path(__file__).resolve().parents[1] / "user-steps" / "pg_bridge.py"
        if bridge_path.is_file():
            spec = importlib.util.spec_from_file_location("user_steps_pg_bridge", bridge_path)
            if spec and spec.loader:
                import sys as _hermes_sys, threading as _hermes_threading
                mod = importlib.util.module_from_spec(spec)
                _mod_name = getattr(spec, "name", None) or getattr(mod, "__name__", None) or "user_steps_pg_bridge"
                with _hermes_sys.__dict__.setdefault("_hermes_mods_load_lock", _hermes_threading.RLock()):
                    _prev_mod = _hermes_sys.modules.get(_mod_name)
                    _hermes_sys.modules[_mod_name] = mod
                    try:
                        spec.loader.exec_module(mod)
                    except BaseException:
                        if _prev_mod is None:
                            _hermes_sys.modules.pop(_mod_name, None)
                        else:
                            _hermes_sys.modules[_mod_name] = _prev_mod
                        raise
                pg = mod.open_user_steps_pg(path, read_only=True, timeout=timeout)
                if pg is not None:
                    return pg
        # A present bridge may decline a path (including named profiles).
        # Apply the Aurora fence before EVERY SQLite fallback, not just when absent.
        # Ordinary SQLite installations need no bridge; Aurora receipts must not
        # authorize against a stale local store when that bridge is unavailable.
        from .pg_client import _shared, is_live_runners_path
        shared = _shared()
        root = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes')
        # Reuse the supported live-path discovery: <home>/user-steps/actions.sqlite3 is live when
        # <home>/runners/state.sqlite is (default home, HERMES_HOME, or a named profiles/<name> home).
        store = Path(path).expanduser().resolve()
        home = store.parent.parent
        live = store.name == 'actions.sqlite3' and store.parent.name == 'user-steps' \
            and is_live_runners_path(home / 'runners' / 'state.sqlite')[0]
        env = {}
        if live:
            env = {**shared['read_env_file'](root / '.env'), **shared['read_env_file'](home / '.env')}
        explicit = os.environ.get('HERMES_AURORA_USER_STEPS', '').strip().lower()
        force = any(os.environ.get(k, '').strip().lower() in shared['TRUTHY']
                    for k in ('HERMES_AURORA_USER_STEPS', 'HERMES_AURORA_STORES_FORCE'))
        primary = any((os.environ.get(k) or env.get(k) or '').strip().lower() in shared['TRUTHY']
                      for k in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES'))
        if explicit not in shared['FALSY'] and (force or (live and primary)):
            raise sqlite3.OperationalError('receipt_bridge_unavailable')
    except Exception as exc:
        # Bridge import/network/contract failures must never fall back to SQLite.
        raise sqlite3.OperationalError('receipt_bridge_unavailable') from exc
    uri = Path(path).resolve().as_posix()
    con = None
    try:
        con = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=timeout)
        con.execute("select 1 from sqlite_master limit 1")
        return con
    except sqlite3.OperationalError:
        if con is not None:
            con.close()
        con = sqlite3.connect(f"file:{uri}?mode=rw", uri=True, timeout=timeout)
        con.execute("PRAGMA query_only=ON")
        return con


def verify_receipt(operation_id, *, store_path, owner_profile, subject_names):
    if not isinstance(operation_id, str) or not OPERATION_ID.match(operation_id):
        return _refuse('invalid_operation_id')
    try:
        c = _ro_connect(store_path, timeout=5)
        try:
            row = c.execute('SELECT namespace, body FROM operations WHERE id=?', (operation_id,)).fetchone()
        finally:
            c.close()
        if row is None:
            return _refuse('unknown_operation')
        namespace, body = json.loads(row[0]), json.loads(row[1])
        if not (isinstance(namespace, list) and len(namespace) == 2 and namespace[1] == owner_profile):
            return _refuse('unknown_operation')
        intent = body['intent']
        if body.get('operationId') != operation_id:
            return _refuse('unknown_operation')
        if intent.get('effect') != 'approve' or intent.get('executionAuthorized') is not True:
            return _refuse('not_an_authorizing_approval')
        request = intent['request']
        scope = request['scope']
        markdown = scope['markdown']
        if scope.get('complete') is not True or not isinstance(markdown, str):
            return _refuse('scope_incomplete')
        c = _ro_connect(store_path, timeout=5)
        try:
            live = c.execute('SELECT state, revision FROM requests WHERE namespace=? AND id=?',
                             (row[0], body['requestId'])).fetchone()
        finally:
            c.close()
        if live is None or live[0] != LIVE_STATE or live[1] != body['revision']:
            return _refuse('request_withdrawn_or_superseded')
        recorded = body.get('recordedAt')
        from datetime import datetime
        age = time.time() - datetime.fromisoformat(recorded).timestamp()
        if age > MAX_AGE_SECONDS or age < -300:
            return _refuse('receipt_expired')
        approve = (request.get('outcomes') or {}).get('approve')
        grants, restricts = split_scope(markdown)
        restricts += '\n' + '\n'.join(str(x) for x in (request.get('exclusions') or []))
        restricts += '\n' + json.dumps(request.get('limits') or [])
        grants = grants + '\n' + (approve if isinstance(approve, str) else '')
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return _refuse('receipt_store_unavailable')
    if _names_subject(restricts, subject_names):
        return _refuse('subject_excluded_by_scope')
    if not _names_subject(grants, subject_names):
        return _refuse('scope_does_not_name_subject')
    ops = ['diagnose'] + (['service_start'] if _grants_start(grants) else [])
    return dict(verified=True, reason='verified', authorized_operations=ops, operation_id=operation_id,
                request_id=body.get('requestId'), request_revision=body.get('revision'),
                effect='approve', execution_authorized=True,
                note='Authorizes only the listed runners_operate operations on this repair subject, nothing beyond.')


def receipt_tool(args, *, repair, subject_names, owner_profile, store_path):
    if not isinstance(args, dict):
        return _refuse('invalid_request')
    extra = set(args) - TOOL_KEYS
    if extra:
        return _refuse('unknown_field')
    if args.get('repair_id') != repair.get('id'):
        return _refuse('repair_mismatch')
    if repair.get('state') not in ACTIVE_REPAIR_STATES:
        return _refuse('repair_not_active')
    return verify_receipt(args.get('operation_id'), store_path=store_path, owner_profile=owner_profile,
                          subject_names=subject_names)
