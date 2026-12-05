"""Lane selection controls only; not CP authority or wire behavior proofs."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('lane,expected', [('public', ['test_public']),
                                          ('trusted-private', ['test_direct', 'test_indirect', 'test_marked']),
                                          ('all', ['test_public', 'test_direct', 'test_indirect', 'test_marked'])])
def test_real_pytest_lane_fixture_closure(tmp_path, lane, expected):
    source = Path(__file__).resolve().parents[1]
    (tmp_path / 'conftest.py').write_text("pytest_plugins=['cp_test_lane']\n")
    (tmp_path / 'test_selection.py').write_text('''import pytest
@pytest.fixture
def cp_service():
    raise AssertionError('selection-only control must not execute fixtures')
@pytest.fixture
def indirect(cp_service): return cp_service
def test_public(): pass
def test_direct(cp_service): pass
def test_indirect(indirect): pass
@pytest.mark.cp_integration
def test_marked(): pass
''')
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(source), *sys.path]))
    result = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q',
                             '--terminal-cp-lane', lane, str(tmp_path)],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    actual = [line.split('::')[-1] for line in result.stdout.splitlines()
              if line.startswith('test_selection.py::')]
    assert actual == expected
    assert 'real-CP inventory=3' in result.stdout
    assert ('NOT full integration qualification' in result.stdout) == (lane == 'public')


def test_invalid_lane_fails_closed(tmp_path):
    source = Path(__file__).resolve().parents[1]
    (tmp_path / 'conftest.py').write_text("pytest_plugins=['cp_test_lane']\n")
    env = dict(os.environ, UT_TEST_CP_LANE='invalid',
               PYTHONPATH=os.pathsep.join([str(source), *sys.path]))
    result = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', str(tmp_path)],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode != 0
    assert 'Invalid UT_TEST_CP_LANE' in result.stderr


def test_trusted_lane_real_nested_no_core_policy_is_failure(tmp_path):
    source = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('HERMES_', 'AURORA_', 'UT_TEST_'))
           and k not in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV')}
    code = '''import sys, importlib.util
from pathlib import Path
sys.path[:] = [p for p in sys.path if not (Path(p) / 'hermes_cli').exists()]
sys.path.insert(0, sys.argv.pop(1))
assert importlib.util.find_spec('hermes_cli') is None
import pytest
sys.exit(pytest.main(sys.argv[1:]))
'''
    # The base interpreter avoids a core editable installation's meta finder;
    # adding only pytest's site does not execute that venv's .pth files.
    result = subprocess.run([getattr(sys, '_base_executable', sys.executable), '-I', '-c', code,
        str(Path(pytest.__file__).resolve().parents[1]), '-q',
        '--terminal-cp-lane', 'trusted-private', '--rootdir', str(source),
        '--basetemp', str(tmp_path / 'nested'), str(source / 'tests/test_cp_card_refusal.py')],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode != 0, result.stdout + result.stderr
    assert 'requires execution, not skips' in result.stderr
    assert '3 skipped' not in result.stdout


@pytest.mark.parametrize('kind', ['marker', 'skipif', 'runtime', 'xfail'])
def test_trusted_lane_cannot_pass_skipped_integration(tmp_path, kind):
    source = Path(__file__).resolve().parents[1]
    (tmp_path / 'conftest.py').write_text("pytest_plugins=['cp_test_lane']\n")
    decorate = {'marker': "@pytest.mark.skip(reason='selector control')\n",
                'skipif': "@pytest.mark.skipif(True, reason='selector control')\n"}.get(kind, '')
    body = "pytest.skip('selector control')" if kind == 'runtime' else "pytest.xfail('selector control')" if kind == 'xfail' else 'pass'
    (tmp_path / 'test_selector_skip.py').write_text('import pytest\n@pytest.mark.cp_integration\n' + decorate + 'def test_case():\n    ' + body + '\n')
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(source), *sys.path]))
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q',
        '--terminal-cp-lane', 'trusted-private', str(tmp_path)],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode != 0, result.stdout + result.stderr
    assert 'not skip' in result.stdout + result.stderr
