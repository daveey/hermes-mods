"""Design brief V4R3 (t_01a22002cdcf9346): data-only backtick/brace/$PWD next to writes.

Two closed whole-command shapes only. Everything else keeps its floor verdict. Synthetic fixtures only.
"""
import os
import subprocess
import sys

import pytest

import document_scope_support as support
from document_scope_support import BQ, NoCertificate, baseline, certificate, command, g, sed_program


@pytest.mark.parametrize('kind', ['sed', 'grep'])
@pytest.mark.parametrize('marker', [BQ + 'data' + BQ, '$PWD', '~+', '{a,b}'])
def test_behavioral_red_green_guard_verdict_only(tmp_path, kind, marker):
    """Guard verdicts only (no certificate API): the floor refuses a backtick; the rule allows the closed shapes."""
    if kind == 'sed':
        text = command(tmp_path).replace('`data`', marker)
    else:
        text = f"cd {tmp_path} && cp input.md output.md && grep -n '{marker}' input.md | cut -c1-80"
    assert g.check_shell(text) is None
    if marker == BQ + 'data' + BQ:
        assert baseline(text).startswith(support.UNSUPPORTED)


@pytest.mark.parametrize('kind', ['sed', 'grep'])
def test_red_green_bytes(tmp_path, kind):
    (tmp_path / 'input.md').write_text('alpha`data`\nbeta\n')
    text = command(tmp_path, kind)
    assert baseline(text)                       # RED: the floor refuses
    ok, _, twin = certificate(text)
    assert ok and g.check_shell(text) is None   # GREEN: the rule allows
    assert g.check_shell(text) == g.check_shell(twin)
    result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', text], cwd=tmp_path,
                            env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / 'output.md').read_text() == ('`data``data`\n{note}\n' if kind == 'sed' else 'alpha`data`\nbeta\n')
    assert not (tmp_path / 'data').exists()


@pytest.mark.parametrize('tail', [
    "sed -i '1s/a/`x`/e' output.md && sed -n 1p output.md",
    "sed -i '1s/a/`x`/w state.db' output.md && sed -n 1p output.md",
    "sed -i 'e rm `x` state.db' output.md && sed -n 1p output.md",
    "bash '`x`'",
    "grep -n \"`x`\" input.md | cut -c1-80",
    "sed -i \"1s/a/`x`/\" output.md && sed -n 1p output.md",
])
def test_witness_executed_position_still_refused(tmp_path, tail):
    text = f'cd {tmp_path} && cp input.md output.md && ' + tail
    assert not certificate(text)[0]
    assert g.check_shell(text)
    assert g.check_shell(text) == baseline(text)


@pytest.mark.parametrize('consumer', ['sh', 'env', 'sudo', 'ssh', 'xargs', 'parallel', 'watch', 'timeout', 'nice', 'nohup',
                                      'python3', 'perl', 'ruby', 'node', 'deno', 'php', 'awk', 'sqlite3', 'find', 'eval',
                                      'source', '.', 'exec', 'command', 'builtin', 'trap', 'git', 'tar', 'rsync'])
def test_consumers(tmp_path, consumer):
    text = command(tmp_path).replace('sed -i', consumer + ' -i', 1)
    assert not certificate(text)[0]
    assert g.check_shell(text)


@pytest.mark.parametrize('extra', ['; bash output.md', ' && source output.md', ' | bash', '\nexec bash output.md',
                                   ' && git status', ' && trap x EXIT', ' &', ';', '\n'])
def test_suffix(tmp_path, extra):
    assert not certificate(command(tmp_path) + extra)[0]


@pytest.mark.parametrize('s', ['1s/a/b/e', '1s/a/b/w foo', '1s/a/b/;e id', '1s/a/b/\nq', '1s/a/b/;', 's//b/', '1s/a/b/2',
                               's#a#b#', '1s/a/b/; 2w file', '1s/a/b/; 2r file'])
def test_sed_language(s):
    with pytest.raises(NoCertificate):
        sed_program(s)


@pytest.mark.parametrize('exp', ['$PWD', '$OLDPWD', '~+', '~-', '${A}', '${A[0]}', '${A:-x}', '${A-x}', '${A=x}', '${A:=x}'])
def test_expansion(tmp_path, exp):
    assert not certificate(command(tmp_path).replace('input.md', exp, 1))[0]


def test_links(tmp_path):
    real = tmp_path / 'state.db'
    real.write_text('sentinel')
    target = tmp_path / 'output.md'
    target.symlink_to(real)
    assert not certificate(command(tmp_path))[0]
    target.unlink()
    target.hardlink_to(real)
    assert not certificate(command(tmp_path))[0]
    assert real.read_text() == 'sentinel'


def test_twin_veto(tmp_path, monkeypatch):
    text = command(tmp_path)
    assert certificate(text)[0]
    real = g.check_shell
    monkeypatch.setattr(g, 'check_shell', lambda t, c='': real(t, c) if t == text else 'twin veto')
    assert g.check_shell(text).startswith(support.UNSUPPORTED)


