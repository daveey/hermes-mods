"""`cd` into a procfs/sysfs/devfs path (or a symlink to one) is an unknown cwd, not the guard's own cwd.

Fixture only: a fake HERMES_HOME under tmp_path holding kanban.db, input.md and lnk.md -> kanban.db.
"""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('procfs_cwd_guard', PLUGIN / 'guard.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

ABS = ['/proc/self/cwd', '/proc/thread-self/cwd', '/proc/self/cwd/.', '/proc/self/cwd/']
WRITES = ['cp input.md lnk.md', 'truncate -s 0 lnk.md', 'tee lnk.md', 'echo x > lnk.md', 'dd if=input.md of=lnk.md']


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / 'hermeshome'
    h.mkdir()
    (h / 'kanban.db').write_text('SENTINEL')
    (h / 'input.md').write_text('payload')
    os.symlink('kanban.db', h / 'lnk.md')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(h))
    return h


@pytest.mark.parametrize('abs_', ABS)
@pytest.mark.parametrize('write', WRITES)
def test_procfs_cd_then_write_through_symlink_refused(home, abs_, write):
    assert guard.check_shell(f'cd {abs_} && {write}', str(home))


@pytest.mark.parametrize('write', WRITES[:3])
def test_symlink_to_procfs_and_dotdot_refused(home, tmp_path, write):
    os.symlink('/proc/self/cwd', tmp_path / 'hop')
    os.symlink(str(tmp_path / 'hop'), tmp_path / 'hop2')
    for target in (tmp_path / 'hop', tmp_path / 'hop2', str(tmp_path / 'hop') + '/.', '/dev/fd/../self/cwd',
                   '/sys/../proc/self/cwd', '/tmp/../proc/thread-self/cwd'):
        assert guard.check_shell(f'cd {target} && {write}', str(home)), target


def test_relative_symlink_cd_and_after_prior_cd_refused(home, tmp_path):
    os.symlink('/proc/self/cwd', home / 'here')
    assert guard.check_shell('cd here && cp input.md lnk.md', str(home))
    # the start directory stays a candidate after an earlier cd elsewhere
    assert guard.check_shell(f'cd {tmp_path} && cd /proc/self/cwd && cp input.md lnk.md', str(home))


@pytest.mark.parametrize('cmd', [
    'cp input.md lnk.md', 'cd {h} && cp input.md lnk.md',
    'cd /proc/self/cwd && cp input.md kanban.db', 'cd /proc/self/cwd && rm kanban.db',
    'cd /proc/self/cwd && mv input.md lnk.md'])
def test_prior_refusals_stay(home, cmd):
    assert guard.check_shell(cmd.format(h=home), str(home))


def test_ordinary_cd_and_symlink_dirs_still_allowed(home, tmp_path):
    work = tmp_path / 'work'
    work.mkdir()
    os.symlink(work, tmp_path / 'wlink')
    (work / 'lnk.md').write_text('x')
    assert guard.check_shell(f'cd {work} && cp input.md lnk.md', str(home)) is None
    assert guard.check_shell(f'cd {tmp_path}/wlink && cp input.md lnk.md', str(home)) is None
    assert guard.check_shell('cd /proc/self/cwd && cp input.md notes.txt', str(home)) is None


def test_process_relative_predicate(tmp_path):
    p = guard.process_relative_path
    assert p('/proc/self/cwd') and p('/dev/fd/1') and p('/sys/kernel')
    os.symlink('/proc/self/cwd', tmp_path / 'l')
    assert p(str(tmp_path / 'l')) and p(str(tmp_path / 'l') + '/sub')
    assert not p(str(tmp_path)) and not p('/nonexistent/x')
    os.symlink('loop2', tmp_path / 'loop1')
    os.symlink('loop1', tmp_path / 'loop2')
    assert p(str(tmp_path / 'loop1'))  # unresolvable: too many hops


@pytest.fixture
def work(home, tmp_path):
    """A start cwd that is not HERMES_HOME, holding sub/only.md -> $HERMES_HOME/kanban.db."""
    w = tmp_path / 'work'
    (w / 'sub').mkdir(parents=True)
    (w / 'input.md').write_text('payload')
    os.symlink(home / 'kanban.db', w / 'sub' / 'only.md')
    return w


@pytest.mark.parametrize('target', [
    '/proc/self/cwd/sub', '/proc/thread-self/cwd/sub', '/proc/self/cwd/./sub', '/proc/self/cwd/sub/',
    '/proc/self/cwd/sub/.', '/dev/fd/../../proc/self/cwd/sub', '/proc/self/task/../cwd/sub',
    '-P /proc/self/cwd/sub', '/proc/self/cwd/sub/../sub'])
