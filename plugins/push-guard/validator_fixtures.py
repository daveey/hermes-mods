"""Custody fixtures: real private ancestry, independent of pytest TMPDIR/umask."""
from pathlib import Path
import os
import pwd
import tempfile

import pytest


@pytest.fixture
def safe_validator_home():
    # Both TMPDIR and an archive/checkout may have group-writable ancestors
    # (e.g. a publisher running with umask 0002). HOME is synthetic in test-all,
    # so use the account home, not environment or Path.home() monkeypatches.
    # Never chmod external ancestors or bypass the real validator custody check.
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    with tempfile.TemporaryDirectory(prefix='.validator-fixture-', dir=account_home) as home:
        yield Path(home)


def secure_validator_path(path, home):
    """Secure only directories created by the fixture, never external ancestors."""
    cur = path.parent
    while cur != home:
        cur.chmod(0o700)
        cur = cur.parent
    home.chmod(0o700)
    path.chmod(0o600)
