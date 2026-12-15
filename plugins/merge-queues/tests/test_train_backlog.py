"""Real backlog versus CI candidates; complete bounded API inventory and bot provenance."""
import json

import pytest

from merge_queues_under_test import collector, config, github
from merge_queues_under_test import train_backlog as train
from mq_fakes import NOW, FakeTransport, pr, repo_node


def settings():
    return config.normalize({'repos': [{'repo': 'acme/widgets', 'mode': 'merge_train',
                                       'train_comment_marker': 'queue-status', 'train_bot_login': 'queue[bot]'}]})


def comment(number, *, state='queued', position='position 2 in lane priority', created=None, updated=None,
            bot='queue', done=False, **extra):
    status = dict(pr=number, state=state, position=position, lane='priority', done=done, **extra)
    return dict(id=f'comment-{number}', author={'login': bot}, createdAt=collector.iso(created or NOW - 8 * 3600),
                updatedAt=collector.iso(updated or NOW - 20),
                body='queue status:\n<!-- queue-status ' + json.dumps(status) + ' -->')


def queued(number, **kw):
    return dict(pr(number, NOW - 10 * 86400), comments={'nodes': [comment(number, **kw)],
                                                     'pageInfo': {'hasNextPage': False}})


def test_backlog_count_wait_states_and_candidates_are_separate():
    candidate = pr(90, NOW - 600, head='mq/train-one', body='Batch #1')
    prs = [queued(2, state='held', hold_kind='ci', reason='validate failed\nprivate details'),
           queued(3, position='position 10 in lane priority'),
           queued(1, position='in line candidate a (CI PR #90, validating)', train={'ci_pr': 90}),
           queued(4, bot='stranger')]
    # Latest status chooses state; oldest creation chooses wait even after editing/reposting.
    prs[0]['comments']['nodes'].append(comment(2, state='queued', created=NOW - 100, updated=NOW - 100))
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[candidate]),
                              'repository': {'pullRequests': {'nodes': prs + [candidate], 'pageInfo': {'hasNextPage': False}}}},
                      rest={'/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    gh = github.GitHub(token=lambda: 'test', transport=t)
    snap = collector.Collector(gh, clock=lambda: NOW).collect(settings())
    r = snap['repos'][0]
    assert r['depth'] == 3 and r['oldest_wait_s'] == 8 * 3600
    assert [(e['number'], e['train_state']) for e in r['entries']] == [(1, 'testing'), (2, 'held'), (3, 'queued')]
    assert r['entries'][1]['hold_reason'] == 'validate failed'
    assert r['entries'][2]['lane_position'] == 10
    assert [e['number'] for e in r['train_candidates']] == [90]
    assert not any(e['stalled'] for e in r['entries'])
    assert next(b for b in snap['bottlenecks'] if b['kind'] == 'long_wait')['number'] == 1
    assert gh.calls['graphql'] == 2
    assert all('/issues/' not in u for _, u, _ in t.requests)


def test_done_latest_status_excludes_still_open_pr():
    p = queued(1)
    done = comment(1, updated=NOW)
    done['body'] = done['body'].replace('"done": false', '"done": true')
    p['comments']['nodes'].append(done)
    assert collector.backlog_entries(settings().repos[0], [p], NOW) == []


def test_resubmitted_pr_wait_uses_current_cycle_after_done():
    # Rejected 11h ago (originally queued 12h ago), then resubmitted 1h ago and held 30m ago.
    c_old_queued = comment(10, state='queued', created=NOW - 12 * 3600, updated=NOW - 12 * 3600, done=False)
    c_old_queued['id'] = 'c-10-1'
    c_old_rejected = comment(10, state='rejected', created=NOW - 11 * 3600, updated=NOW - 11 * 3600, done=True)
    c_old_rejected['id'] = 'c-10-2'
    c_new_queued = comment(10, state='queued', created=NOW - 3600, updated=NOW - 3600, done=False)
    c_new_queued['id'] = 'c-10-3'
    c_new_held = comment(10, state='held', hold_kind='ci', created=NOW - 1800, updated=NOW - 1800, done=False)
    c_new_held['id'] = 'c-10-4'
    p = dict(pr(10, NOW - 2 * 86400), comments={'nodes': [c_old_queued, c_old_rejected, c_new_queued, c_new_held],
                                                'pageInfo': {'hasNextPage': False}})
    entries = collector.backlog_entries(settings().repos[0], [p], NOW)
    assert len(entries) == 1
    assert entries[0]['number'] == 10
    assert entries[0]['train_state'] == 'held'
    assert entries[0]['enqueued_at'] == NOW - 3600
    assert entries[0]['wait_s'] == 3600


def test_resubmitted_pr_wait_excludes_edited_done_and_multiple_prior_cycles():
    # First cycle edited in place to done=True at NOW-11h; second cycle rejected at NOW-4h;
    # third (active) cycle started 45m ago.
    c1 = comment(12, state='rejected', created=NOW - 12 * 3600, updated=NOW - 11 * 3600, done=True)
    c1['id'] = 'c-12-1'
    c1_mid = comment(12, state='held', created=NOW - 11 * 3600 - 1800, updated=NOW - 11 * 3600 - 1800, done=False)
    c1_mid['id'] = 'c-12-2'
    c2 = comment(12, state='rejected', created=NOW - 5 * 3600, updated=NOW - 4 * 3600, done=True)
    c2['id'] = 'c-12-3'
    c3 = comment(12, state='queued', created=NOW - 2700, updated=NOW - 600, done=False)
    c3['id'] = 'c-12-4'
    p = dict(pr(12, NOW - 3 * 86400), comments={'nodes': [c1, c1_mid, c2, c3], 'pageInfo': {'hasNextPage': False}})
    entries = collector.backlog_entries(settings().repos[0], [p], NOW)
    assert len(entries) == 1
    assert entries[0]['wait_s'] == 2700


def test_continuously_queued_pr_without_done_preserves_first_queued_timestamp():
    c1 = comment(11, state='queued', created=NOW - 10 * 3600, updated=NOW - 10 * 3600, done=False)
    c1['id'] = 'c-11-1'
    c2 = comment(11, state='held', hold_kind='ci', created=NOW - 6 * 3600, updated=NOW - 6 * 3600, done=False)
    c2['id'] = 'c-11-2'
    c3 = comment(11, state='queued', created=NOW - 3600, updated=NOW - 60, done=False)
    c3['id'] = 'c-11-3'
    p = dict(pr(11, NOW - 2 * 86400), comments={'nodes': [c1, c2, c3], 'pageInfo': {'hasNextPage': False}})
    entries = collector.backlog_entries(settings().repos[0], [p], NOW)
    assert len(entries) == 1
    assert entries[0]['train_state'] == 'queued'
    assert entries[0]['enqueued_at'] == NOW - 10 * 3600
    assert entries[0]['wait_s'] == 10 * 3600


class Scripted:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.queries = []
        self.rate = github.RateLimit()

    def graphql(self, q, *, owner=''):
        self.queries.append(q)
        return next(self.pages), []


def conn(nodes, more=False, cursor=None):
    return {'nodes': nodes, 'pageInfo': {'hasNextPage': more, 'endCursor': cursor}}


def test_pr_and_comment_pagination_keeps_first_wait_and_latest_state():
    p = queued(1)
    p['comments'] = conn([comment(1)], True, 'c1')
    gh = Scripted([{'repository': {'pullRequests': conn([p], True, 'p1')}},
                   {'repository': {'pullRequests': conn([queued(2)], False)}},
                   {'repository': {'p1': {'comments': conn([comment(1, state='held', hold_kind='ci',
                                                                    created=NOW - 100, updated=NOW)], False)}}}])
    prs = train.read_prs(gh, settings().repos[0])
    assert len(prs) == 2
    assert 'after: "p1"' in gh.queries[1] and 'after: "c1"' in gh.queries[2]
    entries = collector.backlog_entries(settings().repos[0], prs, NOW)
    assert entries[0]['train_state'] == 'held' and entries[0]['wait_s'] == 8 * 3600


def test_incomplete_or_over_budget_is_explicit_not_candidate_depth():
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[pr(90, NOW, head='mq/train-x')])})
    gh = github.GitHub(token=lambda: 'test', transport=t)
    with pytest.raises(github.GitHubError, match='train backlog repository unavailable'):
        collector.Collector(gh, clock=lambda: NOW).collect(settings())
    gh = Scripted([{'repository': {'pullRequests': conn([], True, str(i))}} for i in range(train.MAX_QUERIES)])
    with pytest.raises(github.GitHubError, match='pagination budget'):
        train.read_prs(gh, settings().repos[0])
    assert len(gh.queries) == train.MAX_QUERIES
    gh.rate.remaining = 50
    gh.rate.graphql_remaining = 4000
    gh.pages = iter([{'repository': {'pullRequests': conn([], False)}}])
    assert train.read_prs(gh, settings().repos[0]) == []
    gh.rate.graphql_remaining = 299
    with pytest.raises(github.GitHubError, match='low API budget'):
        train.read_prs(gh, settings().repos[0])


