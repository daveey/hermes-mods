"""Collector: one batched GraphQL query, mode handling, ETag REST enrichment, rate-limit backoff."""
import json

import pytest

from merge_queues_under_test import collector, config, github
from mq_fakes import NOW, FakeTransport, check_run, merged_search, mq_entry, pr, repo_node, rollup


def cfg(*repos, **kw):
    return config.normalize(dict(repos=list(repos), **kw))


def make(transport):
    gh = github.GitHub(token=lambda: 'test-token', transport=transport)
    return collector.Collector(gh, clock=lambda: NOW), gh


def test_one_graphql_post_covers_every_repo():
    c = cfg({'repo': 'acme/widgets', 'mode': 'native_mq'}, {'repo': 'acme/gadgets', 'mode': 'pr_queue'},
            {'repo': 'other/thing', 'mode': 'merge_train'})
    q = collector.build_query(c.repos, {})
    assert q.count('repository(') == 3 and q.count('search(') == 3
    assert 'r0: repository(owner: "acme", name: "widgets")' in q
    assert 'mergeQueue(branch: "main")' in q and q.count('mergeQueue(') == 1  # only native/auto ask for a queue
    t = FakeTransport(graphql={'r0': repo_node(), 'r1': repo_node(mq=False), 'r2': repo_node(mq=False)})
    col, gh = make(t)
    snap = col.collect(c)
    assert gh.calls['graphql'] == 1
    assert [m for m, *_ in t.requests].count('POST') == 1
    assert len(snap['repos']) == 3


def test_query_quotes_config_values_safely():
    c = cfg({'repo': 'acme/widgets', 'branch': 'release/v1'})
    q = collector.build_query(c.repos, {})
    assert 'baseRefName: "release/v1"' in q
    with pytest.raises(config.ConfigError):
        cfg({'repo': 'acme/widgets', 'branch': 'a"b'})


def test_native_mq_entries_and_poison_pill():
    entries = [
        mq_entry(1, 7, 'UNMERGEABLE', NOW - 1200,
                 rollup('FAILURE', check_run('test', conclusion='FAILURE', started=NOW - 900, completed=NOW - 300))),
        mq_entry(2, 8, 'AWAITING_CHECKS', NOW - 600,
                 rollup('PENDING', check_run('build', status='IN_PROGRESS', conclusion=None, started=NOW - 500,
                                             run_id=12, job_id=102))),
    ]
    t = FakeTransport(graphql={'r0': repo_node(entries)}, rest={
        '/repos/acme/widgets/actions/runs': {'workflow_runs': []},
        '/repos/acme/widgets/actions/runs/11/jobs': {'jobs': []},
        '/repos/acme/widgets/actions/runs/12/jobs': {'jobs': [
            {'id': 102, 'run_id': 12, 'name': 'build', 'workflow_name': 'CI', 'status': 'in_progress',
             'created_at': collector.iso(NOW - 560), 'started_at': collector.iso(NOW - 500), 'labels': ['ubuntu-latest'],
             'runner_name': 'GitHub Actions 3', 'html_url': 'https://github.com/acme/widgets/actions/runs/12/job/102',
             'steps': [{'name': 'Run tests', 'status': 'in_progress'}]}]},
    })
    col, _ = make(t)
    snap = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'native_mq'}))
    r = snap['repos'][0]
    assert r['mode'] == 'native_mq' and r['strategy'] == 'HEADGREEN' and r['depth'] == 2
    assert [e['number'] for e in r['entries']] == [7, 8]
    assert r['oldest_wait_s'] == 1200
    second = r['entries'][1]
    assert second['slowest']['phase'] == 'running' and second['slowest']['elapsed_s'] == 500
    assert second['slowest']['step'] == 'Run tests' and second['slowest']['pool'] == 'GitHub Linux'
    assert second['segments'] == {'wait_s': 60, 'run_s': 500, 'failed': False}
    assert r['entries'][0]['slowest']['phase'] == 'failed'
    assert snap['bottlenecks'][0]['kind'] == 'poison_pill' and snap['bottlenecks'][0]['number'] == 7


