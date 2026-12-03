"""Real ledger -> session-outcome provider -> core refresh -> panel snapshots."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import pytest

QUESTION = 'Which release region should we use?'
ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def snapshots():
    core = Path(os.environ.get('HERMES_CORE_SOURCE') or Path.home() / '.hermes/hermes-agent')
    if not (core / 'hermes_state_outcome.py').exists():
        return {}
    sys.path.insert(0, str(core))
    import hermes_state_outcome as so
    from hermes_state import SessionDB
    panel = load('control_question_panel', ROOT / 'session-panel/model.py')
    plugin = load('control_question_outcome', ROOT / 'session-outcome/__init__.py')
    with tempfile.TemporaryDirectory(prefix='control-question-') as home, pytest.MonkeyPatch.context() as mp:
        mp.setenv('HERMES_HOME', home)
        for key in tuple(os.environ):
            if key.startswith(('HERMES_AURORA_', 'HERMES_CONTROL_PLANE_', 'HERMES_CP_')):
                mp.delenv(key, raising=False)
        mp.setenv('HERMES_AURORA_PRIMARY', '0')
        mp.setenv('HERMES_AURORA_KANBAN', '0')
        from hermes_cli import kanban_origin
        mp.setattr(kanban_origin, 'gateway_names', lambda: ('local',))
        plugin.PLUGINS = ROOT
        us = plugin._user_steps()
        mp.setattr(us, 'server_owner', lambda sid: dict(gatewayId='local', profile='default', storedSessionId=sid))
        mp.setattr(us, 'lineage', lambda sid, *args: [sid])
        so._reset_hooks_for_tests()
        so.register_outcome_provider('control-question-real-ledger', plugin.provider)
        db = SessionDB(db_path=Path(home) / 'state.db')
        try:
            db.create_session('chat', source='desktop')
            db.append_message('chat', role='user', content='Prepare the release')
            db.append_message('chat', role='assistant', content='I need a region before continuing.')
            step = us.add_step('chat', QUESTION, ['Europe', 'North America'])
            cases = {}
            def capture(name, requests):
                outcome = so.refresh_outcome('chat', 'manual', db=db)
                now = time.time()
                bundle = dict(computed_at=now, session='chat', gateway='local', profile='default',
                              tasks=[], requests=requests, outcome_json=outcome)
                cases[name] = dict(bundle=bundle, now=now, model=panel.reduce_panel(bundle, now=now, wire=True))
            capture('ledger_only', [])
            store = us.ActionStore()
            owner = us.server_owner('chat')
            request = store.migrate_step(owner, step)
            capture('mirror_missing', [])
            capture('mirrored', [request])
            store.decide(owner, dict(requestId=request['requestId'], expectedRevision=1,
                choiceId=request['choices'][0]['id'], revisionText=request['choices'][0]['label'],
                idempotencyKey='control-question-answer'))
            request = store.get(owner, request['requestId'])
            capture('pending_answer', [request])
            return cases
        finally:
            db.close()
            so._reset_hooks_for_tests()


if __name__ == '__main__':
    print(json.dumps(snapshots()))
