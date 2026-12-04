"""Read-only adapters for the panel reducer's extra inputs. Canonical ask
reconciliation belongs to source admission, not presentation reads.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
import threading
from pathlib import Path

log = logging.getLogger('session-panel')
_LOCK = threading.RLock()


def _obj(value):
    if isinstance(value, dict):
        return value
    try:
        value = json.loads(value or '{}')
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def read(reader, session, lineage):
    out = {'outcome_json': None, 'requests': [], 'subagents': [], 'processes': [],
           'rentals': [], 'input_errors': []}
    home = reader.state_db().parent
    profile = home.name if home.parent.name == 'profiles' else 'default'
    try:
        canonical = reader.decision_inputs(session, lineage)
    except Exception as exc:
        out['input_errors'].append('session decisions unavailable')
        log.debug('panel canonical requests unavailable', exc_info=True)
    else:
        out['requests'] = canonical['requests']
        out['outcome_json'] = canonical.get('outcome_json')
    out['profile'] = profile
    out['profile'], out['gateway'] = reader._aurora_profile_gateway()
    try:
        from hermes_cli.install_identity import get_install_id
        install = get_install_id()
    except Exception:
        install = None
    out['gateway_aliases'] = [f'install:{install}'] if install else []
    # Reuse the rentals API's shared service/snapshot, not another cloud collector.
    try:
        name = '_session_panel_rentals_api'
        with _LOCK:
            api = sys.modules.get(name)
            if api is None:
                path = Path(__file__).resolve().parents[1] / 'compute-rentals' / 'dashboard' / 'plugin_api.py'
                spec = importlib.util.spec_from_file_location(name, path)
                assert spec is not None and spec.loader is not None
                api = importlib.util.module_from_spec(spec)
                sys.modules[name] = api
                try:
                    spec.loader.exec_module(api)
                except BaseException:
                    sys.modules.pop(name, None)
                    raise
        service = api._plugin().get_service()
        for sid in lineage:
            inventory = service.inventory(session_id=sid, profile=profile, refresh=False)
            for machine in inventory.get('machines') or []:
                if any(o.get('gateway_id') == inventory.get('gateway_id') and o.get('profile') == profile and o.get('session_id') == sid for o in machine.get('ownership') or []):
                    out['rentals'].append({**machine, 'id': machine['key'], 'title': machine.get('display_name') or machine.get('provider_id') or 'machine'})
    except Exception:
        out['input_errors'].append('rentals unavailable')
        log.debug('panel rentals unavailable', exc_info=True)
    return out
