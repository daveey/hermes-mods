"""SQLite history: retention, throughput/cycle math, time breakdown, and the Service view built on it."""
from merge_queues_under_test import config
from merge_queues_under_test.service import Service
from merge_queues_under_test.store import RETENTION_S, Store, _train_pr_count, pct

NOW = 1_800_000_000.0
H = 3600


def snap(now=NOW, repos=(), merged=(), jobs=()):
    return dict(generated_at=now, repos=list(repos), bottlenecks=[], merged=list(merged), jobs_done=list(jobs),
                rate_limit={'remaining': 4000})


def m(n, created, merged, repo='acme/widgets', train=False, title=None):
    return dict(repo=repo, number=n, created_at=created, merged_at=merged, title=title if title is not None else f'PR {n}', train=train)


def test_pct():
    assert pct([], .5) is None
    assert pct([10], .9) == 10
    assert pct([1, 2, 3, 4], .5) in (2, 3)
    assert pct(list(range(1, 11)), .9) == 9


def test_throughput_windows_and_cycle_uses_queue_entry(tmp_path):
    s = Store(tmp_path / 'h.sqlite', clock=lambda: NOW)
    # PR 1 was seen in the queue at NOW-2h; cycle counts from then, not from creation.
    s.record(snap(NOW - 2 * H, repos=[dict(repo='acme/widgets', depth=1, entries=[dict(number=1, enqueued_at=NOW - 2 * H)])]))
    s.record(snap(merged=[m(1, NOW - 50 * H, NOW - H), m(2, NOW - 10 * H, NOW - 8 * H), m(3, NOW - 3 * 86400, NOW - 2 * 86400),
                          m(4, NOW - 2 * H, NOW - H, train=True)]))
    t6 = s.throughput(['acme/widgets'], 6 * H, NOW)
    assert t6['acme/widgets']['merged'] == 1 and t6['acme/widgets']['merged_24h'] == 2
    assert t6['acme/widgets']['cycle_median_s'] == H  # queue entry -> merge
    t7 = s.throughput(['acme/widgets'], 7 * 86400, NOW)
    assert t7['acme/widgets']['merged'] == 3  # train PRs are not double counted
    assert t7['*']['merged'] == 3 and t7['acme/widgets']['merges_per_hour'] == round(3 / 168, 2)


def test_train_pr_count_parsing():
    assert _train_pr_count('merge train 73fce2c6f9: 3 PRs') == 3
    assert _train_pr_count('merge train c11c1a6d5c: 1 PRs') == 1
    assert _train_pr_count('merge train abc123: 1 PR') == 1
    assert _train_pr_count('batch (4 PRs)') == 4
    assert _train_pr_count('merge train abc: 0 PRs') == 1
    assert _train_pr_count('PR 42') == 1
    assert _train_pr_count(None) == 1


def test_throughput_counts_merge_train_prs_from_titles_and_direct_merges(tmp_path):
    s = Store(tmp_path / 'h.sqlite', clock=lambda: NOW)
    s.record(snap(NOW, merged=[
        m(2651, NOW - 2 * H, NOW - H, repo='acme/train', train=True, title='merge train 73fce2c6f9: 3 PRs'),
        m(2656, NOW - 10 * H, NOW - 8 * H, repo='acme/train', train=True, title='merge train c11c1a6d5c: 1 PRs'),
        m(2600, NOW - 3 * 86400, NOW - 2 * 86400, repo='acme/train', train=True, title='merge train f78835277c: 6 PRs'),
    ]))
    # Fallback works even without train_repos when only train rows exist.
    t24 = s.throughput(['acme/train'], 86400, NOW)
    assert t24['acme/train']['merged_6h'] == 3
    assert t24['acme/train']['merged_24h'] == 4
    assert t24['acme/train']['merged'] == 4
    assert t24['acme/train']['merges_per_hour'] == round(4 / 24, 2)
    assert t24['acme/train']['cycle_n'] == 2
    assert t24['acme/train']['cycle_median_s'] == int(1.5 * H)  # median of 1h and 2h
    assert t24['*']['merged'] == 4

    # 7d window includes the 6-PR train from 2 days ago.
    t7 = s.throughput(['acme/train'], 7 * 86400, NOW)
    assert t7['acme/train']['merged'] == 10

    # Adding a direct non-train hotfix on a merge_train repo counts both when train_repos is passed.
    s.record(snap(NOW, merged=[
        m(2660, NOW - 1800, NOW - 600, repo='acme/train', train=False, title='hotfix: revert broken migration'),
    ]))
    t24_explicit = s.throughput(['acme/train'], 86400, NOW, train_repos={'acme/train'})
    assert t24_explicit['acme/train']['merged_6h'] == 4  # 3 from train + 1 hotfix
    assert t24_explicit['acme/train']['merged_24h'] == 5
    assert t24_explicit['acme/train']['merged'] == 5
    assert t24_explicit['acme/train']['cycle_n'] == 3


