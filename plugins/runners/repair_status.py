"""Collector-only core bridge: status reads, never runtime lookup or dispatch.

SessionDB/StartStore may initialize their additive schema; status itself only
reads canonical durable state. A missing owner database is not a terminal receipt.
"""
from contextlib import contextmanager
from pathlib import Path


class _NoRuntime:
    def check_supported(self, owner):
        raise NotImplementedError('collector_status_only')

    def schedule(self, row, intent, finish):
        raise NotImplementedError('collector_status_only')


class StatusOnlyCore:
    """Expose only registration and authoritative status, not start/claim/finish."""
    def __init__(self, db, gateway_id, profile):
        try:
            from tui_gateway.session_start_requests import StartStore, StartService
        except ImportError as exc:
            raise RuntimeError('repair_core_unavailable') from exc
        self.gateway_id, self.profile = gateway_id, profile
        self.store = StartStore(db)
        self._service = StartService(self.store, _NoRuntime())

    def _check(self, owner):
        if (owner.gateway_id, owner.profile) != (self.gateway_id, self.profile):
            raise ValueError('owner_conflict')

    def register(self, owner, namespace, resolver):
        self._check(owner)
        return self._service.register(owner, namespace, resolver)

    def status(self, owner, namespace, request_id):
        self._check(owner)
        return self._service.status(owner, namespace, request_id)


@contextmanager
def repair_reconciler(service):
    """Open the owner's canonical session store only when a repair needs status.

    Empty repair ledgers and inventory/verification collection need no legacy
    session-start API. Missing receipts still fail closed when actually queried.
    """
    from .repairs import RepairService, core_gateway_id

    profile = service.config['owner_profile']
    db = None
    core = None
    repairs = None
    try:
        authority = core_gateway_id()
        def factory(requested):
            nonlocal db, core
            if requested != profile:
                raise ValueError('owner_conflict')
            if core is None:
                # The retired ledger is not Aurora authority. Never open a local
                # state.db (even a stale existing one) for canonical CP repairs.
                if repairs is not None and repairs._cp is not None:
                    raise RuntimeError('repair_core_unavailable')
                # Resolve the optional reader BEFORE a deprecated SessionDB can
                # create/migrate anything. Current core removed this API.
                try:
                    from tui_gateway.session_start_requests import StartStore
                except ImportError as exc:
                    raise RuntimeError('repair_core_unavailable') from exc
                from hermes_cli.profiles import get_profile_dir
                from hermes_state import SessionDB
                path = Path(get_profile_dir(profile)) / 'state.db'
                if not path.is_file():
                    raise RuntimeError('repair_session_store_unavailable')
                db = SessionDB(db_path=path)
                core = StatusOnlyCore(db, authority, profile)
            return core

        repairs = RepairService(service, core_factory=factory, core_gateway=authority)
        yield repairs
    finally:
        try:
            if repairs is not None:
                repairs.close()
        finally:
            if db is not None:
                db.close()
