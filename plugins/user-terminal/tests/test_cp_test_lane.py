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