def test_service_status_passes_merge_train_repos_to_throughput(tmp_path):
    _write_cfg(tmp_path, 'repos:\n  - {repo: acme/train, mode: merge_train}\n')
    svc = Service(tmp_path, clock=lambda: NOW)
    svc.store().record(snap(
        repos=[dict(repo='acme/train', branch='main', mode='merge_train', depth=0, entries=[])],
        merged=[
            m(10, NOW - 2 * H, NOW - H, repo='acme/train', train=True, title='merge train deadbeef: 4 PRs'),
            m(11, NOW - 1800, NOW - 600, repo='acme/train', train=False, title='hotfix'),
        ],
    ))
    st = svc.status('24h')
    assert st['repos'][0]['throughput']['merged'] == 5
    assert st['repos'][0]['throughput']['merged_6h'] == 5
    assert st['summary']['merged'] == 5
    assert st['summary']['merged_24h'] == 5


def test_queue_seen_updates_for_resubmitted_pr_and_keeps_first_seen_without_enqueued_at(tmp_path):
    s = Store(tmp_path / 'h.sqlite', clock=lambda: NOW)
    # PR 1 initially submitted 12h ago, then rejected and resubmitted 1h ago.
    s.record(snap(NOW - 12 * H, repos=[dict(repo='acme/widgets', depth=1, entries=[dict(number=1, enqueued_at=NOW - 12 * H)])]))
    s.record(snap(NOW - H, repos=[dict(repo='acme/widgets', depth=1, entries=[dict(number=1, enqueued_at=NOW - H)])]))
    # PR 2 has no explicit enqueued_at: first-seen timestamp must stay pinned across polls.
    s.record(snap(NOW - 3 * H, repos=[dict(repo='acme/widgets', depth=1, entries=[dict(number=2, enqueued_at=None)])]))
    s.record(snap(NOW - H, repos=[dict(repo='acme/widgets', depth=1, entries=[dict(number=2, enqueued_at=None)])]))
    s.record(snap(NOW, merged=[m(1, NOW - 24 * H, NOW), m(2, NOW - 24 * H, NOW)]))
    rows = dict(s._conn().execute('SELECT number, enqueued_at FROM queue_seen WHERE repo = ?', ('acme/widgets',)).fetchall())
    assert rows[1] == NOW - H
    assert rows[2] == NOW - 3 * H
    t6 = s.throughput(['acme/widgets'], 6 * H, NOW)
    assert t6['acme/widgets']['cycle_median_s'] == 2 * H  # median of 1h and 3h


def test_prune_to_seven_days(tmp_path):
    s = Store(tmp_path / 'h.sqlite', clock=lambda: NOW)
    old = NOW - RETENTION_S - 60
    s.record(snap(old, repos=[dict(repo='acme/widgets', depth=3)], merged=[m(1, old - 10, old)],
                  jobs=[dict(repo='acme/widgets', job_id=1, run_s=5, queue_s=1, completed_at=old)]))
    s.record(snap(NOW, repos=[dict(repo='acme/widgets', depth=0)]))
    c = s._conn()
    assert c.execute('SELECT COUNT(*) FROM merged').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0
    assert c.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0] == 1


