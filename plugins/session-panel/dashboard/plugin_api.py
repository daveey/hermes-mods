"""Session-panel feed API, mounted at /api/plugins/session-panel (see feed.py and ../README.md).

POST /changes {sessions, since, epoch} -> {feed, profile, epoch, rev, reset, bundles}: watch these chats, catch up.
Pushes: `plugin.session-panel.changed` {feed, profile, epoch, prev, rev, bundles | heartbeat} on the gateway stream.
GET /status: the feed's revision, watched chats, failures and last recompute time.

The feed is launch-profile scoped; other profiles return profile_unsupported.
Production starts on the serving process, never by computing on a request.
"""
from __future__ import annotations

# Compatibility facade. The dashboard loads this file under arbitrary module names,
# and mounted routes, saved lifecycle entries, and callers patch its globals.
# Execute the cohesive implementation units in THIS generation's namespace: normal
# import/re-export would give functions a second, stale copy of mutable state and
# break monkeypatches, authorization injection, and transactional producer reload.
# Keep __file__/__name__ unchanged for sibling paths, dataclasses, and model types.
# Do not cache bytecode: reload must see same-size, same-timestamp source changes.
from pathlib import Path as _ComponentPath

_API_COMPONENTS = (
    'api_bootstrap.py',
    'api_reader_support.py',
    'api_card_details.py',
    'api_readers.py',
    'api_serialization.py',
    'api_aurora.py',
    'api_lifecycle.py',
    'api_watch.py',
    'api_producer.py',
    'api_routes.py',
    'api_working_session.py',
)

# Preserve the monolith's syntax-failure boundary: reject ALL source before any
# component can install a RESTART callback or start a publication worker.
_component_code = []
for _component_name in _API_COMPONENTS:
    _component_path = _ComponentPath(__file__).with_name(_component_name)
    _component_code.append(compile(_component_path.read_bytes(), str(_component_path), 'exec'))
for _code in _component_code:
    exec(_code, globals())
del _code, _component_code, _component_name, _component_path, _ComponentPath
