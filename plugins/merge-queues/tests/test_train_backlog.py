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
            bot='queue', **extra):
    status = dict(pr=number, state=state, position=position, lane='priority', done=False, **extra)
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


class Scripted:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.queries = []
        self.rate = github.RateLimit()

    def graphql(self, q):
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
    gh.rate.graphql_remaining = 299
    with pytest.raises(github.GitHubError, match='low API budget'):
        train.read_prs(gh, settings().repos[0])


@pytest.mark.parametrize('values', [dict(train_comment_marker='status'), dict(train_bot_login='bot'),
                                    dict(train_comment_marker='bad marker', train_bot_login='bot')])
def test_config_requires_valid_paired_marker_and_bot(values):
    with pytest.raises(config.ConfigError):
        config.normalize({'repos': [dict(repo='acme/widgets', **values)]})
