"""Fixture custody must not inherit checkout, synthetic HOME or TMPDIR modes."""
import os
from pathlib import Path
import pwd
import stat

import land
import validator_fixtures


def test_validator_home_ignores_writable_checkout_and_environment(tmp_path, monkeypatch):
    unsafe = tmp_path / 'writable'
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)
    monkeypatch.setenv('HOME', str(unsafe))
    monkeypatch.setenv('TMPDIR', str(unsafe))
    monkeypatch.setattr(validator_fixtures, '__file__', str(unsafe / 'validator_fixtures.py'))
    monkeypatch.setattr(Path, 'home', lambda: unsafe)
    before = unsafe.stat().st_mode
    fixture = validator_fixtures.safe_validator_home.__wrapped__()
    home = next(fixture)
    try:
        assert home.parent == Path(pwd.getpwuid(os.getuid()).pw_dir)
        assert stat.S_IMODE(home.stat().st_mode) == 0o700
        land._verify_safe_parent_chain(home / 'validator')
        assert unsafe.stat().st_mode == before
    finally:
        fixture.close()
    assert not home.exists()