def test_auto_mode_resolution():
    c = cfg('acme/widgets')
    assert collector.resolve_mode(c.repos[0], repo_node()) == 'native_mq'
    assert collector.resolve_mode(c.repos[0], repo_node(mq=False, open_prs=[pr(3, NOW, head='mq/train-abc')])) == 'merge_train'
    assert collector.resolve_mode(c.repos[0], repo_node(mq=False, open_prs=[pr(3, NOW)])) == 'pr_queue'


def test_merge_train_reads_train_prs_and_candidates():
    prs = [pr(50, NOW - 400, head='mq/train-abc', body='Batch: #41, #42', roll=rollup('PENDING')), pr(41, NOW - 9000)]
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=prs)}, rest={
        '/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    r = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'merge_train'}))['repos'][0]
    assert r['depth'] == 1
    e = r['entries'][0]
    assert e['number'] == 50 and e['candidates'] == [41, 42] and e['state'] == 'AWAITING_CHECKS'


def test_merge_train_reads_newest_open_prs_first():
    """Trains are the newest PRs; oldest-first hid them in repos with more than MAX_OPEN open PRs."""
    q = collector.build_query(cfg({'repo': 'acme/widgets', 'mode': 'merge_train'}).repos, {})
    assert 'direction: DESC' in q and 'direction: ASC' not in q
    q = collector.build_query(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'}).repos, {})
    assert 'field: UPDATED_AT, direction: DESC' in q


def test_local_train_dir_is_read_only_and_bounded(tmp_path):
    d = tmp_path / 'trains'
    d.mkdir()
    (d / 'a.json').write_text(json.dumps({'prs': [5, 6], 'state': 'queued', 'created_at': collector.iso(NOW - 60)}))
    (d / 'bad.json').write_text('{not json')
    (d / 'huge.json').write_text('[' + '1,' * 70000 + '1]')
    t = FakeTransport(graphql={'r0': repo_node(mq=False)}, rest={'/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    before = sorted(p.name for p in d.iterdir())
    r = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'merge_train', 'local_train_dir': str(d)}))['repos'][0]
    assert [e['candidates'] for e in r['entries']] == [[5, 6]]
    assert r['entries'][0]['wait_s'] == 60
    assert sorted(p.name for p in d.iterdir()) == before


def test_pr_queue_counts_ready_prs_and_alarms_only_auto_merge():
    prs = [pr(1, NOW - 7200, auto=NOW - 3000, roll=rollup('SUCCESS')),  # auto-merge: queued since enablement
           pr(2, NOW - 600, roll=rollup('PENDING')),  # young ready PR: listed, no alarm
           pr(3, NOW - 600, draft=True),  # draft: skipped
           pr(4, NOW - 72 * 3600)]  # old, no auto-merge: not queued
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=prs)}, rest={
        '/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    snap = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'}, warn_wait_minutes=30))
    r = snap['repos'][0]
    assert [(e['number'], e['wait_s'], e['alarm'], e['state']) for e in r['entries']] == [
        (1, 3000, True, 'MERGEABLE'), (2, 600, False, 'AWAITING_CHECKS')]
    assert [b['kind'] for b in snap['bottlenecks']] == ['long_wait']


def test_idle_repo_without_health_workflow_makes_no_rest_calls():
    t = FakeTransport(graphql={'r0': repo_node()})
    col, gh = make(t)
    col.collect(cfg({'repo': 'acme/widgets', 'mode': 'native_mq'}))
    assert gh.calls['rest'] == 0


