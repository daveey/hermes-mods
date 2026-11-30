"""Look up existing native card decisions without copying their scope or owner."""
import importlib.util
import json
import re
import sqlite3
from pathlib import Path


def request_for(mirror, owner, target):
    core = mirror.core
    fields = ('ownerGateway', 'ownerProfile', 'board', 'task')
    core._object(target, fields)
    if any(not isinstance(target[k], str) or not re.fullmatch('[A-Za-z0-9_.-]+', target[k]) for k in fields):
        raise core.ActionError('Invalid remote card identity')
    try:
        local_gateway = mirror.remote.gateway()
    except (OSError, ImportError) as exc:  # hub view/courier identity unavailable: same 409 as the remote path
        raise core.ActionError('Remote ask unavailable; retry native lookup, not an ad-hoc copy', 409) from exc
    if target['ownerGateway'] != local_gateway:
        return mirror.remote.request_for(owner, target)
    if target['ownerProfile'] != owner['profile']:
        raise core.ActionError('Current linked local ask unavailable on this profile', 409)
    try:
        return _local_request_for(mirror, owner, target)
    except (sqlite3.Error, OSError) as exc:
        raise core.ActionError('Local ask unavailable; retry native lookup, not an ad-hoc copy', 409) from exc


def _local_request_for(mirror, owner, target):
    core = mirror.core
    mirror.reconcile(owner)
    rows = mirror.views([owner], include_withdrawn=False)
    spec = importlib.util.spec_from_file_location('native_linked_release', Path(__file__).with_name('linked_release.py'))
    linked = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(linked)
    rows += linked.requests(core, mirror.store, core.home(), [owner], presenter=mirror)[owner['storedSessionId']]
    found = {}
    for row in rows:
        original_owner = row.get('owner') or {}
        binding = mirror.binding(original_owner, row['requestId'])
        if not binding or binding['board'] != target['board'] or binding['task'] != target['task']:
            continue
        frozen = json.loads(binding['snapshot'])
        if frozen.get('remote') or row['state'] != 'open' or row.get('resolution'):
            continue
        # A chat-edited request is no longer the producer's native scope.
        current = mirror.store.get(original_owner, row['requestId'])
        if current != json.loads(binding['request']):
            continue
        snap = mirror._read_snapshot(binding['board'], binding['task'], original_owner, presentation=False)
        if not mirror._matches_snapshot(snap, binding['snapshot']):
            continue
        found[row['requestId']] = current
    if len(found) != 1:
        raise core.ActionError('No unique undecided native local ask; do not publish a substitute', 409)
    return next(iter(found.values()))
