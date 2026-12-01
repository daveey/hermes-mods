"""Real Git ancestry and installed review_chain through the landing boundary."""
from pathlib import Path
import runpy
import subprocess

import pytest
from validator_fixtures import safe_validator_home, secure_validator_path
from tests_landing import GitHub, land

INSTALLED = Path.home() / '.hermes/lib/core-tools/hermes-core-wt-land'


def git(wt, *args):
    return subprocess.run(['git', '-C', str(wt), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def history(safe_validator_home):
    wt = safe_validator_home / 'checkout'
    wt.mkdir()
    git(wt, 'init', '-b', 'main')
    git(wt, 'config', 'user.name', 'Fixture')
    git(wt, 'config', 'user.email', 'fixture@example.invalid')
    (wt / 'covered').write_text('base\n')
    git(wt, 'add', '.')
    git(wt, 'commit', '-m', 'base')
    (wt / 'upstream-file').write_text('upstream change\n')
    git(wt, 'add', '.')
    git(wt, 'commit', '-m', 'upstream main change')
    git(wt, 'remote', 'add', 'origin', str(wt))
    git(wt, 'fetch', 'origin', 'main:refs/remotes/origin/main')
    git(wt, 'checkout', '-b', 'topic')
    (wt / 'covered').write_text('full review\n')
    git(wt, 'commit', '-am', 'full review')
    full = git(wt, 'rev-parse', 'HEAD')
    (wt / 'covered').write_text('delta review\n')
    git(wt, 'commit', '-am', 'delta review')
    return wt, full, git(wt, 'rev-parse', 'HEAD')


@pytest.mark.skipif(not INSTALLED.is_file(), reason='installed authoritative validator absent')
@pytest.mark.parametrize('case', ['valid', 'missing-worktree', 'outside-root', 'missing-base',
                                  'current-origin', 'stale-origin', 'failed-fetch'])
def test_delta_chain_through_landing(history, safe_validator_home, monkeypatch, case):
    wt, full, head = history
    if case in ('current-origin', 'stale-origin', 'failed-fetch'):
        (wt / 'upstream-file').write_text('delta changes upstream file\n')
        git(wt, 'commit', '-am', 'outside original PR coverage')
        head = git(wt, 'rev-parse', 'HEAD')
        if case == 'stale-origin':
            mirror = safe_validator_home / 'stale-mirror.git'
            git(wt, 'clone', '--bare', str(wt), str(mirror))
            git(mirror, 'update-ref', 'refs/heads/main', git(wt, 'rev-parse', 'main~1'))
            git(wt, 'remote', 'set-url', 'origin', str(mirror))
        elif case == 'failed-fetch':
            git(wt, 'update-ref', 'refs/remotes/origin/main', git(wt, 'rev-parse', 'main~1'))
            git(wt, 'remote', 'set-url', 'origin', str(safe_validator_home / 'missing-origin'))
    if case == 'outside-root':
        (wt / 'uncovered').write_text('not reviewed\n')
        git(wt, 'add', '.')
        git(wt, 'commit', '-m', 'outside full review')
        head = git(wt, 'rev-parse', 'HEAD')
    real = runpy.run_path(str(INSTALLED), run_name='delta_chain_fixture')
    g = real['review_gate'].__globals__
    receipt = {'source': 'kanban', 'verdict': 'approve', 'review_kind': 'delta',
               'reviewed_sha': head, 'reviewed_pr': f'https://github.com/{land.REPO}/pull/7',
               'delta_base_sha': full, 'base_reviewed_sha': full, 'delta_base_task': 'full'}
    # Isolate authenticated storage only; the actual gate and chain inspect real Git history.
    g['kanban_approval'] = lambda *a, **k: dict(receipt)
    def base_review(*a, **k):
        if case == 'missing-base':
            raise real['ReviewRefused']('base review unavailable')
        return {'verdict': 'approve', 'review_kind': 'full'}
    g['kanban_review'] = base_review
    g['done_review_card'] = lambda *a: ''
    monkeypatch.setattr(land, '_exec_validator', lambda *a, **k: {'review_gate': real['review_gate'], 'review_reply_guard': lambda *a, **k: (None, '')})
    monkeypatch.setattr(land.Path, 'home', lambda: safe_validator_home)
    marker = safe_validator_home / '.hermes/lib/core-tools/hermes-core-wt-land'
    marker.parent.mkdir(parents=True)
    marker.write_text('# fixture validator location')
    secure_validator_path(marker, safe_validator_home)
    api = GitHub()
    api.pr['head']['sha'] = head
    api.pr['base']['sha'] = git(wt, 'rev-parse', 'main')
    api.runs[0]['head_sha'] = head
    api.reviews = []
    kwargs = {} if case == 'missing-worktree' else {'worktree': str(wt)}
    if case == 'valid':
        result = land.land(7, head, 'delta', 'implementation', read=api, **kwargs)
        chain = result['review']['chain']
        assert [(link['kind'], link['sha']) for link in chain] == [('full', full), ('delta', head)]
        assert result['review']['delta_base_sha'] == full
        assert len(api.writes) == 1
    else:
        match = {'missing-worktree': 'no worktree', 'outside-root': 'did not cover',
                 'missing-base': 'no valid approval', 'current-origin': 'did not cover',
                 'stale-origin': 'worktree.*base', 'failed-fetch': 'worktree.*base'}[case]
        with pytest.raises((land.Refused, real['ReviewRefused']), match=match):
            land.land(7, head, 'delta', 'implementation', read=api, **kwargs)
        assert not api.writes


@pytest.mark.parametrize('case', ['wrong-head', 'not-git', 'missing'])
def test_bad_worktree_refused_before_merge(history, safe_validator_home, case):
    wt, full, head = history
    if case == 'wrong-head':
        git(wt, 'checkout', '--detach', full)
    elif case == 'not-git':
        wt = safe_validator_home
    else:
        wt = safe_validator_home / 'missing'
    api = GitHub()
    with pytest.raises(land.Refused, match='worktree'):
        land.land(7, head, read=api, worktree=str(wt))
    assert not api.writes


def test_cli_passes_worktree(history, monkeypatch, capsys):
    import sys
    wt, _, head = history
    observed = {}
    def landing(*args, **kwargs):
        observed.update(kwargs)
        return {'merged': True}
    monkeypatch.setattr(land, 'land', landing)
    monkeypatch.setattr(sys, 'argv', ['land.py', '--pr', '7', '--head', head,
                                     '--worktree', str(wt)])
    assert land.main() == 0
    assert observed['worktree'] == str(wt)
    assert '"merged": true' in capsys.readouterr().out