def test_main_health_red_and_etag_reuse():
    runs = {'workflow_runs': [{'id': 1, 'status': 'completed', 'conclusion': 'failure', 'name': 'main health',
                               'html_url': 'https://github.com/acme/widgets/actions/runs/1',
                               'updated_at': collector.iso(NOW - 100)}]}
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[pr(9, NOW - 120, head='mq/train-x')])}, rest={
        '/repos/acme/widgets/actions/workflows/main-health.yml/runs': runs,
        '/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, gh = make(t)
    c = cfg({'repo': 'acme/widgets', 'mode': 'merge_train', 'main_health_workflow': 'main-health.yml'})
    snap = col.collect(c)
    assert snap['repos'][0]['main_health']['state'] == 'failure'
    assert snap['bottlenecks'][0]['kind'] == 'main_health_red'
    col.collect(c)
    assert gh.calls['rest_304'] >= 1
    conditional = [h for m, u, h in t.requests if m == 'GET' and 'If-None-Match' in h]
    assert conditional, 'second poll must send If-None-Match'
    assert all('test-token' not in json.dumps(s) for s in [snap])


def test_completed_runs_are_recorded_once():
    active = {'workflow_runs': [{'id': 77, 'name': 'CI', 'head_sha': 'sha9', 'created_at': collector.iso(NOW - 100)}]}
    job = {'id': 900, 'run_id': 77, 'name': 'build', 'workflow_name': 'CI', 'status': 'in_progress',
           'created_at': collector.iso(NOW - 100), 'started_at': collector.iso(NOW - 90), 'labels': ['blacksmith-4vcpu-ubuntu-2404'],
           'runner_name': 'blacksmith-x'}
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[pr(9, NOW - 120, auto=NOW - 120)])},
                      rest={'/repos/acme/widgets/actions/runs': active, '/repos/acme/widgets/actions/runs/77/jobs': {'jobs': [job]}})
    col, _ = make(t)
    c = cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'})
    first = col.collect(c)
    assert first['jobs_done'] == [] and first['repos'][0]['runner_wait']['Blacksmith Linux']['in_progress'] == 1
    t.rest['/repos/acme/widgets/actions/runs'] = {'workflow_runs': []}
    t.rest['/repos/acme/widgets/actions/runs/77/jobs'] = {'jobs': [dict(job, status='completed', conclusion='success',
                                                                        completed_at=collector.iso(NOW - 10))]}
    second = col.collect(c)
    assert [(j['job_id'], j['queue_s'], j['run_s'], j['pool']) for j in second['jobs_done']] == [(900, 10, 80, 'Blacksmith Linux')]
    assert col.collect(c)['jobs_done'] == []


def test_job_reads_per_repo_are_bounded():
    runs = {'workflow_runs': [{'id': i, 'name': f'w{i}', 'head_sha': 'x', 'created_at': collector.iso(NOW - i)} for i in range(1, 40)]}
    rest = {'/repos/acme/widgets/actions/runs': runs}
    rest.update({f'/repos/acme/widgets/actions/runs/{i}/jobs': {'jobs': []} for i in range(1, 40)})
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[pr(9, NOW - 60)])}, rest=rest)
    col, _ = make(t)
    col.collect(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'}))
    assert sum(1 for p in t.rest_paths() if p.endswith('/jobs?filter=latest&per_page=100')) <= collector.MAX_JOB_RUNS


def test_rate_limit_backoff_intervals():
    c = cfg('acme/widgets')
    assert collector.next_interval(c, active=True, remaining=4000) == 45
    assert collector.next_interval(c, active=False, remaining=None) == 90
    assert collector.next_interval(c, active=True, remaining=999) == 180
    assert collector.next_interval(c, active=True, remaining=299) == 300


def test_graphql_partial_errors_mark_only_that_repo():
    t = FakeTransport(graphql={'r0': repo_node(), 'r1': None})
    t.errors = [{'type': 'NOT_FOUND', 'path': ['r1'], 'message': 'Could not resolve'}]
    col, _ = make(t)
    snap = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'native_mq'}, {'repo': 'acme/missing', 'mode': 'native_mq'}))
    assert snap['repos'][0]['error'] is None and snap['repos'][1]['error'] == 'NOT_FOUND'


def test_merged_window_advances_after_first_fetch():
    t = FakeTransport(graphql={'r0': repo_node(), 'm0': merged_search((3, NOW - 4000, NOW - 1000, 'feature-3'))})
    col, _ = make(t)
    c = cfg({'repo': 'acme/widgets', 'mode': 'native_mq'})
    snap = col.collect(c)
    assert [(m['number'], m['train']) for m in snap['merged']] == [(3, False)]
    assert col.merged_since['acme/widgets'] == NOW
    q = collector.build_query(c.repos, {'acme/widgets': NOW - collector.MERGED_OVERLAP_S})
    assert f'merged:>={collector.iso(NOW - collector.MERGED_OVERLAP_S)}' in q


