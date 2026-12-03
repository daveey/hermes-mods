"""Collector-only core bridge: status reads, never runtime lookup or dispatch.

Legacy ``tui_gateway.session_start_requests`` and local ``state.db`` repair
session status fallbacks are retired; callers fail closed with
``repair_core_unavailable`` when a repair status lookup is requested.
"""
from contextlib import contextmanager


@contextmanager
def repair_reconciler(service):
    """Fail closed if repair status lookup is invoked; empty ledgers never fail."""
    from .repairs import RepairService, core_gateway_id

    profile = service.config['owner_profile']
    repairs = None
    try:
        authority = core_gateway_id()

        def factory(requested):
            if requested != profile:
                raise ValueError('owner_conflict')
            raise RuntimeError('repair_core_unavailable')

        repairs = RepairService(service, core_factory=factory, core_gateway=authority)
        yield repairs
    finally:
        if repairs is not None:
            repairs.close()
