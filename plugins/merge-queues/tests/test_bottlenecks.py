"""Deterministic bottleneck rules and runner-pool classification."""
from merge_queues_under_test.bottlenecks import detect, pool_short, runner_pool

W, C = 1800, 3600


def entry(pos, number, state='AWAITING_CHECKS', wait=60, failed=(), alarm=True, slowest=None):
    return dict(position=pos, number=number, state=state, wait_s=wait, alarm=alarm, url=f'u{number}', slowest=slowest,
                checks=dict(failed=[dict(name=n, url=f'c-{n}') for n in failed]))


def repo(mode='native_mq', entries=(), **kw):
    return dict(repo='acme/widgets', branch='main', mode=mode, entries=list(entries), **kw)


def kinds(bs):
    return [(b['kind'], b['severity']) for b in bs]


def test_poison_pill_needs_entries_behind():
    assert kinds(detect([repo(entries=[entry(1, 5, 'UNMERGEABLE')])], warn_wait_s=W, crit_wait_s=C)) == []
    bs = detect([repo(entries=[entry(1, 5, 'UNMERGEABLE'), entry(2, 6), entry(3, 7)])], warn_wait_s=W, crit_wait_s=C)
    assert kinds(bs) == [('poison_pill', 'red')]
    assert bs[0]['number'] == 5 and 'blocking 2 PRs' in bs[0]['title']


def test_poison_pill_from_failing_required_check():
    bs = detect([repo(entries=[entry(1, 5, failed=['test']), entry(2, 6)])], warn_wait_s=W, crit_wait_s=C)
    assert kinds(bs) == [('poison_pill', 'red')] and bs[0]['url'] == 'c-test'


def test_poison_pill_only_for_native_queues():
    bs = detect([repo(mode='merge_train', entries=[entry(1, 5, 'UNMERGEABLE'), entry(2, 6)])], warn_wait_s=W, crit_wait_s=C)
    assert kinds(bs) == []


def test_main_health_red_only_with_waiting_items():
    mh = dict(state='failure', url='run', workflow='main health')
    assert kinds(detect([repo(main_health=mh)], warn_wait_s=W, crit_wait_s=C)) == []
    assert kinds(detect([repo(mode='merge_train', entries=[entry(1, 5)], main_health=mh)], warn_wait_s=W, crit_wait_s=C)) == [
        ('main_health_red', 'red')]


def test_runner_starvation_thresholds_aggregate_across_repos():
    one = dict(queued=1, max_wait_s=120)
    assert kinds(detect([repo(runner_wait={'GitHub macOS': one})], warn_wait_s=W, crit_wait_s=C)) == []
    assert kinds(detect([repo(runner_wait={'GitHub macOS': dict(queued=1, max_wait_s=300)})], warn_wait_s=W, crit_wait_s=C)) == [
        ('runner_starvation', 'amber')]
    other = dict(repo='acme/gadgets', branch='main', mode='pr_queue', entries=[], runner_wait={'GitHub macOS': one})
    bs = detect([repo(runner_wait={'GitHub macOS': one}), other], warn_wait_s=W, crit_wait_s=C)
    assert kinds(bs) == [('runner_starvation', 'amber')] and bs[0]['repo'] is None and '2 jobs queued' in bs[0]['detail']
    assert kinds(detect([repo(runner_wait={'GitHub macOS': dict(queued=0, in_progress=3, max_wait_s=900)})],
                        warn_wait_s=W, crit_wait_s=C)) == []


def test_long_wait_amber_then_red_and_skips_unalarmed():
    assert kinds(detect([repo(entries=[entry(1, 5, wait=W - 1)])], warn_wait_s=W, crit_wait_s=C)) == []
    assert kinds(detect([repo(entries=[entry(1, 5, wait=W)])], warn_wait_s=W, crit_wait_s=C)) == [('long_wait', 'amber')]
    assert kinds(detect([repo(entries=[entry(1, 5, wait=C)])], warn_wait_s=W, crit_wait_s=C)) == [('long_wait', 'red')]
    assert kinds(detect([repo(mode='pr_queue', entries=[entry(1, 5, wait=C * 5, alarm=False)])], warn_wait_s=W, crit_wait_s=C)) == []
    e_reason = dict(entry(1, 7, 'UNMERGEABLE', wait=C), hold_reason='merge conflict')
    bs = detect([repo(entries=[e_reason])], warn_wait_s=W, crit_wait_s=C)
    assert bs[0]['detail'] == 'merge conflict'


def test_order_red_before_amber():
    bs = detect([repo(entries=[entry(1, 5, 'UNMERGEABLE', wait=W), entry(2, 6)],
                      runner_wait={'Self-hosted macOS': dict(queued=3, max_wait_s=10)})], warn_wait_s=W, crit_wait_s=C)
    assert kinds(bs) == [('poison_pill', 'red'), ('long_wait', 'amber'), ('runner_starvation', 'amber')]


def test_runner_pools():
    assert runner_pool(['blacksmith-8vcpu-ubuntu-2404'], 'blacksmith-x') == 'Blacksmith Linux'
    assert runner_pool(['ubuntu-latest'], 'GitHub Actions 12') == 'GitHub Linux'
    assert runner_pool(['macos-latest'], 'GitHub Actions 3') == 'GitHub macOS'
    assert runner_pool(['self-hosted', 'macOS', 'ARM64']) == 'Self-hosted macOS'
    assert runner_pool(['self-hosted', 'linux']) == 'Self-hosted Linux'
    assert runner_pool(['my-custom-pool'], 'box-7') == 'Self-hosted Linux'
    assert runner_pool(['macos-15']) == 'GitHub macOS'
    assert pool_short('Blacksmith Linux') == 'Linux' and pool_short('GitHub macOS') == 'GH macOS'
