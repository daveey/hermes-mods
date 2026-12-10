"""Sibling helpers are registered during execution and never mutate argv."""
import sys
from pathlib import Path

import pytest
from user_terminal_test_support import ut


def test_helper_registration_dataclass_and_cleanup(tmp_path):
    path = tmp_path / 'helper.py'
    path.write_text('from dataclasses import dataclass\nimport sys\n'
                    'registered = sys.modules[__name__]\n'
                    '@dataclass\nclass Value:\n    value: int\n')
    before = list(sys.argv)
    module = ut._load_helper_module(path)
    assert vars(module.registered) == vars(module)
    assert module.registered.__name__ == module.Value.__module__
    assert module.Value(7).value == 7
    assert module.__name__ not in sys.modules
    assert sys.argv == before
    assert ut._load_helper_vars(path)['Value'](9).value == 9


def test_failed_helper_registration_is_cleaned(tmp_path):
    path = tmp_path / 'broken.py'
    path.write_text('import sys\nassert __name__ in sys.modules\nraise ValueError(__name__)\n')
    before = list(sys.argv)
    with pytest.raises(ValueError) as caught:
        ut._load_helper_module(path)
    assert str(caught.value) not in sys.modules
    assert sys.argv == before


def test_authority_helpers_use_registered_loader(monkeypatch):
    monkeypatch.setattr(ut, '_ensure_core', lambda: None)
    lifecycle = ut._card_lifecycle_module()
    reconcile = ut._terminal_reconcile_module()
    assert callable(lifecycle.capture)
    assert callable(reconcile.enroll)
    assert lifecycle.__name__ not in sys.modules
    assert reconcile.__name__ not in sys.modules


def test_observer_projection_retains_exact_aliases_not_worker_credentials(monkeypatch):
    import os
    keys = ('HERMES_CONTROL_PLANE_URL', 'HERMES_AURORA_CP_URL',
            'HERMES_CONTROL_PLANE_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_AURORA_CP_TOKEN',
            'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_SESSIONS')
    expected = {key: str(index) for index, key in enumerate(keys)}
    for key, value in expected.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', 'never-observer')
    monkeypatch.setenv('HERMES_WORKER_ID', 'never-observer')
    monkeypatch.setattr(ut, 'launch_env', lambda: {'safe': 'base'})
    assert ut.watchdog_environment() == {'safe': 'base', **expected}
    supervision = ut._load_helper_module(Path(ut.__file__).with_name('cp_supervision.py'))
    assert supervision.OBSERVATION_KEYS == frozenset(keys)
    assert all(os.environ[key] == value for key, value in expected.items())