def test_token_source_env_and_gh(monkeypatch):
    assert github.TokenSource(env={'GH_TOKEN': 'abc'})() == 'abc'

    class Out:
        returncode, stdout = 0, 'tok123\n'
    calls = []
    monkeypatch.setattr(github.shutil, 'which', lambda _: '/usr/bin/gh')
    src = github.TokenSource(env={}, run=lambda *a, **k: calls.append(a) or Out())
    assert src() == 'tok123' and src() == 'tok123' and len(calls) == 1
    monkeypatch.setattr(github.shutil, 'which', lambda _: None)
    with pytest.raises(github.GitHubError):
        github.TokenSource(env={})()


def test_pr_queue_surfaces_review_and_hold_gates():
    def status_ctx(name, state='SUCCESS'):
        return {'__typename': 'StatusContext', 'context': name, 'state': state, 'createdAt': collector.iso(NOW - 30)}

    def full_pr(num, *, body='', mergeable='MERGEABLE', merge_state='CLEAN', review_decision='APPROVED',
                reviews=(), comments=(), committed_at=NOW - 100, contexts=()):
        p = pr(num, NOW - 600, auto=NOW - 300, roll=rollup('SUCCESS', *contexts), body=body)
        p['mergeable'] = mergeable
        p['mergeStateStatus'] = merge_state
        p['reviewDecision'] = review_decision
        p['reviews'] = {'nodes': list(reviews)}
        p['comments'] = {'nodes': list(comments)}
        p['commits']['nodes'][0]['commit']['committedDate'] = collector.iso(committed_at)
        return p

    prs = [
        # 1. Explicit DO NOT MERGE in PR body -> blocked
        full_pr(1, body='DO NOT MERGE yet: companion daemon failed'),
        # 2. Current-head agent VERDICT: REVISE comment -> blocked
        full_pr(2, comments=[{'body': 'VERDICT: REVISE on sha2', 'createdAt': collector.iso(NOW - 50)}]),
        # 3. Stale REQUEST CHANGES on older commit -> awaiting re-review
        full_pr(3, reviews=[{'state': 'COMMENTED', 'body': 'REQUEST CHANGES', 'submittedAt': collector.iso(NOW - 200),
                             'commit': {'oid': 'oldsha'}}]),
        # 4. Green CI but missing required StatusContext -> awaiting review
        full_pr(4, review_decision=None),
        # 5. Green CI + required StatusContext SUCCESS -> mergeable
        full_pr(5, contexts=[status_ctx('antigravity/reviewed-merge', 'SUCCESS')]),
        # 6. Merge conflict -> blocked
        full_pr(6, mergeable='CONFLICTING', merge_state='DIRTY',
                contexts=[status_ctx('antigravity/reviewed-merge', 'SUCCESS')]),
    ]
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=prs)},
                      rest={'/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    c = cfg({'repo': 'acme/widgets', 'mode': 'pr_queue', 'required_contexts': ['antigravity/reviewed-merge']})
    r = col.collect(c)['repos'][0]
    by_num = {e['number']: e for e in r['entries']}
    assert by_num[1]['state'] == 'UNMERGEABLE' and by_num[1]['hold_reason'] == 'PR marked DO NOT MERGE'
    assert by_num[2]['state'] == 'UNMERGEABLE' and 'changes requested' in by_num[2]['hold_reason']
    assert by_num[3]['state'] == 'AWAITING_REVIEW' and 'awaiting re-review' in by_num[3]['hold_reason']
    assert by_num[4]['state'] == 'AWAITING_REVIEW' and by_num[4]['hold_reason'] == 'needs antigravity/reviewed-merge'
    assert by_num[5]['state'] == 'MERGEABLE' and by_num[5].get('hold_reason') is None
    assert by_num[6]['state'] == 'UNMERGEABLE' and by_num[6]['hold_reason'] == 'merge conflict'

    with pytest.raises(config.ConfigError):
        cfg({'repo': 'acme/widgets', 'required_contexts': 'not-a-list'})
    with pytest.raises(config.ConfigError):
        cfg({'repo': 'acme/widgets', 'mode': 'native_mq', 'required_contexts': ['antigravity/reviewed-merge']})


def test_pr_queue_ignores_hermes_review_reply_comments_and_marks_blocked_repo_severity():
    from merge_queues_under_test import service
    p = pr(10, NOW - 600, auto=NOW - 300, roll=rollup('SUCCESS'))
    p['comments'] = {'nodes': [{'body': '<!-- hermes-review-reply -->\nFixed VERDICT: REVISE on sha10',
                                'createdAt': collector.iso(NOW - 10)}]}
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[p])},
                      rest={'/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    r = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'}))['repos'][0]
    assert r['entries'][0]['state'] == 'MERGEABLE'
    assert service._repo_severity({'repo': 'acme/widgets', 'depth': 1, 'entries': [{'state': 'UNMERGEABLE'}]}, []) == 'blocked'