def test_held_train_entries_do_not_alarm_or_hijack_long_wait():
    held_pr = queued(2, state='held', hold_kind='ci', reason='exact-head CI failed', created=NOW - 10 * 3600)
    active_pr = queued(3, position='position 1 in lane priority', created=NOW - 2 * 3600)
    entries = collector.backlog_entries(settings().repos[0], [held_pr, active_pr], NOW)
    by_num = {e['number']: e for e in entries}
    assert by_num[2]['alarm'] is False
    assert by_num[3]['alarm'] is True
    from merge_queues_under_test.bottlenecks import detect
    bs = detect([dict(repo='acme/widgets', branch='main', mode='merge_train', entries=entries)],
                warn_wait_s=1800, crit_wait_s=3600)
    assert len(bs) == 1 and bs[0]['number'] == 3


def test_rate_limit_lowest_ignores_expired_reset_window():
    rl = github.RateLimit()
    rl.remaining, rl.reset_at = 50, 1000.0
    rl.graphql_remaining, rl.graphql_reset_at = 4500, 2000.0
    assert rl.lowest(now=900.0) == 50
    assert rl.lowest(now=1001.0) == 4500
    assert rl.lowest(now=2001.0) is None


def test_urllib_transport_retries_once_on_incomplete_read(monkeypatch):
    import http.client
    calls = []

    class FakeResp:
        status = 200
        headers = {'X-Test': '1'}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            if len(calls) == 1:
                raise http.client.IncompleteRead(b'partial')
            return b'{"ok":true}'

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        return FakeResp()

    monkeypatch.setattr(github.urllib.request, 'urlopen', fake_urlopen)
    status, headers, body = github._urllib_transport('GET', 'https://api.github.com/test', {}, None)
    assert status == 200 and body == b'{"ok":true}' and len(calls) == 2

    calls.clear()

    class AlwaysIncomplete(FakeResp):
        def read(self):
            raise http.client.IncompleteRead(b'partial')

    monkeypatch.setattr(github.urllib.request, 'urlopen', lambda req, timeout=0: AlwaysIncomplete())
    with pytest.raises(github.GitHubError, match='network: IncompleteRead'):
        github._urllib_transport('GET', 'https://api.github.com/test', {}, None)


@pytest.mark.parametrize('values', [dict(train_comment_marker='status'), dict(train_bot_login='bot'),
                                    dict(train_comment_marker='bad marker', train_bot_login='bot')])
def test_config_requires_valid_paired_marker_and_bot(values):
    with pytest.raises(config.ConfigError):
        config.normalize({'repos': [dict(repo='acme/widgets', **values)]})