def test_original_veto(tmp_path, monkeypatch):
    text = command(tmp_path)
    assert certificate(text)[0] and g.check_shell(text) is None
    real = support.ctx._check
    monkeypatch.setattr(support.ctx, '_check', lambda t, *a: 'original veto' if t == text else real(t, *a))
    assert g.check_shell(text) == 'original veto'


def test_nested_scope_gets_no_exemption(tmp_path):
    inner = command(tmp_path)
    for wrapped in (f"bash -c '{inner}'".replace("'`data`'", '"x"'), f'ssh host "{inner}"'):
        assert g.check_shell(wrapped) == baseline(wrapped)


@pytest.mark.parametrize('kind', ['sed', 'grep'])
def test_nice_prefix_does_not_change_the_verdict(tmp_path, kind):
    prefix = ('# kanban-worker-nice terminal floor\n'
              'if [ "$(nice)" -lt 10 ]; then renice -n 10 -p "${BASHPID:-$$}" >/dev/null || exit $?; fi\n')
    text = command(tmp_path, kind)
    assert g.check_shell(prefix + text) == g.check_shell(text) is None
    assert baseline(prefix + text) == baseline(text)


def test_kanban_release_row_stays_refused(tmp_path):
    """HERMES-NOTE row: braces in a grep -oE quantifier next to a redirect is not either closed shape."""
    text = ('hermes kanban release t_x --seen 1 --note "n" --json > ' + str(tmp_path) + '/r.out 2>&1; echo rc=$?; '
            "grep -oE '\"(message|status)\": ?(\"[^\"]{0,220}\"|[0-9a-z]+)' " + str(tmp_path) + '/r.out | head -12')
    assert not certificate(text)[0]
    assert g.check_shell(text) == baseline(text)


# ---- review notes carried by the build ------------------------------------------------------------
def test_live_db_identity_on_dst_refused(tmp_path, monkeypatch):
    home = tmp_path / 'home' / '.hermes'
    home.mkdir(parents=True)
    (home / 'kanban.db').write_text('db')
    (home / 'input.md').write_text('alpha\n')
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_HOME', str(home))
    text = command(home)
    assert certificate(text)[0]                               # absent DST certifies
    (home / 'output.md').write_text('old\n')
    assert certificate(text)[0]                               # ordinary file certifies
    st = os.stat(home / 'kanban.db')
    assert (st.st_dev, st.st_ino) in support.ctx._doc_live_identities(g)
    # A single-link entry that is the same inode as a live DB (a bind mount) is refused.
    monkeypatch.setattr(support.ctx, '_doc_live_identities',
                        lambda guard: {(os.lstat(home / 'output.md').st_dev, os.lstat(home / 'output.md').st_ino)})
    ok, why, _ = certificate(text)
    assert not ok and why == 'canonical target'
    assert g.check_shell(text) == baseline(text)


@pytest.mark.parametrize('backend', ['docker', 'ssh', 'modal', 'singularity', 'daytona'])
@pytest.mark.parametrize('kind', ['sed', 'grep'])
def test_non_local_terminal_backend_withholds_certificate(tmp_path, monkeypatch, backend, kind):
    text = command(tmp_path, kind)
    for local in ('local', ''):
        monkeypatch.setenv('TERMINAL_ENV', local)
        assert certificate(text)[0]
    monkeypatch.delenv('TERMINAL_ENV')
    assert certificate(text)[0]
    monkeypatch.setenv('TERMINAL_ENV', backend)
    ok, why, _ = certificate(text)
    assert not ok and why == 'terminal backend is not local'
    assert g.check_shell(text) == baseline(text) and g.check_shell(text)


def _abs_cmd(abs_, dst='out.md'):
    return f'cd {abs_} && cp input.md {dst} && grep -n "alpha\\{BQ}x\\{BQ}" input.md | cut -c1-80'


def test_symlink_loops_fail_closed(tmp_path):
    (tmp_path / 'loopa').symlink_to('loopb')
    (tmp_path / 'loopb').symlink_to('loopa')
    (tmp_path / 'self').symlink_to('self')
    for abs_ in (tmp_path / 'loopa', tmp_path / 'self', tmp_path / 'loopa' / 'x'):
        ok, why, _ = certificate(_abs_cmd(abs_))
        assert not ok, why


@pytest.mark.skipif(os.geteuid() == 0, reason='root ignores mode 000')
def test_unreadable_component_fails_closed(tmp_path):
    locked = tmp_path / 'locked'
    locked.mkdir()
    (locked / 'in').symlink_to(tmp_path)
    os.chmod(locked, 0)
    try:
        ok, why, _ = certificate(_abs_cmd(locked / 'in', 'kanban.md'))
        assert not ok, why
    finally:
        os.chmod(locked, 0o700)


def test_dst_lstat_error_other_than_enoent_fails_closed(tmp_path):
    (tmp_path / 'afile').write_text('x')
    ok, why, _ = certificate(_abs_cmd(tmp_path / 'afile'))   # ENOTDIR under a regular file
    assert not ok


def test_platform_is_linux_only(tmp_path, monkeypatch):
    text = command(tmp_path)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    ok, why, _ = certificate(text)
    assert not ok and why == 'platform outside certified scope'