def test_graphql_query_stays_within_502_complexity_budget():
    assert collector.MAX_OPEN <= 20
    assert collector.MAX_CONTEXTS == 100
    q = collector.build_query(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue'},
                                  {'repo': 'acme/train', 'mode': 'merge_train'},
                                  {'repo': 'acme/native', 'mode': 'native_mq'}).repos, {})
    assert 'contexts(last: 100)' in q
    assert 'contexts(first:' not in q
    assert 'reviews(last: 5)' in q and 'comments(last: 5)' in q
    assert 'reviews(last: 10)' not in q and 'comments(last: 10)' not in q


def test_pr_queue_sees_tail_status_context_with_50_plus_check_runs():
    contexts = [check_run(f'job-{i}', conclusion='SUCCESS') for i in range(55)]
    contexts.append({'__typename': 'StatusContext', 'context': 'antigravity/reviewed-merge',
                     'state': 'SUCCESS', 'createdAt': collector.iso(NOW - 30)})
    p = pr(323, NOW - 600, auto=NOW - 300, roll=rollup('SUCCESS', *contexts))
    p['mergeable'] = 'MERGEABLE'
    p['mergeStateStatus'] = 'CLEAN'
    p['reviewDecision'] = 'APPROVED'
    p['reviews'] = {'nodes': []}
    p['comments'] = {'nodes': []}
    p['commits']['nodes'][0]['commit']['committedDate'] = collector.iso(NOW - 100)
    t = FakeTransport(graphql={'r0': repo_node(mq=False, open_prs=[p])},
                      rest={'/repos/acme/widgets/actions/runs': {'workflow_runs': []}})
    col, _ = make(t)
    r = col.collect(cfg({'repo': 'acme/widgets', 'mode': 'pr_queue',
                         'required_contexts': ['antigravity/reviewed-merge']}))['repos'][0]
    assert r['entries'][0]['state'] == 'MERGEABLE'
    assert r['entries'][0].get('hold_reason') is None
    assert r['entries'][0]['checks']['total'] == 56


def test_graphql_502_falls_back_to_per_repo_queries():
    class Split502Transport(FakeTransport):
        def __call__(self, method, url, headers, body):
            if method == 'POST':
                q = json.loads(body.decode())['query']
                if 'r1:' in q:
                    return 502, {}, b'Bad Gateway'
                if 'owner: "acme", name: "two"' in q:
                    return 502, {}, b'Bad Gateway'
                return 200, {}, json.dumps({'data': {'r0': repo_node(mq=False, open_prs=[pr(42, NOW - 60, auto=NOW - 60)]),
                                                     'rateLimit': {'remaining': 4000, 'cost': 2}}, 'errors': []}).encode()
            return super().__call__(method, url, headers, body)

    t = Split502Transport(rest={'/repos/acme/one/actions/runs': {'workflow_runs': []}})
    col, gh = make(t)
    snap = col.collect(cfg({'repo': 'acme/one', 'mode': 'pr_queue'}, {'repo': 'acme/two', 'mode': 'pr_queue'}))
    assert snap['repos'][0]['error'] is None and [e['number'] for e in snap['repos'][0]['entries']] == [42]
    assert 'graphql_http_502' in (snap['repos'][1]['error'] or '')
    assert gh.calls['graphql'] == 3
