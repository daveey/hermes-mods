"""A board-lane pass reads local card membership once per board and status set, not once per chat.

On the hub a 16-chat pass called core's membership selector 340 times (~4,000 statements, 18% of the serve's
sampled thread time sat in `_session_tasks`). The pass now reads every chat's (session, card) pairs once and derives
each lineage's answer; these tests hold that answer to the per-lineage selector exactly (order and `via`)."""
import itertools
import sqlite3

import pytest

from test_core_readers import api, board, kanban_db  # noqa: F401  (fixtures)
from test_reader_batch import graph, stable  # noqa: F401  (fixture)


SESSIONS = [f'S{i}' for i in range(6)]


def unclocked(value):
    """`stable` minus the evidence expiry, which core stamps from the read's own clock."""
    if isinstance(value, dict):
        return {k: unclocked(v) for k, v in stable(value).items() if k not in ('valid_until', 'age_seconds')}
    if isinstance(value, (list, tuple)):
        return [unclocked(v) for v in value]
    return value


@pytest.fixture
def mixed(graph, board, monkeypatch):
    """The graph board plus cards created by, link-created for and subscribed by different chats, in every listed and
    terminal status, and a two-chat lineage (S5's parent is S4)."""
    from hermes_cli import kanban_origin, profiles
    r, local, remote, ksa = graph
    path, c = board
    monkeypatch.setattr(kanban_origin, 'gateway_names', lambda *a, **k: ('local-test',))
    monkeypatch.setattr(profiles, 'get_active_profile_name', lambda *a, **k: 'default')
    statuses = ('ready', 'running', 'todo', 'blocked', 'triage', 'scheduled', 'done', 'archived')
    cards = []
    for i in range(24):
        creator = SESSIONS[i % 5] if i % 7 else None
        cid = kanban_db.create_task(c, title=f'Mixed {i}', session_id=creator, initial_status='running')
        c.execute('UPDATE tasks SET status=? WHERE id=?', (statuses[i % len(statuses)], cid))
        cards.append(cid)
    links = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_chat_links'").fetchone()
    for i, cid in enumerate(cards):
        # Subscriptions from other chats (and some from the creator itself), out of creation order.
        for j in (i * 5 % 6, (i + 3) % 6):
            c.execute("INSERT INTO kanban_notify_subs (task_id, platform, chat_id, created_at) VALUES (?, 'tui', ?, ?)",
                      (cid, SESSIONS[j], 100 - i))
        if links and i % 3 == 0:
            c.execute('INSERT INTO task_chat_links (uid, task_id, chat_gateway, chat_profile, chat_session, kind, '
                      "released, created_at) VALUES (?, ?, 'local-test', 'default', ?, 'created', 0, 1)",
                      (f'u{i}', cid, SESSIONS[(i + 1) % 6]))
    c.commit()
    with sqlite3.connect(path.parent / 'state.db') as state:
        state.executemany('INSERT OR IGNORE INTO sessions VALUES (?, NULL)', [(s,) for s in SESSIONS])
        state.execute("UPDATE sessions SET parent_session_id='S4' WHERE id='S5'")
    ksa._reset_cache_for_tests()
    return r, cards, ksa, path, c


def _statuses(ksa):
    listed = tuple(ksa.LISTED_STATUSES)
    return listed, listed + ('done', 'archived')


def test_lineage_members_equal_the_per_lineage_selector_in_order_and_via(mixed, api):
    from hermes_cli.kanban_session_outcome_tasks import select_listed_local_tasks, select_listed_local_task_set
    r, cards, ksa, path, c = mixed
    c.row_factory = sqlite3.Row
    lineages = [list(x) for n in (1, 2, 3) for x in itertools.combinations(SESSIONS + ['absent'], n)]
    union = list(dict.fromkeys(i for lineage in lineages for i in lineage))
    compared = 0
    for statuses in _statuses(ksa):
        pairs = select_listed_local_task_set(c, union, statuses, strict=False)[1]
        assert {via for via in pairs.values()} == {'created', 'subscribed'}
        for lineage in lineages:
            expected = [(tid, m['via']) for tid, m in select_listed_local_tasks(c, lineage, statuses).items()]
            actual = [(tid, m['via']) for tid, m in api._lineage_members(pairs, lineage).items()]
            assert actual == expected, lineage
            compared += bool(expected)
    assert compared > 50


