"""A remote card with no handoff shows its latest comment in the close-out brief (self-heal agent-a679e846ca).

A close-out brief listed an archived remote incident card as `handoff: (no handoff)`. The card's latest comment held
the user's decision that closed it ("Close scoped": the Gmail/Astra proof withdrawn), so the brief gave the close-out
turn nothing to cite, and the coach's report_only judge failed the honest reply twice. Remote rows (origin, shepherd,
shadow) carry no comments; the hub replica's task record does (`last_comments`, newest last).
"""
import json
import sqlite3
import time

from test_closeout import plugin, core

DECISION = ("Close scoped: Gmail delivery and Astra attribution proof is withdrawn; archive the incident without it. "
            + "x" * 400)


def _remote(**kw):
    card = {'id': 't_7e2ee45c', 'status': 'archived', 'title': 'BB model-balancing incident', 'summary': None,
            'remote': True, 'stale': False, 'via': 'shepherd', 'unfinished': False, 'gateway': 'hub',
            'profile': 'default', 'board': 'default', 'key': 'hub/default/default/t_7e2ee45c'}
    card.update(kw)
    return card


def test_prompt_renders_latest_comment_for_remote_card_without_handoff():
    key = 'hub/default/default/t_7e2ee45c'
    card = _remote(last_comment={'author': 'hub:gw:macbook', 'at': 1794441600, 'body': DECISION})
    prompt = core.closeout_prompt({'batch': [key]}, {key: card}, now=1794500000)
    assert 'latest comment' in prompt and 'Close scoped' in prompt, prompt
    assert '(no handoff)' not in prompt
    assert 'hub:gw:macbook' in prompt and '2026-11-' in prompt  # who and when: the turn cites it
    line = next(l for l in prompt.splitlines() if 'latest comment' in l)
    assert len(line.split('latest comment', 1)[1]) <= 380  # head only (300 chars of body)


def test_prompt_keeps_no_handoff_without_comments_and_prefers_the_handoff():
    key = 'hub/default/default/t_7e2ee45c'
    assert '(no handoff)' in core.closeout_prompt({'batch': [key]}, {key: _remote()}, now=1794500000)
    done = _remote(summary='Fixed it.', last_comment={'author': 'x', 'at': 1, 'body': 'old note'})
    prompt = core.closeout_prompt({'batch': [key]}, {key: done}, now=1794500000)
    assert 'handoff: Fixed it.' in prompt and 'latest comment' not in prompt


# ---- the real prompts: pre_llm_call and the wake tick fill the latest comment (mutants C5-C7 of 2910162d) -------
KEY = 'hub/default/default/t_7e2ee45c'
