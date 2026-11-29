"""Shared real source scenarios through the canonical collector and reducer only.

Own fixture: source IO is substituted, never classification or publication shape.
The shared scenario runner and original mods golden generator stay untouched.
"""
from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

MODS = Path(__file__).resolve().parents[4]
CORE = Path(os.environ['HERMES_CORE_SOURCE'])
sys.path.insert(0, str(CORE))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run():
    shared = load('_canonical_shared_scenarios', CORE / 'tests/hermes_state/session_state_v2_fixtures.py')
    # Only use the existing request factory, not its retired Feed/model producer.
    requests = load('_canonical_request_factory', MODS / 'plugins/session-panel/tests/session_state_v2_fixtures.py')
    import hermes_state_outcome as outcome
    from hermes_session_state_collect import collect
    from hermes_session_state_reducer import reduce
    from hermes_session_state_graph import collect_graph

    data = shared.load_scenarios()
    result = {'now': data['now'], 'coverage': [], 'cases': {}}
    original_refresh, original_board = outcome.refresh_outcome, shared._board
    for raw in data['scenarios']:
        captured = {}

        def board(conn, *args):
            original_board(conn, *args)
            captured['conn'] = conn

        def refresh(sid, trigger, *, db, **kwargs):
            previous = original_refresh(sid, trigger, db=db, **kwargs)
            # Snapshot IO seam: the scenario owns a real SQLite board, including
            # genuine lifecycle chronology. No synthetic graph/status is supplied.
            def graph(cards, paths, gateway):
                with patch('hermes_session_state_graph._snapshot', return_value=captured['conn']):
                    return collect_graph(cards, {'default': Path(db.db_path).parent / 'board.db'}, gateway)

            card = shared.materialize_case(raw, data).get('card')
            events = [dict(row) for row in captured['conn'].execute('SELECT * FROM task_events ORDER BY id')]
            shown = [requests.presented_request(card, events, Path(db.db_path).parent)] if card and card.get('human_request') else []
            from hermes_cli import kanban_session_activity as ksa
            listed = ksa.session_outcome_tasks
            def history(ids, statuses, **options):
                if card and card['status'] == 'done' and 'done' in statuses:
                    local = deepcopy(card)
                    # Local listed-reader rows have no remote gateway marker.
                    local.pop('gateway', None)
                    return [local]
                return listed(ids, statuses, **options)
            with patch('hermes_session_state_graph.collect_graph', side_effect=graph), patch(
                    'hermes_session_state_requests.collect_requests', return_value=(shown, {})), patch.object(
                    ksa, 'session_outcome_tasks', side_effect=history):
                inputs = collect(db, sid, trigger=trigger)
            inputs['gateway_aliases'] = ['install:fixture-owner']
            state = reduce(inputs, now=data['now']).to_dict()
            # Store publication metadata, normally assigned by SessionStateStore.
            state['rev'] = 1
            state['computed_at'] = data['now']
            captured.update(object=state, requests=inputs['requests'])
            return previous

        with patch.object(shared, '_board', side_effect=board), patch.object(outcome, 'refresh_outcome', side_effect=refresh):
            source = shared.run_case(raw, data)
        result['coverage'].append(raw['id'])
        result['cases'][raw['id']] = {**captured, 'source': source}
        del result['cases'][raw['id']]['conn']
    return result


with tempfile.TemporaryDirectory(prefix='canonical-shared-home-', dir=os.environ.get('TMPDIR')) as home:
    os.environ['HOME'] = home
    os.environ['HERMES_HOME'] = str(Path(home) / '.hermes')
    with redirect_stdout(sys.stderr):
        output = run()
print(json.dumps(output, sort_keys=True))