def test_lineage_members_hold_for_every_chat_ordering_against_a_reversed_pass_list(mixed, api):
    """Lineage order and pass-list order are both irrelevant: every ordering of 1-3 chats, read from pairs selected
    over the pass list in reverse, matches core's own read of that lineage in card order and `via`."""
    from hermes_cli.kanban_session_outcome_tasks import select_listed_local_tasks, select_listed_local_task_set
    r, cards, ksa, path, c = mixed
    c.row_factory = sqlite3.Row
    chats = SESSIONS + ['absent']
    lineages = [list(x) for n in (1, 2, 3) for x in itertools.permutations(chats, n)]
    union = list(reversed(list(dict.fromkeys(i for lineage in lineages for i in lineage))))
    compared = 0
    for statuses in _statuses(ksa):
        pairs = select_listed_local_task_set(c, union, statuses, strict=False)[1]
        for lineage in lineages:
            expected = [(tid, m['via']) for tid, m in select_listed_local_tasks(c, lineage, statuses).items()]
            actual = [(tid, m['via']) for tid, m in api._lineage_members(pairs, lineage).items()]
            assert actual == expected, lineage
            compared += 1
    assert compared == 2 * (7 + 7 * 6 + 7 * 6 * 5)


@pytest.mark.parametrize('chat_count', [6, 22, 64])
def test_pass_reads_membership_once_per_status_set_with_unchanged_answers(mixed, monkeypatch, chat_count):
    import hermes_cli.kanban_session_outcome_tasks as kot
    r, cards, ksa, path, c = mixed
    extra_chats = [f'S{i}' for i in range(6, chat_count + 1)]
    chats = ['S0', 'S1', 'S2', 'S3', 'S5'] + extra_chats
    # Grow selected triage membership as well as the chat union: empty extra chats would not expose
    # a per-card query in retained-stop hydration. Keep S5's inherited membership in every case.
    for s in extra_chats:
        cid = kanban_db.create_task(c, title=f'Triage for {s}', session_id=s, initial_status='running')
        c.execute("UPDATE tasks SET status='triage' WHERE id=?", (cid,))
    c.commit()
    assert len(chats) == chat_count
    lineage = {s: r.lineage(s) for s in chats}
    assert lineage['S5'] == ['S5', 'S4']
    baseline = {s: (r.linked(lineage[s]), r.done(lineage[s])) for s in chats}
    assert sum(len(linked) + len(done) for linked, done in baseline.values()) > 40
    calls, statements = [], []
    original = kot.select_listed_local_task_set

    def counted(conn, ids, *a, **k):
        calls.append(list(ids))
        per_call = []
        statements.append(per_call)
        conn.set_trace_callback(per_call.append)
        try:
            return original(conn, ids, *a, **k)
        finally:
            conn.set_trace_callback(None)

    monkeypatch.setattr(kot, 'select_listed_local_task_set', counted)
    with r.batch(chats):
        union = list(r._local.batch['ids'])
        actual = {s: (r.linked(lineage[s]), r.done(lineage[s])) for s in chats}
    assert unclocked(actual) == unclocked(baseline)
    assert [t['via'] for t in actual['S0'][0]] == [t['via'] for t in baseline['S0'][0]]
    # One membership read per status set plus, on older core, one union hydration
    # read. Newer core hydrates via select_listed_local_tasks directly; requiring
    # four calls would reject that optimization. Neither route may select per chat.
    assert len(calls) in (2, 4), [len(ids) for ids in calls]
    assert calls == [union] * len(calls), [len(ids) for ids in calls]
    # Bound the pass to two selector reads per status set, rather than pinning
    # core's internal SQL count (new annotations legitimately add fixed reads).
    # Use the same scope/connection shape so row-dependent enrichment is counted.
    control = []
    c.set_trace_callback(control.append)
    try:
        for statuses in _statuses(ksa):
            original(c, union, statuses, strict=False)
    finally:
        c.set_trace_callback(None)
    assert control
    counts = [len(per_call) for per_call in statements]
    assert sum(counts) == (len(calls) // 2) * len(control), (counts, len(control))
    # Retained-stop annotation adds two set-based reads for all selected triage IDs: task claim/active-run
    # evidence and relevant retention/invalidation events. Together with the triage-entry probe these
    # need at most 14 statements per selector, not per chat or card. The relative oracle alone would
    # accept an N+1 inside core because both measured and control reads would grow together.
    assert all(count <= 14 for count in counts), counts