def test_time_breakdown_separates_queue_and_run(tmp_path):
    s = Store(tmp_path / 'h.sqlite', clock=lambda: NOW)
    jobs = [dict(repo='acme/widgets', job_id=i, run_id=1, workflow='CI', name='mac', pool='GitHub macOS', queue_s=600,
                 run_s=300, conclusion='success', completed_at=NOW - 60) for i in range(3)]
    jobs += [dict(repo='acme/widgets', job_id=10 + i, run_id=2, workflow='CI', name='lint', pool='Blacksmith Linux',
                  queue_s=4, run_s=60, conclusion='success', completed_at=NOW - 60) for i in range(2)]
    jobs.append(dict(repo='acme/widgets', job_id=99, run_id=3, workflow='CI', name='old', pool='GitHub Linux', queue_s=1,
                     run_s=1, completed_at=NOW - 7 * H))
    s.record(snap(jobs=jobs))
    tb = s.time_breakdown(['acme/widgets'], 6 * H, NOW)['acme/widgets']
    assert [j['job'] for j in tb['jobs']] == ['mac', 'lint']
    assert tb['jobs'][0]['median_queue_s'] == 600 and tb['jobs'][0]['median_run_s'] == 300
    assert [p['pool'] for p in tb['pools']] == ['GitHub macOS', 'Blacksmith Linux']
    assert tb['queue_share'] == round((1800 + 8) / (1800 + 8 + 900 + 120), 3)


def _write_cfg(home, text):
    (home / 'merge-queues.yaml').write_text(text)


def test_service_unconfigured_never_polls(tmp_path):
    svc = Service(tmp_path, github_factory=lambda: (_ for _ in ()).throw(AssertionError('no github')))
    assert svc.ensure() is False
    st = svc.status('24h')
    assert st['configured'] is False and st['stale_reason'] == 'not_configured' and st['repos'] == []
    assert st['contract_version'] == 1


def test_service_config_error_is_reported(tmp_path):
    _write_cfg(tmp_path, 'repos: [{repo: "not a repo"}]\n')
    st = Service(tmp_path).status('24h')
    assert st['configured'] is False and st['stale_reason'] == 'config_error' and 'invalid repo' in st['config_error']


def test_service_status_from_store(tmp_path):
    _write_cfg(tmp_path, 'repos:\n  - {repo: acme/widgets, mode: native_mq}\n  - {repo: acme/idle, mode: pr_queue}\n')
    clock = [NOW]
    svc = Service(tmp_path, clock=lambda: clock[0])
    st = svc.status('24h')
    assert st['stale'] and st['stale_reason'] == 'collecting' and sorted(r['repo'] for r in st['repos']) == ['acme/idle', 'acme/widgets']
    entry = dict(number=5, position=1, state='UNMERGEABLE', enqueued_at=NOW - 100, wait_s=100, alarm=True)
    bott = [dict(kind='poison_pill', severity='red', repo='acme/widgets', title='t', detail='d')]
    svc.store().record(dict(snap(repos=[dict(repo='acme/widgets', branch='main', mode='native_mq', depth=1, oldest_wait_s=100,
                                              entries=[entry], runner_wait={'GitHub macOS': dict(queued=2, in_progress=0, max_wait_s=40)}),
                                         dict(repo='acme/idle', branch='main', mode='pr_queue', depth=0, entries=[])]),
                            bottlenecks=bott))
    clock[0] = NOW + 30
    st = svc.status('6h')
    assert not st['stale'] and st['repos'][0]['severity'] == 'blocked' and st['repos'][1]['severity'] == 'idle'
    assert st['repos'][0]['entries'][0]['wait_s'] == 130  # waits keep growing between polls
    assert st['summary']['total_queued'] == 1 and st['summary']['severity'] == 'bad' and st['summary']['oldest_wait_s'] == 130
    assert st['summary']['runner_wait'][0]['short'] == 'GH macOS'
    clock[0] = NOW + 1000
    assert svc.status('6h')['stale_reason'] == 'no_recent_poll'


