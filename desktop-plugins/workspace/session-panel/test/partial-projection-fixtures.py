"""Portable real partial-projector/reducer inputs; no live core or source reads."""
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'plugins/session-panel/dashboard' / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def cases():
    feed = load('_partial_dom_feed', 'feed.py')
    result = {}
    for name, status in [('partial_known', 'scheduled'), ('partial_empty', None), ('partial_stale', 'blocked')]:
        row = {
            'id': 't_aaaaaa1',
            'title': 'Known partial work',
            'status': status,
            'session_id': 'chat',
            'gateway': 'gateway',
            'profile': 'default',
            'board': 'default',
        }
        if name == 'partial_stale':
            row = {**row, 'stale': True, 'partial_source_unknown': True}
        tasks = [row] if status else []
        done = [row] if status else []
        cards = (
            {'t_aaaaaa1': {'board': 'default', 'detail': {'task': row, 'links': {'parents': []}, 'events': []}}}
            if status else {}
        )
        errors = ['remote board scope unavailable']
        if name == 'partial_stale':
            errors.append('gateway board scope unavailable')
        inputs = {
            'outcome_json': {},
            'requests': [],
            'subagents': [],
            'processes': [],
            'rentals': [],
            'input_errors': errors,
        }
        bundle = feed.panel_bundle(
            'chat', ['chat'], tasks, done, cards,
            computed_at=990.0, computed_seq=1, canonical_seq=1, inputs=inputs,
        )
        result[name] = {'model': bundle['model'], 'now': 1000.0, 'status': status}
    return result


if __name__ == '__main__':
    print(json.dumps(cases()))
