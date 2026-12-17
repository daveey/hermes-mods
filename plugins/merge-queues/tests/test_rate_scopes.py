"""Rate budgets follow credential routing, not response arrival order (no network)."""
import json
from types import SimpleNamespace

import pytest
from merge_queues_under_test import github, collector, train_backlog

ORG = 'Softmax-Universe'


@pytest.mark.parametrize('resource', ['rest', 'graphql'])
@pytest.mark.parametrize('low_owner,healthy_owner', [(ORG, 'someone'), ('someone', ORG)])
def test_mixed_scope_budget_is_conservative_but_admission_is_local(monkeypatch, resource, low_owner, healthy_owner):
    monkeypatch.setattr(github.time, 'time', lambda: 1000)
    monkeypatch.setattr(github.TokenSource, '__call__', lambda self, owner='': 'app' if github.is_org(owner) else 'personal')
    remaining = [10, 4900]
    def transport(method, url, headers, body):
        n = remaining.pop(0)
        return 200, {'x-ratelimit-remaining': str(n), 'x-ratelimit-reset': '2000'}, json.dumps(
            {'data': {'rateLimit': {'remaining': n, 'cost': 1}}} if method == 'POST' else {}).encode()
    gh = github.GitHub(transport=transport)
    def request(owner):
        if resource == 'graphql':
            gh.graphql('query {}', owner=owner)
        else:
            gh.rest(f'/repos/{owner}/widgets/actions/runs')
    request(low_owner)
    request(healthy_owner)
    assert gh.rate.lowest() == 10
    assert gh.rate.as_dict()['remaining'] == 10
    assert gh.rate_for(low_owner).lowest() == 10
    assert gh.rate_for(healthy_owner).lowest() == 4900
    assert gh.rate_for('another') is gh.rate_for('someone')
    assert gh.rate_for(ORG.lower()) is gh.rate_for(ORG)


@pytest.mark.parametrize('resource', ['rest', 'graphql'])
def test_same_scope_updates_and_reset_windows(monkeypatch, resource):
    now = [1000]
    monkeypatch.setattr(github.time, 'time', lambda: now[0])
    monkeypatch.setattr(github.TokenSource, '__call__', lambda self, owner='': 'token')
    responses = iter([(10, 1100), (9, 1100), (4900, 2100)])
    def transport(method, url, headers, body):
        n, reset = next(responses)
        return 200, {'x-ratelimit-remaining': str(n), 'x-ratelimit-reset': str(reset)}, b'{"data": {}}'
    gh = github.GitHub(transport=transport)
    def request():
        if resource == 'rest':
            gh.rest('/repos/someone/widgets/actions/runs')
        else:
            gh.graphql('query {}', owner='someone')
    request()
    request()
    assert gh.rate.lowest() == 9
    now[0] = 1101
    assert gh.rate.lowest() is None
    request()
    assert gh.rate.lowest() == 4900


def test_train_backlog_admission_uses_matching_graphql_scope(monkeypatch):
    now = [1000]
    monkeypatch.setattr(github.time, 'time', lambda: now[0])
    gh = github.GitHub()
    gh.rate_for(ORG).graphql_remaining = 10
    gh.rate_for(ORG).graphql_reset_at = 1100
    gh.rate_for('someone').graphql_remaining = 4900
    gh.rate_for('someone').graphql_reset_at = 2000
    calls = []
    def graphql(query, *, owner):
        calls.append(owner)
        return {'repository': {'pullRequests': {'nodes': [], 'pageInfo': {}}}}, []
    gh.graphql = graphql
    for owner in ('someone', ORG):
        r = SimpleNamespace(owner=owner, name='widgets', branch='main')
        if github.is_org(owner):
            with pytest.raises(github.GitHubError, match='low API budget'):
                train_backlog.read_prs(gh, r)
        else:
            assert train_backlog.read_prs(gh, r) == []
    assert calls == ['someone']
    now[0] = 1101
    assert train_backlog.read_prs(gh, r) == []
    assert calls == ['someone', ORG]
    assert gh.rate.lowest() == 4900


def test_callback_token_has_one_shared_scope():
    gh = github.GitHub(token=lambda: 'injected')
    assert gh.rate_for(ORG) is gh.rate_for('someone') is gh.rate


def test_rest_enrichment_does_not_admit_low_scope_or_suppress_healthy(monkeypatch):
    monkeypatch.setattr(github.TokenSource, '__call__', lambda self, owner='': 'token')
    gh = github.GitHub()
    gh.rate_for(ORG).from_headers({'x-ratelimit-remaining': '10', 'x-ratelimit-reset': '2000'})
    gh.rate_for('someone').from_headers({'x-ratelimit-remaining': '4900', 'x-ratelimit-reset': '2000'})
    calls = []
    def rest(path, params=None):
        calls.append(path)
        return {}, True
    gh.rest = rest
    col = collector.Collector(gh)
    for owner in (ORG, 'someone'):
        r = SimpleNamespace(owner=owner, repo=owner + '/widgets', branch='main', main_health_workflow='ci.yml')
        out = dict(entries=[], runner_wait={})
        col._enrich(r, out, 1000)
    assert calls and all('/someone/' in path for path in calls)
