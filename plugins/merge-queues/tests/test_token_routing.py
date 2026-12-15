"""Credential selection is repository scoped, including mixed collector polls."""
import json
import subprocess
from types import SimpleNamespace

import pytest
from merge_queues_under_test import github

ORG = 'Softmax-Universe'


def broker_output(token='installation-token', expiry=2000):
    return SimpleNamespace(returncode=0, stdout=json.dumps({'token': token, 'expires_at': expiry}))


def test_org_precedes_environment_and_refreshes(monkeypatch):
    monkeypatch.setattr(github.shutil, 'which', lambda name: '/bin/' + name)
    now, calls = [1000], []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return broker_output('installation-' + str(len(calls)), now[0] + 1000)
    src = github.TokenSource(env={'GH_TOKEN': 'personal'}, run=run, clock=lambda: now[0], wall_clock=lambda: now[0])
    assert src(ORG) == 'installation-1'
    assert src(ORG.lower()) == 'installation-1'
    assert src('someone') == 'personal'
    assert len(calls) == 1
    assert calls[0][0][1:4] == ['exec', '--scope', 'org/github']
    now[0] = 1601  # ten-minute cap, even if the broker handed us a longer lease
    assert src(ORG) == 'installation-2'
    now[0] = 2542  # refresh before the absolute expiry, not just the cache TTL
    assert src(ORG) == 'installation-3'


@pytest.mark.parametrize('result', [SimpleNamespace(returncode=1, stdout='secret error'),
    SimpleNamespace(returncode=0, stdout='not-json'), broker_output(expiry=900),
    broker_output(token=''), broker_output(token='two tokens')])
def test_org_failures_never_fall_back(monkeypatch, result):
    monkeypatch.setattr(github.shutil, 'which', lambda name: '/bin/' + name)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return result
    src = github.TokenSource(env={'GH_TOKEN': 'personal'}, run=run, wall_clock=lambda: 1000)
    with pytest.raises(github.GitHubError, match='org_token_unavailable'):
        src(ORG)
    assert len(calls) == 1 and 'org/github' in calls[0]


@pytest.mark.parametrize('error', [OSError('private details'), subprocess.TimeoutExpired('broker', 10)])
def test_org_subprocess_errors_are_redacted(monkeypatch, error):
    monkeypatch.setattr(github.shutil, 'which', lambda name: '/bin/' + name)
    def run(*args, **kwargs):
        raise error
    with pytest.raises(github.GitHubError, match='^org_token_unavailable$'):
        github.TokenSource(env={'GH_TOKEN': 'personal'}, run=run)(ORG)


def test_short_lease_refresh_and_failed_refresh_drop_stale_token(monkeypatch):
    monkeypatch.setattr(github.shutil, 'which', lambda name: '/bin/' + name)
    now, outputs = [1000], [broker_output(expiry=1200), broker_output(expiry=900)]
    src = github.TokenSource(env={'GH_TOKEN': 'personal'}, run=lambda *a, **k: outputs.pop(0),
                             clock=lambda: now[0], wall_clock=lambda: now[0])
    assert src(ORG) == 'installation-token'
    now[0] = 1140
    with pytest.raises(github.GitHubError, match='org_token_unavailable'):
        src(ORG)


def test_mixed_collector_queries_keep_credentials_and_aliases():
    from merge_queues_under_test import collector
    repos = [SimpleNamespace(owner=o, name='widgets', repo=o + '/widgets', branch='main', mode='pr_queue')
             for o in ('someone', ORG, 'another')]
    seen = []
    class Client:
        def graphql(self, query, *, owner):
            seen.append((query, owner))
            if github.is_org(owner):
                return {'r0': 'org', 'm0': 'merged-org'}, [{'path': ['r0', 'field'], 'type': 'TEST'}]
            return {'r0': 'personal', 'r1': 'another'}, []
    data, errors = collector.Collector(Client())._fetch_graphql(repos, {r.repo: 1000 for r in repos})
    assert data == {'r1': 'org', 'm1': 'merged-org', 'r0': 'personal', 'r2': 'another'}
    assert errors[0]['path'] == ['r1', 'field']
    assert len(seen) == 2
    assert 'someone' not in seen[0][0] and seen[0][1] == ORG
    assert ORG not in seen[1][0] and seen[1][1] == 'someone'


def test_missing_broker_fails_closed(monkeypatch):
    monkeypatch.setattr(github.shutil, 'which', lambda _: None)
    with pytest.raises(github.GitHubError, match='org_token_unavailable'):
        github.TokenSource(env={'GH_TOKEN': 'personal'})(ORG)


def test_rest_and_graphql_route_without_changing_injected_tokens(monkeypatch):
    seen = []
    monkeypatch.setattr(github.TokenSource, '__call__', lambda self, owner='': 'app' if github.is_org(owner) else 'personal')
    def transport(method, url, headers, body):
        seen.append(headers['Authorization'])
        return 200, {}, b'{"data": {}}'
    gh = github.GitHub(transport=transport)
    gh.rest('/repos/Softmax-Universe/widgets/actions/runs')
    gh.rest('/repos/someone/widgets/actions/runs')
    gh.graphql('query {}', owner=ORG)
    gh.graphql('query {}', owner='someone')
    github.GitHub(token=lambda: 'injected', transport=transport).graphql('query {}', owner=ORG)
    assert seen == ['Bearer app', 'Bearer personal', 'Bearer app', 'Bearer personal', 'Bearer injected']
