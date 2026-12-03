"""Shared owner-qualification helpers for PanelModel and canonical status projections."""
from __future__ import annotations


def gateway_aliases(bundle) -> frozenset[str]:
    """The serving gateway's own names (board name + install owner id). Never equates a foreign one."""
    if not isinstance(bundle, dict) or not bundle.get('gateway'):
        return frozenset()
    return frozenset(g for g in [bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])] if g)


def matches_status_identity(status, bundle, same_gateway=None) -> bool:
    """True when a canonical status envelope's identity matches the panel bundle's session/profile/gateway."""
    if not isinstance(status, dict):
        return False
    ident = status.get('identity')
    if not isinstance(ident, dict):
        return False
    if not isinstance(bundle, dict):
        return True
    if bundle.get('session') and ident.get('session_id') != bundle['session']:
        return False
    if bundle.get('profile') and ident.get('profile') != bundle['profile']:
        return False
    gateways = gateway_aliases(bundle) if same_gateway is None else same_gateway
    if gateways and ident.get('gateway') not in gateways:
        return False
    return True


def matches_owner(coords, ident, same_gateway=frozenset()) -> bool:
    """True when a row/card's gateway and profile do not contradict the target owner identity."""
    if not isinstance(coords, dict) or not isinstance(ident, dict):
        return True
    row_gw = coords.get('gateway') or ''
    ident_gw = ident.get('gateway') or ''
    if row_gw and ident_gw and row_gw != ident_gw and not (
        same_gateway and row_gw in same_gateway and ident_gw in same_gateway
    ):
        return False
    row_prof = coords.get('profile') or ''
    ident_prof = ident.get('profile') or ''
    if row_prof and ident_prof and row_prof != ident_prof:
        return False
    return True
