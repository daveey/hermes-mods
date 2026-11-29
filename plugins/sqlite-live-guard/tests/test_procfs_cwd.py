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


def test_hard_link_of_live_db_refused_symlink_allowed(home):
    assert guard.check_shell('ln kanban.db alias.md', str(home))
    assert guard.check_shell('ln -f kanban.db alias.md', str(home))
    assert guard.check_shell('ln -s kanban.db other.md', str(home)) is None
    assert guard.check_shell('ln -sf kanban.db other.md', str(home)) is None
    assert guard.check_shell('ln --symbolic kanban.db other.md', str(home)) is None


@pytest.mark.skipif(not shutil.which('bash') or not Path('/proc/self/cwd').exists(), reason='needs bash and procfs')
def test_real_bash_fixture_db_unchanged(home):
    cmd = 'cd /proc/self/cwd && cp input.md lnk.md'
    # negative control: the shell really lands in its start directory and rewrites the DB through the symlink
    subprocess.run(['bash', '-c', cmd], cwd=home, check=True)
    assert (home / 'kanban.db').read_text() == 'payload'
    (home / 'kanban.db').write_text('SENTINEL')
    # gated: the guard refuses, so the command never runs
    why = guard.check_shell(cmd, str(home))
    assert why
    if why is None:
        subprocess.run(['bash', '-c', cmd], cwd=home, check=True)
    assert (home / 'kanban.db').read_text() == 'SENTINEL'
