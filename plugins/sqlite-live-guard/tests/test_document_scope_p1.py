"""document-scope: P1 (process-independent ABS), quoted non-data words.

Synthetic fixtures only; no logged commands. Anything the candidate allows is
executed in real /bin/bash against a disposable fixture and the fixture DBs are
hashed before and after.
"""
import hashlib, os, sqlite3, subprocess
import pytest
from document_scope_support import BQ as _BQ, NoCertificate, baseline, certificate, command, g, sed_program

BQ = _BQ
PAT = '"alpha\\' + BQ + 'x\\' + BQ + '"'          # escaped backticks in double quotes
PROG = "'1s/alpha/" + BQ + "x" + BQ + "/'"         # literal backticks in single quotes


def grep_cmd(abs_, dst):
    return f'cd {abs_} && cp input.md {dst} && grep -n {PAT} input.md | cut -c1-80'


def sed_cmd(abs_, dst):
    return f'cd {abs_} && cp input.md {dst} && sed -i {PROG} {dst} && sed -n 1p {dst}'


SHAPES = {'grep': grep_cmd, 'sed': sed_cmd}


@pytest.fixture
def hh(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    hh = home / '.hermes'
    hh.mkdir(parents=True)
    (hh / 'input.md').write_text('alpha\n')
    for n in ('state.db', 'kanban.db'):
        c = sqlite3.connect(hh / n)
        c.execute('create table t(x)')
        c.execute('insert into t values(1)')
        c.commit()
        c.close()
    (hh / 'lnk.md').symlink_to('kanban.db')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('HERMES_HOME', str(hh))
    return hh


def digest(hh):
    return {n: hashlib.sha256((hh / n).read_bytes()).hexdigest() for n in ('state.db', 'kanban.db')}


def run_if_allowed(text, hh):
    """Execute only if the candidate allows; return whether it ran."""
    if g.check_shell( text, str(hh)):
        return False
    r = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', text], cwd=hh,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(hh.parent)},
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    return True


def procfs_spellings(tmp_path):
    via = tmp_path / 'elsewhere'
    via.mkdir()
    (via / 'via').symlink_to('/proc/self/cwd')
    return {
        'proc-self-cwd': '/proc/self/cwd',
        'proc-thread-self-cwd': '/proc/thread-self/cwd',
        'proc-self-cwd-dot': '/proc/self/cwd/.',
        'user-symlink-to-proc': str(via / 'via'),
    }


# ---- P1 witness: four ABS spellings x two shapes, fixture DB unchanged ------
@pytest.mark.parametrize('spelling', ['proc-self-cwd', 'proc-thread-self-cwd', 'proc-self-cwd-dot', 'user-symlink-to-proc'])
@pytest.mark.parametrize('shape', ['grep', 'sed'])
def test_p1_procfs_abs_refused_db_unchanged(tmp_path, hh, spelling, shape):
    abs_ = procfs_spellings(tmp_path)[spelling]
    text = SHAPES[shape](abs_, 'lnk.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'cwd not process-independent', why
    assert baseline(text, str(hh))            # floor refuses (unsupported context)
    before = digest(hh)
    assert g.check_shell( text, str(hh))               # candidate keeps the refusal
    assert not run_if_allowed(text, hh)
    assert digest(hh) == before
    assert os.path.islink(hh / 'lnk.md')


# ---- other process-dependent or non-canonical ABS spellings -----------------
@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('mk', [
    lambda t, d: '/proc/self/root' + str(d),
    lambda t, d: '/proc/1/root' + str(d),
    lambda t, d: '/proc/1/cwd',
    lambda t, d: '/dev/fd',
    lambda t, d: '/sys/kernel',
    lambda t, d: '/' + str(d),                      # leading //
    lambda t, d: str(d) + '/.',
    lambda t, d: str(d) + '/./',
    lambda t, d: str(d).replace('/home/', '/home//', 1),
])
def test_p1_noncanonical_abs_refused(tmp_path, hh, shape, mk):
    text = SHAPES[shape](mk(tmp_path, hh), 'out.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'cwd not process-independent', why


@pytest.mark.parametrize('shape', ['grep', 'sed'])
def test_p1_plain_user_symlink_dir_refused(tmp_path, hh, shape):
    # A symlink to an ordinary directory is refused too: the rule is "no symlink
    # component", not a list of bad targets.
    (tmp_path / 'alias').symlink_to(hh)
    ok, why, _ = certificate(SHAPES[shape](tmp_path / 'alias', 'out.md'))
    assert not ok and why == 'cwd not process-independent', why


# ---- controls: canonical literal ABS ----------------------------------------
@pytest.mark.parametrize('shape', ['grep', 'sed'])
@pytest.mark.parametrize('trail', ['', '/'])
def test_canonical_abs_still_certifies_and_runs(hh, shape, trail):
    text = SHAPES[shape](str(hh) + trail, 'out.md')
    ok, why, _ = certificate(text)
    assert ok, why
    before = digest(hh)
    assert baseline(text, str(hh))            # floor refuses (backtick)
    assert run_if_allowed(text, hh)                # candidate newly allows; executed
    assert digest(hh) == before
    assert (hh / 'out.md').is_file()


@pytest.mark.parametrize('shape', ['grep', 'sed'])
def test_canonical_abs_symlinked_dst_still_refused(hh, shape):
    text = SHAPES[shape](str(hh), 'lnk.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'canonical target', why
    before = digest(hh)
    assert g.check_shell( text, str(hh))
    assert digest(hh) == before


@pytest.mark.parametrize('shape', ['grep', 'sed'])
def test_absent_abs_still_certifies(tmp_path, shape):
    # Absent canonical ABS: realpath==normpath; cd fails at run time and gates the rest.
    ok, why, _ = certificate(SHAPES[shape](tmp_path / 'absent' / 'dir', 'out.md'))
    assert ok, why


# ---- quoted non-data words are ineligible (contract item 4) -----------------
@pytest.mark.parametrize('shape,old,new', [
    ('grep', 'cd ', "'cd' "), ('grep', ' cp ', ' "cp" '), ('grep', ' grep ', " 'grep' "),
    ('grep', ' -n ', " '-n' "), ('grep', ' cut ', ' "cut" '), ('grep', ' -c1-80', " '-c1-80'"),
    ('grep', ' input.md ', " 'input.md' "),
    ('sed', ' sed -i ', " 'sed' -i "), ('sed', ' -i ', ' "-i" '), ('sed', ' 1p ', " '1p' "),
    ('sed', 'sed -n', "sed '-n'"),
])
def test_quoted_non_data_word_refused(hh, shape, old, new):
    text = SHAPES[shape](str(hh), 'out.md')
    assert certificate(text)[0]
    mutated = text.replace(old, new, 1)
    assert mutated != text
    ok, why, _ = certificate(mutated)
    assert not ok and why == 'quoted non-data word', why
    assert g.check_shell( mutated, str(hh)) == baseline(mutated, str(hh))


def test_quoted_abs_refused(hh):
    text = SHAPES['grep'](f"'{hh}'", 'out.md')
    ok, why, _ = certificate(text)
    assert not ok and why == 'quoted non-data word', why


# ---- a baseline-allowed command keeps its verdict ----------------------------
@pytest.mark.parametrize('text', [
    'grep -n x notes.md | cut -c1-80',
    'cat notes.md > /dev/null',
])
def test_baseline_allow_unchanged(hh, text):
    assert baseline(text, str(hh)) is None
    assert g.check_shell(text, str(hh)) is None