def test_service_summary_excludes_manual_pr_queue_entries_from_total_queued(tmp_path):
    _write_cfg(tmp_path, 'repos:\n  - {repo: acme/widgets, mode: native_mq}\n  - {repo: acme/manual, mode: pr_queue}\n')
    svc = Service(tmp_path, clock=lambda: NOW)
    mq_entry = dict(number=1, position=1, state='AWAITING_CHECKS', enqueued_at=NOW - 600, wait_s=600, alarm=True)
    auto_pr = dict(number=2, position=1, state='AWAITING_CHECKS', enqueued_at=NOW - 300, wait_s=300, alarm=True)
    manual_pr = dict(number=3, position=2, state='AWAITING_REVIEW', enqueued_at=NOW - 7200, wait_s=7200, alarm=False)
    svc.store().record(snap(repos=[
        dict(repo='acme/widgets', branch='main', mode='native_mq', depth=1, oldest_wait_s=600, entries=[mq_entry]),
        dict(repo='acme/manual', branch='main', mode='pr_queue', depth=2, oldest_wait_s=7200, entries=[auto_pr, manual_pr]),
    ]))
    st = svc.status('24h')
    assert st['summary']['total_queued'] == 2
    assert st['summary']['manual_open'] == 1
    assert st['summary']['oldest_wait_s'] == 600


def test_refresh_is_rate_limited(tmp_path):
    _write_cfg(tmp_path, 'repos: [acme/widgets]\n')
    clock = [NOW]
    svc = Service(tmp_path, clock=lambda: clock[0])
    assert svc.request_refresh()['accepted'] is True
    assert svc.request_refresh()['accepted'] is False
    clock[0] += 16
    assert svc.request_refresh()['accepted'] is True


def test_config_fallbacks(tmp_path, monkeypatch):
    (tmp_path / 'config.yaml').write_text('merge_queues:\n  repos: [acme/one]\n  warn_wait_minutes: 10\n')
    c = config.load(tmp_path)
    assert [r.repo for r in c.repos] == ['acme/one'] and c.warn_wait_minutes == 10
    (tmp_path / 'runners.yaml').write_text('scopes:\n  - {kind: repository, name: acme/two}\n  - {kind: org, name: acme}\n')
    other = tmp_path / 'mq.yaml'
    other.write_text('discover_from_runners: true\nrepos: [{repo: acme/one, mode: pr_queue}]\n')
    monkeypatch.setenv('HERMES_MERGE_QUEUES_CONFIG', str(other))
    c = config.load(tmp_path)
    assert [(r.repo, r.mode) for r in c.repos] == [('acme/one', 'pr_queue'), ('acme/two', 'auto')]
    monkeypatch.delenv('HERMES_MERGE_QUEUES_CONFIG')
    (tmp_path / 'empty').mkdir()
    assert config.load(tmp_path / 'empty').configured is False


def test_config_ruamel_yaml_fallback(tmp_path, monkeypatch):
    import builtins
    import pytest

    pytest.importorskip('ruamel.yaml')
    (tmp_path / 'merge-queues.yaml').write_text('repos:\n  - {repo: acme/one, mode: pr_queue}\nwarn_wait_minutes: 15\n')
    real_import = builtins.__import__

    def no_pyyaml(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'yaml' or name.startswith('yaml.'):
            raise ImportError('blocked PyYAML in test')
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', no_pyyaml)
    c = config.load(tmp_path)
    assert [(r.repo, r.mode) for r in c.repos] == [('acme/one', 'pr_queue')]
    assert c.warn_wait_minutes == 15

    (tmp_path / 'merge-queues.yaml').write_text('repos: [unclosed\n')
    with pytest.raises(config.ConfigError, match='invalid YAML'):
        config.load(tmp_path)
