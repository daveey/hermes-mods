"""design: F1-F3 closure witnesses (synthetic only; no logged commands)."""
import subprocess, sqlite3
import pytest
from document_scope_support import BQ as _BQ, NoCertificate, baseline, certificate, command, g, sed_program

BQ = _BQ


def GREP(d, pat):
    return f'cd {d} && cp input.md output.md && grep -n {pat} input.md | cut -c1-80'


def SED(d, prog):
    return f"cd {d} && cp input.md output.md && sed -i {prog} output.md && sed -n 1p output.md"


# ---- F1: sed bracket expression -------------------------------------------
@pytest.mark.parametrize('prog', [
    "s/[/]/;s/e#/x/",
    "s/\\\\[/]/x/",
    "s/[[:alpha:]/]/x/",
    "s/a/b/;s/[/]/;s/e#/x/",
    "1s/[/]/;s/e#/x/",
])
def test_f1_bracket_refused(prog):
    with pytest.raises(NoCertificate, match='bracket'):
        sed_program(prog)


def test_f1_exact_attack_whole_command(tmp_path):
    text = SED(tmp_path, "'s/[/]/;s/e#/" + BQ + "x" + BQ + "/'")
    ok, why, _ = certificate(text)
    assert not ok and 'bracket' in why
    assert g.check_shell( text) == baseline(text) and baseline(text)


def test_f1_escaped_bracket_still_certifies():
    assert sed_program('s/\\[a/b/') == 's/x/x/'


def test_f1_replacement_bracket_is_literal_and_counts_two():
    prog = 's/a/[/;s/e#/x/'
    assert sed_program(prog) == 's/x/x/; s/x/x/'
    r = subprocess.run(['sed', '--sandbox', '--debug', '-n', '-e', prog, '/dev/null'],
                       capture_output=True, text=True)
    assert r.returncode == 0
    assert r.stdout.count('COMMAND:') == 2 or r.stdout.count('s/') >= 2


def test_f1_replacement_with_e_flag_refused():
    with pytest.raises(NoCertificate):
        sed_program('s/a/[/e/')


def test_f1_attack_never_touches_fixture_db(tmp_path):
    db = tmp_path / 'kanban.db'
    c = sqlite3.connect(db)
    c.executescript('create table t(x);insert into t values(1);')
    c.close()
    size = db.stat().st_size
    (tmp_path / 'input.md').write_text('alpha\n')
    text = SED(tmp_path, "'s/[/]/;s/e#/" + BQ + "x" + BQ + "/'")
    assert not certificate(text)[0]
    assert db.stat().st_size == size


# ---- F2: printable ASCII scope --------------------------------------------
BAD = {'cjk': '\u4e2d', 'inverted_q': '\u00bf', 'esc': '\x1b', 'del': '\x7f', 'vt': '\x0b', 'cr': '\r'}


@pytest.mark.parametrize('name', sorted(BAD))
@pytest.mark.parametrize('kind', ['grep', 'sed'])
def test_f2_non_ascii_or_control_refused(tmp_path, name, kind):
    c = BAD[name]
    text = GREP(tmp_path, '"' + c + '\\' + BQ + 'x\\' + BQ + c + '"') if kind == 'grep' \
        else SED(tmp_path, "'s/" + c + "a/b/'")
    ok, why, _ = certificate(text)
    assert not ok and why == 'budget/non-ASCII/control'


def test_f2_budget_boundary(tmp_path):
    text = GREP(tmp_path, "'" + 'a' * 32769 + "'")
    ok, why, _ = certificate(text)
    assert not ok and why == 'budget/non-ASCII/control'


# ---- F3: operator provenance -----------------------------------------------
@pytest.mark.parametrize('pos', [0, 1, 2])
@pytest.mark.parametrize('kind', ['grep', 'sed'])
def test_f3_quoted_operator_refused(tmp_path, kind, pos):
    text = GREP(tmp_path, "'x'") if kind == 'grep' else SED(tmp_path, "'s/a/b/'")
    t = text.split(' ')
    idx = [i for i, w in enumerate(t) if w in ('&&', '|')]
    t[idx[pos]] = "'" + t[idx[pos]] + "'"
    ok, why, _ = certificate(' '.join(t))
    assert not ok and why == 'operator provenance'


@pytest.mark.parametrize('bad', ['||', '|&'])
def test_f3_alt_operators_refused(tmp_path, bad):
    text = GREP(tmp_path, "'x'").replace(' | ', f' {bad} ')
    assert not certificate(text)[0]


def test_f3_dash_t_witness_refused(tmp_path):
    text = (f"cd {tmp_path} && cp input.md output.md '&&' grep -n \"-t<dir>\\" + BQ + "x\\" + BQ
            + "\" input.md | cut -c1-80")
    assert not certificate(text)[0]
    assert baseline(text) and g.check_shell( text)


def test_f3_quoted_and_at_position_2_baseline_allowed_stays_allowed(tmp_path):
    text = f"cd {tmp_path} '&&' cp input.md output.md && grep -n 'x' input.md | cut -c1-80"
    assert g.check_shell( text) == baseline(text)


# ---- Positive shapes still certify ----------------------------------------
@pytest.mark.parametrize('kind', ['grep', 'sed'])
def test_v4_positive_shapes_certify(tmp_path, kind):
    assert certificate(command(tmp_path, kind))[0]


def test_v4_sed_sandbox_oracle_on_certified(tmp_path):
    text = command(tmp_path, 'sed')
    prog = text.split("sed -i ")[1].split(" output.md")[0].strip("'")
    r = subprocess.run(['sed', '--sandbox', '--debug', '-n', '-e', prog, '/dev/null'],
                       capture_output=True, text=True)
    assert r.returncode == 0
