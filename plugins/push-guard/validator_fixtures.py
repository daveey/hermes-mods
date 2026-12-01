"""Custody fixtures: real private ancestry, independent of pytest TMPDIR/umask."""
from pathlib import Path
import tempfile

import pytest


@pytest.fixture
def safe_validator_home():
    # TMPDIR may itself have writable ancestors. Stay inside this owned checkout;
    # fail the real custody check if its ancestry is unsafe, never skip it.
    with tempfile.TemporaryDirectory(prefix='.validator-fixture-', dir=Path(__file__).parent) as home:
        yield Path(home)


def secure_validator_path(path, home):
    """Secure only directories created by the fixture, never external ancestors."""
    cur = path.parent
    while cur != home:
        cur.chmod(0o700)
        cur = cur.parent
    home.chmod(0o700)
    path.chmod(0o600)