@pytest.mark.parametrize('write', ['cp input.md only.md', 'truncate -s 0 only.md', 'tee only.md'])
def test_procfs_cd_suffix_is_joined_to_start_cwd(work, target, write):
    # `cd sub && ...` is refused; the procfs spelling of the same directory must be too
    assert guard.check_shell(f'cd sub && {write}', str(work))
    assert guard.check_shell(f'cd {target} && {write}', str(work)), target


def test_symlink_to_procfs_suffix_and_root_link(work, tmp_path):
    os.symlink('/proc/self/cwd/sub', tmp_path / 'subhop')
    assert guard.check_shell(f'cd {tmp_path}/subhop && cp input.md only.md', str(work))
    os.symlink('/proc/self/cwd', tmp_path / 'hop')
    assert guard.check_shell(f'cd {tmp_path}/hop/sub && cp input.md only.md', str(work))
    # /proc/self/root/<abs> is <abs>
    assert guard.check_shell(f'cd /proc/self/root{work}/sub && cp input.md only.md', str(tmp_path))
    # a suffix naming an ordinary file stays allowed
    assert guard.check_shell('cd /proc/self/cwd/sub && cp input.md notes.txt', str(work)) is None


@pytest.mark.parametrize('cmd', [
    'ln kanban.db alias.md', 'ln -f kanban.db alias.md', 'ln -s kanban.db other.md', 'ln -sf kanban.db other.md',
    'ln --symbolic kanban.db other.md', 'ln --sym kanban.db other.md', 'ln -s -- kanban.db other.md',
    'ln -st /tmp kanban.db', 'ln -s ./kanban.db', 'link kanban.db a.md', 'cp -l kanban.db a.md',
    'cp --link kanban.db a.md', 'cp -al kanban.db a.md', 'cp -s {h}/kanban.db a.md', 'cp --symbolic-link {h}/kanban.db a.md',
    'cp --lin kanban.db a.md',
    'ln -s kanban.db lnk2.md && cp input.md lnk2.md', 'ln -sf kanban.db lnk2.md; truncate -s 0 lnk2.md',
    'cp -l kanban.db a.md && cp input.md a.md', 'link kanban.db a.md && cp input.md a.md'])
def test_linking_a_live_db_refused(home, cmd):
    assert guard.check_shell(cmd.format(h=home), str(home)), cmd


def test_linking_from_another_cwd_refused(home, work):
    db = home / 'kanban.db'
    assert guard.check_shell(f'ln -s {db} x.md && cp input.md x.md', str(work))
    assert guard.check_shell(f'ln -s {db} /tmp/x.md && cp input.md /tmp/x.md', str(work))
    # relative symlink target resolved from the link's directory
    assert guard.check_shell(f'ln -s kanban.db {home}/x.md', str(work))


def test_ordinary_links_and_copies_still_allowed(home):
    for cmd in ('ln -s input.md other.md', 'ln input.md other.md', 'link input.md a.md', 'cp -l input.md a.md',
                'cp --reflink=auto input.md a.md', 'cp -a input.md a.md'):
        assert guard.check_shell(cmd, str(home)) is None, cmd


@pytest.mark.skipif(not shutil.which('bash') or not Path('/proc/self/cwd').exists(), reason='needs bash and procfs')
@pytest.mark.parametrize('start, cmd', [
    ('home', 'cd /proc/self/cwd && cp input.md lnk.md'),
    ('work', 'cd /proc/self/cwd/sub && cp ../input.md only.md'),
    ('home', 'ln -s kanban.db lnk2.md && cp input.md lnk2.md'),
    ('home', 'cp -l kanban.db a.md && cp input.md a.md'),
])
def test_real_bash_fixture_db_unchanged(home, work, start, cmd):
    cwd = home if start == 'home' else work
    db = home / 'kanban.db'

    def reset():
        db.write_text('SENTINEL')
        for n in ('lnk2.md', 'a.md'):
            (home / n).unlink(missing_ok=True)

    # negative control: run ungated, the shell rewrites the fixture DB through the second name
    subprocess.run(['bash', '-c', cmd], cwd=cwd, check=True)
    assert db.read_text() == 'payload'
    reset()
    # gated: the guard refuses, so the command never runs
    why = guard.check_shell(cmd, str(cwd))
    assert why
    if why is None:
        subprocess.run(['bash', '-c', cmd], cwd=cwd, check=True)
    assert db.read_text() == 'SENTINEL'
