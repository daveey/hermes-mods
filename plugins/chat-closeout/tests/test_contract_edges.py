"""Watchdog classification and successful turn evidence."""
import pytest
from test_closeout import plugin, core

DAY = 86400
OK_TURN = [{"role": "assistant", "content": "Delivered.", "finish_reason": "stop"}]
FAILED_TURN = [{"role": "assistant", "content": "Partial reply", "finish_reason": "length"}]


def wd_run(cards, now, mono, posts):
    return plugin.watchdog_tick(now=now, mono=mono, unseen={}, force=True,
                                post=lambda title, body, key: posts.append((title, body, key)),
                                read=lambda ids: {k: v for k, v in cards.items() if k in ids})


@pytest.fixture
def wd(tmp_path, monkeypatch):
    led = core.Ledger(tmp_path / 'ledger.db')
    monkeypatch.setattr(plugin, 'ledger', lambda: led)
    monkeypatch.setattr(plugin, 'resolve_card', lambda key, res: True)
    plugin._state.clear()
    return led


K = 'hub/default/build/t_x'
UNSETTLED_DONE = [
    {'status': 'done', 'remote': True, 'stale': False, 'unfinished': False, 'via': 'origin'},           # no binding
    {'status': 'done', 'remote': True, 'stale': False, 'unfinished': True, 'via': 'origin',
     'binding_id': 'b-1'},
    {'status': 'archived', 'remote': True, 'stale': False, 'unfinished': True, 'via': 'shepherd'},
]


@pytest.mark.parametrize('card', UNSETTLED_DONE, ids=['origin-unbound', 'origin-unfinished', 'shepherd-unfinished'])
def test_finished_but_unsettled_remote_row_is_stuck(wd, card):
    posts = []
    wd.write('chat', batch=[K], open=[])
    wd_run({K: card}, 1000, 0, posts)
    assert wd_run({K: card}, 1000 + DAY, DAY, posts) == ['chat-closeout:stuck:chat:1000']
    assert K in posts[0][1]


def test_finished_unsettled_next_to_working_card_is_not_stuck(wd):
    posts = []
    cards = {K: UNSETTLED_DONE[0], 'default/t_run': {'status': 'running'}}
    wd.write('chat', batch=list(cards), open=[])
    for n in range(3):
        wd_run(cards, 1000 + n * DAY, n * DAY, posts)
    assert posts == []


@pytest.mark.parametrize('card', [
    {'status': 'blocked', 'block_kind': 'needs_input'},
    {'status': 'blocked', 'remote': True, 'stale': False, 'unfinished': True, 'via': 'shepherd',
     'block_kind': 'needs_input'},
], ids=['local-ask', 'shepherd-ask'])
def test_covered_human_ask_is_resting(wd, card):
    posts = []
    wd.write('chat', batch=[K], open=[], covered=[K])
    for n in range(3):
        wd_run({K: card}, 1000 + n * DAY, n * DAY, posts)
    assert posts == []


@pytest.mark.parametrize('history,ok', [
    (OK_TURN, True),
    (FAILED_TURN, False),
    ([{'role': 'assistant', 'content': 'x', 'finish_reason': 'stop', 'tool_calls': [{'id': '1'}]}], False),
    ([{'role': 'assistant', 'content': '  ', 'finish_reason': 'stop'}], False),
    ([{'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}], 'finish_reason': 'end_turn'}], True),
    ([{'role': 'assistant', 'content': 'x', 'finish_reason': 'stop', 'display_kind': 'commentary'}], False),
    ([{'role': 'user', 'content': 'x'}], False),
    (None, True),                                            # an older core passes no history: previous behaviour
], ids=['stop', 'length', 'tool-calls', 'blank', 'blocks-end-turn', 'commentary', 'no-reply', 'no-history'])
def test_turn_success_rule(history, ok):
    assert plugin._turn_succeeded(history) is ok
