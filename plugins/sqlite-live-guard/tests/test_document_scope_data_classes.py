"""Every literal data class (backtick, $PWD, $OLDPWD, ~+, ~-, ${...}, braces) in the two certified positions."""
import subprocess

import pytest

from document_scope_support import certificate, command, g


@pytest.mark.parametrize('marker', ['`data`', '$PWD', '$OLDPWD', '~+', '~-', '${NAME[0]}', '${NAME:-x}', '${X:=x}', '{data}'])
@pytest.mark.parametrize('kind', ['grep', 'sed'])
def test_all_literal_data_classes(tmp_path, marker, kind):
    if kind == 'sed':
        text = command(tmp_path).replace('`data`', marker)
    else:
        text = f"cd {tmp_path} && cp input.md output.md && grep -n '{marker}' input.md | cut -c1-80"
    ok, _, twin = certificate(text)
    assert ok
    assert g.check_shell(text) == g.check_shell(twin) is None
    # Not every marker alone triggers the floor (a brace needs a pipeline); these are
    # grammar/scope tests, not claimed baseline-RED counts. The RED classes are in test_document_scope.py.


@pytest.mark.parametrize('kind', ['grep', 'sed'])
def test_failed_cd_no_write(tmp_path, kind):
    text = command(tmp_path / 'absent', kind)
    assert certificate(text)[0]
    result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', text], cwd=tmp_path,
                            env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}, capture_output=True)
    assert result.returncode != 0
    assert not (tmp_path / 'output.md').exists()
