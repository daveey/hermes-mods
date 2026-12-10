"""Canonical repository names for config generation and rename reconciliation.

Only a 301 to GitHub's numeric repository metadata endpoint is admissible.
Never follow Location, arbitrary response URLs, or redirects in the HTTP client.
"""
import re


class CanonicalError(ValueError):
    pass


def canonical_repository(name, get):
    """Return canonical full_name using at most two injected GETs (no mutation)."""
    from .providers.github_actions import GitHubActions
    if not GitHubActions._name(name, 2):
        raise CanonicalError('invalid_repository')
    response = get('/repos/' + name)
    repo_id = None
    if response.status == 301:
        url = response.body.get('url') if type(response.body) is dict else None
        match = re.fullmatch(r'https://api\.github\.com/repositories/([1-9][0-9]*)', url or '') if isinstance(url, str) else None
        if not match:
            raise CanonicalError('unsafe_repository_redirect')
        repo_id = int(match[1])
        response = get('/repositories/' + match[1])
    if response.status != 200 or type(response.body) is not dict:
        raise CanonicalError('repository_lookup_failed')
    body = response.body
    if type(body.get('id')) is not int or body['id'] <= 0 or (repo_id is not None and body['id'] != repo_id):
        raise CanonicalError('repository_identity_mismatch')
    if not GitHubActions._name(body.get('full_name'), 2):
        raise CanonicalError('invalid_repository')
    return body['full_name']


def repoint_scopes(config, names):
    """Copy names by stable scope ID, fail closed on duplicate destinations.

    Does not change IDs, permissions, bindings, targets, or workflow allowlists.
    Callers must reconcile any separate job allowlists before applying a rename.
    """
    from copy import deepcopy
    from .providers.github_actions import GitHubActions
    from .config import normalize
    candidate = deepcopy(config)
    for scope in candidate['scopes']:
        if scope['id'] in names:
            if scope['kind'] != 'repository' or not GitHubActions._name(names[scope['id']], 2):
                raise CanonicalError('invalid_repository')
            scope['name'] = names[scope['id']]
    return normalize(candidate)


def fleet_capacity(value):
    """Validate the CP projection without recreating admission or capacity math.

    Counts belong to one CP snapshot. Registry metadata and card details may be
    fetched separately for display, but must never replace these fields.
    """
    totals = ('online_worker_slots', 'total_busy_slots', 'total_schedulable_slots',
              'total_free_schedulable_slots', 'unmatched_ready_cards')
    fields = ('max_slots', 'busy_slots', 'schedulable_slots',
              'free_schedulable_slots', 'waiting_ready_cards')
    if (not isinstance(value, dict) or value.get('schema_version') != 'fleet-capacity/v1'
            or value.get('complete') is not True or not isinstance(value.get('workers'), list)
            or any(type(value.get(k)) is not int or value[k] < 0 for k in totals)):
        raise RuntimeError('fleet_capacity_unavailable')
    reasons = value.get('unmatched_ready_by_reason')
    if (not isinstance(reasons, dict)
            or any(not isinstance(k, str) or type(v) is not int or v <= 0 for k, v in reasons.items())
            or sum(reasons.values()) != value['unmatched_ready_cards']):
        raise RuntimeError('fleet_capacity_unavailable')
    ids = set()
    for row in value['workers']:
        if (not isinstance(row, dict) or not isinstance(row.get('worker_id'), str)
                or not row['worker_id'] or row['worker_id'] in ids
                or not isinstance(row.get('status'), str)
                or any(type(row.get(k)) is not int or row[k] < 0 for k in fields)
                or (row.get('trouble_reason') is not None and not isinstance(row['trouble_reason'], str))):
            raise RuntimeError('fleet_capacity_unavailable')
        ids.add(row['worker_id'])
    return value
