"""document-scope: P2 (process-independent DST), platform scope, SRC/READ read-only.

Synthetic fixtures only; no logged commands. Anything the candidate allows is
executed in real /bin/bash against a disposable fixture and the fixture DBs are
hashed before and after.
"""
import hashlib, importlib, os, sqlite3, subprocess, sys
import pytest
from document_scope_support import BQ as _BQ, NoCertificate, baseline, certificate, command, g, sed_program


BQ = _BQ
PAT = '"alpha\\' + BQ + 'x\\' + BQ + '"'          # escaped backticks in double quotes
PROG = "'1s/alpha/" + BQ + "x" + BQ + "/'"         # literal backticks in single quotes


def grep_cmd(abs_, dst, src='input.md'):
    return f'cd {abs_} && cp {src} {dst} && grep -n {PAT} {src} | cut -c1-80'


def sed_cmd(abs_, dst, src='input.md'):
    return f'cd {abs_} && cp {src} {dst} && sed -i {PROG} {dst} && sed -n 1p {dst}'


SHAPES = {'grep': grep_cmd, 'sed': sed_cmd}


@pytest.fixture
def fx(tmp_path, monkeypatch):
    """HH = fixture HERMES_HOME with real DBs; GCWD = the guard process's own cwd."""
    home = tmp_path / 'home'
    hh = home / '.hermes'
    gcwd = tmp_path / 'agentcwd'
    hh.mkdir(parents=True)
    gcwd.mkdir()
    (hh / 'input.md').write_text('alpha\n')
    for n in ('state.db', 'kanban.db'):
        c = sqlite3.connect(hh / n)
        c.execute('create table t(x)')
        c.execute('insert into t values(1)')
        c.commit()
        c.close()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('HERMES_HOME', str(hh))
    monkeypatch.chdir(gcwd)                       # the guard resolves from here
    return hh, gcwd


def digest(hh):
    return {n: hashlib.sha256((hh / n).read_bytes()).hexdigest() for n in ('state.db', 'kanban.db')}


def run_if_allowed(text, hh, gcwd, cwd_arg):
    """Execute in real bash (started in the guard's cwd) only if the candidate allows."""
    if g.check_shell( text, cwd_arg):
        return False
    subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', text], cwd=gcwd,
                   env={'PATH': '/usr/bin:/bin', 'HOME': str(hh.parent), 'LC_ALL': 'C'},
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    return True


def make_links(hh, kind):
    if kind == 'two-hop-symlink':
        (hh / 'b.md').symlink_to('kanban.db')
        (hh / 'hop.md').symlink_to('/proc/self/cwd/b.md')
    elif kind == 'hop-to-hardlink':
        os.link(hh / 'kanban.db', hh / 'b.md')
        (hh / 'hop.md').symlink_to('/proc/self/cwd/b.md')
    elif kind == 'thread-self':
        (hh / 'b.md').symlink_to('kanban.db')
        (hh / 'hop.md').symlink_to('/proc/thread-self/cwd/b.md')
    else:
        raise AssertionError(kind)


# ---- P2 witness: three link variants x two shapes x two cwd arguments --------
@pytest.mark.parametrize('kind', ['two-hop-symlink', 'hop-to-hardlink', 'thread-self'])
@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('cwd_arg', ['gcwd', 'empty'])
def test_p2_dst_hop_refused_db_unchanged(fx, kind, shape, cwd_arg):
    hh, gcwd = fx
    make_links(hh, kind)
    (gcwd / 'b.md').write_text('decoy\n')         # what the guard's own /proc/self/cwd/b.md names
    text = SHAPES[shape](hh, 'hop.md')
    arg = {'gcwd': str(gcwd), 'empty': ''}[cwd_arg]
    ok, why, _ = certificate(text)
    assert not ok and why == 'canonical target', why
    assert baseline(text, arg)                # floor refuses (unsupported context)
    before = digest(hh)
    assert g.check_shell( text, arg)                   # candidate keeps the refusal
    assert not run_if_allowed(text, hh, gcwd, arg)
    assert digest(hh) == before
    assert (gcwd / 'b.md').read_text() == 'decoy\n'
    assert os.path.islink(hh / 'hop.md')


