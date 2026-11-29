"""Real isolated core store deadline publications; no pytest or consumer TTL."""
from contextlib import ExitStack
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

core = Path(os.environ['HERMES_CORE_SOURCE'])
sys.path.insert(0, str(core))

result = {}
with tempfile.TemporaryDirectory(prefix='hub-model-canonical-', dir=os.environ.get('TMPDIR')) as temp:
    # Bind the process home before core imports can materialize state.
    os.environ.update(HOME=temp, HERMES_HOME=temp, HERMES_KANBAN_HOME=temp + '/board', HERMES_HUB_STATE=temp + '/hub')
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_session_activity as ksa
    from hermes_cli import kanban_session_activity_busy as busy
    from hermes_cli.kanban_db_connect import connect
    from hermes_session_state_collect import collect
    import hermes_session_state_collect as collector
    from hermes_session_state_requests import register_request_provider
    from hermes_session_state_store import SessionStateStore, install
    from hermes_state import SessionDB
    import hermes_state_outcome as outcome
    from tools import process_registry as registry
    from tools import process_registry_results as results

    for kind in ('ci', 'deploy'):
        home = Path(temp) / kind
        root = home / 'board'
        root.mkdir(parents=True)
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, HERMES_HOME=str(home), HERMES_KANBAN_HOME=str(root)))
            stack.enter_context(patch.object(ksa, '_hub_db_path', lambda: None))
            stack.enter_context(patch.object(results, 'get_hermes_home', lambda: home))
            stack.enter_context(patch.object(registry.process_registry, '_running', {}))
            stack.enter_context(patch.object(registry.process_registry, '_finished', {}))
            ksa._reset_cache_for_tests();busy.reset();outcome._reset_hooks_for_tests()
            stack.callback(ksa._reset_cache_for_tests)
            stack.callback(register_request_provider('hub-model-fixture', lambda context: []))
            board = connect(root / 'kanban.db');stack.callback(board.close)
            db = SessionDB(db_path=home / 'state.db');stack.callback(db.close)
            db.create_session('chat', source='desktop')
            clock = SimpleNamespace(now=time.time())
            tick = lambda: clock.now
            stack.enter_context(patch.object(collector, 'time', SimpleNamespace(time=tick)))
            store = SessionStateStore(db, clock=tick, divergence_path=home / 'divergence.jsonl')
            previous=install(store);stack.callback(install, previous);stack.callback(store.stop)
            task = kb.create_task(board, title=f'Canonical {kind} wait', assignee='worker', session_id='chat')
            assert kb.schedule_task(board, task, reason='Waiting for delivery', wake_check='false',
                                    awaiting={'kind': kind, 'ref': 'https://example.test/runs/1'})
            clock.now += 2
            inputs = collect(db, 'chat')
            acquired = inputs['acquired_at']
            # One captured source read; later recomputations do not renew it.
            stack.enter_context(patch.object(store, '_collect', lambda *a, **kw: deepcopy(inputs)))
            fresh = store.recompute('chat')
            assert fresh is not None
            assert fresh['next_change_at'] == math.nextafter(acquired + 60, math.inf)
            clock.now = math.nextafter(acquired + 60, math.inf)
            store.run_once()
            unknown = store.get('chat')
            assert unknown is not None
            assert unknown['rev'] > fresh['rev']
            deadline = unknown['next_change_at']
            assert acquired + 60 < deadline < acquired + 360
            clock.now = deadline
            store.run_once()
            expired = store.get('chat')
            assert expired is not None
            assert expired['rev'] > unknown['rev']
            assert 'source expired' in expired['cards'][f'default/{task}']['detail']
            result[kind] = {'fresh': fresh, 'unknown': unknown, 'expired': expired, 'task': task,
                            'now': acquired, 'deadline': deadline}
print(json.dumps(result))
