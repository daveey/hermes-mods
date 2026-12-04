"""Read-only adapters for canonical asks and owned rental inventory."""
from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from pathlib import Path

log = logging.getLogger('session-panel')
_LOCK = threading.RLock()


def read(reader, session, lineage):
    out = {'outcome_json': None, 'requests': [], 'subagents': [], 'processes': [],
           'rentals': [], 'input_errors': []}
    home = reader.state_db().parent
    profile = home.name if home.parent.name == 'profiles' else 'default'
    explicit = getattr(reader, 'home_context', None) is not None
    try:
        canonical = reader.decision_inputs(session, lineage)
    except Exception as exc:
        if explicit:
            if not reader.is_home_adapter_unavailable(exc, 'user_steps'):
                raise
            # Keep home-local facts, but never certify missing asks as a
            # successful empty capture. The reducer renders unknown with this
            # machine-visible input error; direct ask reads still refuse.
            out['input_errors'].append('aurora asks unavailable: explicit-home user_steps adapter unavailable')
        else:
            out['input_errors'].append('aurora asks unavailable')
        log.debug('panel canonical requests unavailable', exc_info=True)
    else:
        out['requests'] = canonical['requests']
        out['outcome_json'] = canonical.get('outcome_json')
    out['profile'] = profile
    if explicit:
        ident = reader._home_identity()
        out['gateway'] = ident.get('gateway') or ''
        install = ident.get('install_id')
        out['gateway_aliases'] = [f'install:{install}'] if install else []
        out['input_errors'].append('rental inventory adapter unavailable')
    else:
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