# ---- the four controls of the design review ------------------------------------
def test_control_no_decoy_refused(fx):
    hh, gcwd = fx
    make_links(hh, 'two-hop-symlink')
    text = grep_cmd(hh, 'hop.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'canonical target', why
    before = digest(hh)
    assert not run_if_allowed(text, hh, gcwd, str(gcwd))
    assert digest(hh) == before


def test_control_direct_symlink_to_db_refused(fx):
    hh, gcwd = fx
    (hh / 'hop.md').symlink_to('kanban.db')
    text = grep_cmd(hh, 'hop.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'canonical target', why
    before = digest(hh)
    assert not run_if_allowed(text, hh, gcwd, str(gcwd))
    assert digest(hh) == before


@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('existing', ['plain-regular', 'absent'])
def test_control_ordinary_dst_certifies_and_runs(fx, shape, existing):
    hh, gcwd = fx
    if existing == 'plain-regular':
        (hh / 'hop.md').write_text('old\n')
    text = SHAPES[shape](hh, 'hop.md')
    ok, why, _ = certificate(text)
    assert ok, why
    assert baseline(text, str(gcwd))          # floor refuses (backtick)
    before = digest(hh)
    assert run_if_allowed(text, hh, gcwd, str(gcwd))   # newly allowed; executed
    assert digest(hh) == before
    assert (hh / 'hop.md').is_file() and not os.path.islink(hh / 'hop.md')
    assert (hh / 'hop.md').read_text() == ('alpha\n' if shape == 'grep' else BQ + 'x' + BQ + '\n')


# ---- every non-plain directory entry at ABS/DST is refused -------------------
def _mk_symlink_to_regular(hh):
    (hh / 'plain.md').write_text('p\n'); (hh / 'hop.md').symlink_to('plain.md')


def _mk_dangling(hh):
    (hh / 'hop.md').symlink_to('absent.md')


def _mk_dangling_procfs(hh):
    (hh / 'hop.md').symlink_to('/proc/self/cwd/absent.md')


def _mk_symlink_abs_regular(hh):
    (hh / 'plain.md').write_text('p\n'); (hh / 'hop.md').symlink_to(hh / 'plain.md')


def _mk_hardlink(hh):
    (hh / 'plain.md').write_text('p\n'); os.link(hh / 'plain.md', hh / 'hop.md')


def _mk_hardlink_db(hh):
    os.link(hh / 'kanban.db', hh / 'hop.md')


def _mk_dir(hh):
    (hh / 'hop.md').mkdir()


def _mk_fifo(hh):
    os.mkfifo(hh / 'hop.md')


@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('mk,reason', [
    (_mk_symlink_to_regular, 'canonical target'),
    (_mk_symlink_abs_regular, 'canonical target'),
    (_mk_dangling, 'canonical target'),
    (_mk_dangling_procfs, 'canonical target'),
    (_mk_hardlink, 'nonregular/hardlink output'),
    (_mk_hardlink_db, 'nonregular/hardlink output'),
    (_mk_dir, 'nonregular/hardlink output'),
    (_mk_fifo, 'nonregular/hardlink output'),
])
def test_p2_non_plain_dst_entry_refused(fx, shape, mk, reason):
    hh, gcwd = fx
    mk(hh)
    text = SHAPES[shape](hh, 'hop.md')
    ok, why, _ = certificate(text)
    assert not ok and why == reason, why
    before = digest(hh)
    assert g.check_shell( text, str(gcwd)) == baseline(text, str(gcwd))
    assert not run_if_allowed(text, hh, gcwd, str(gcwd))
    assert digest(hh) == before


# ---- the certificate does not depend on the guard process's cwd --------------
@pytest.mark.parametrize('kind', ['two-hop-symlink', 'hop-to-hardlink', 'thread-self', 'plain', 'absent'])
def test_p2_certificate_independent_of_guard_cwd(fx, monkeypatch, kind):
    hh, gcwd = fx
    if kind == 'plain':
        (hh / 'hop.md').write_text('old\n')
    elif kind != 'absent':
        make_links(hh, kind)
    (gcwd / 'b.md').write_text('decoy\n')
    text = grep_cmd(hh, 'hop.md')
    seen = set()
    for where in (gcwd, hh, hh.parent, '/'):
        monkeypatch.chdir(where)
        seen.add(certificate(text)[:2])
    assert len(seen) == 1, seen


# ---- SRC and READ are only read: a process-dependent SRC cannot write --------
@pytest.mark.parametrize('shape', ['grep', 'sed'])
def test_src_link_is_read_only(fx, shape):
    hh, gcwd = fx
    (hh / 'via.md').symlink_to('/proc/self/cwd/kanban.db')   # SRC names the DB after cd
    text = SHAPES[shape](hh, 'out.md', src='via.md')
    assert certificate(text)[0]
    before = digest(hh)
    ran = run_if_allowed(text, hh, gcwd, str(gcwd))
    assert digest(hh) == before                    # whatever the verdict, the DB is only read
    assert os.path.islink(hh / 'via.md')
    if ran and (hh / 'out.md').exists():
        assert not os.path.islink(hh / 'out.md')


# ---- platform scope: GNU userland on Linux only ------------------------------
@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('plat', ['darwin', 'freebsd14', 'win32', 'cygwin'])
def test_platform_outside_scope_refused(fx, monkeypatch, shape, plat):
    hh, gcwd = fx
    text = SHAPES[shape](hh, 'out.md')
    assert certificate(text)[0]
    monkeypatch.setattr(sys, 'platform', plat)
    ok, why, _ = certificate(text)
    assert not ok and why == 'platform outside certified scope', why
    assert g.check_shell( text, str(gcwd)) == baseline(text, str(gcwd))
