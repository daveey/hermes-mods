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
    panel = load('control_question_panel', ROOT / 'session-panel/model.py')
    aa = load('control_question_aurora_asks', ROOT / 'session-panel/aurora_asks.py')
    now = time.time()
    owner = {'gatewayId': 'local', 'profile': 'default', 'storedSessionId': 'chat'}

    def make_status(kind, choices, *, reason_codes, item_state='open', request_ref=None):
        stripe = {'decision': 'stuck', 'waiting': 'waiting'}[kind]
        item = {'id': 'step', 'question': QUESTION, 'state': item_state, 'choices': choices}
        if request_ref is not None:
            item['request_ref'] = request_ref
        return {
            'kind': kind,
            'status': {
                'status_version': 1,
                'revision': 1,
                'generation': 3,
                'kind': kind,
                'identity': {'session_id': 'chat', 'gateway': 'local', 'profile': 'default', 'owner_epoch': 'epoch'},
                'coverage': {'state': 'complete', 'reasons': []},
                'presentation': {'stripe': stripe, 'reason_codes': reason_codes},
                'items': [item],
            },
        }

    raw_ask = {
        'id': 'ask-region-1',
        'session_id': 'chat',
        'question': QUESTION,
        'ask_kind': 'decision',
        'state': 'open',
        'choices': [
            {'id': 'answer-0', 'label': 'Europe', 'effect': 'answer'},
            {'id': 'answer-1', 'label': 'North America', 'effect': 'answer'},
            {'id': 'answer-2', 'label': 'Asia', 'effect': 'answer'},
        ],
    }
    request = aa.to_panel_request(raw_ask, session_id='chat', profile='default', gateway='local')
    request['owner'] = dict(owner)
    request['requestId'] = 'ask-region-1'
    request['ask_id'] = 'ask-region-1'

    def capture(outcome, requests):
        bundle = dict(computed_at=now, session='chat', gateway='local', profile='default',
                      tasks=[], requests=requests, outcome_json=outcome)
        return dict(bundle=bundle, now=now, model=panel.reduce_panel(bundle, now=now, wire=True))

    two_choices = [{'label': 'Europe'}, {'label': 'North America'}]
    three_choices = [{'label': 'Europe'}, {'label': 'North America'}, {'label': 'Asia'}]
    ref = {'request_id': request['requestId'], **owner}
    return {
        'ledger_only': capture(make_status('decision', two_choices, reason_codes=['human_ask']), []),
        'mirror_missing': capture(make_status('decision', three_choices, reason_codes=['human_ask'], request_ref=ref), []),
        'mirrored': capture(make_status('decision', three_choices, reason_codes=['human_ask'], request_ref=ref), [request]),
        'pending_answer': capture(make_status('waiting', three_choices, reason_codes=[], item_state='answered', request_ref=ref), [{**request, 'state': 'resolved', 'resolution': {'choiceId': 'answer-0', 'revision': 1}}]),
    }


if __name__ == '__main__':
    print(json.dumps(snapshots()))
