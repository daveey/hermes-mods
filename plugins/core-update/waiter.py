"""Checked local-custody updater entry point; state.json never selects code or argv.

Only the fixed installed runner path is used, after parent-chain and fd/fstat checks (regular file,
current uid, no group/other write, safe ancestor directories). Owner/mode checks are local custody
checks only, NOT independent content attestation unless pinned via HERMES_CORE_UPDATE_SNAPSHOT_SHA256.
The snapshot bytes read from the opened fd are hashed and executed directly, and the snapshot SHA-256
is exported so any child or re-exec verifies the exact same bytes. Untrusted loader environment
variables (HERMES_SYNC_YAML_PATH, HERMES_SYNC_REPO) are scrubbed before execution.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import sys
from typing import Optional, Tuple

_custody_spec = importlib.util.spec_from_file_location("core_update_custody", Path(__file__).with_name("custody.py"))
custody = importlib.util.module_from_spec(_custody_spec)
_custody_spec.loader.exec_module(custody)


def updater_path() -> Path:
    # This is the installed runner, not a path supplied by state.json or argv.
    return Path.home() / ".hermes" / "sync-runner" / "hermes-sync"


def checked_snapshot_source(expected_sha: Optional[str] = None) -> Tuple[bytes, str]:
    """Read the installed runner once via O_NOFOLLOW + fstat + safe parent-chain checks.

    Returns (bytes, sha256_hex). Fails closed if any parent directory is foreign or writable,
    if the file is a symlink/non-regular/foreign/writable, or if expected_sha (or inherited
    HERMES_CORE_UPDATE_SNAPSHOT_SHA256) does not match.
    """
    return custody.verify_snapshot_binding(updater_path(), expected_sha=expected_sha)


def attested_source() -> bytes:
    """Compatibility shim returning locally checked runner bytes (NOT content attestation)."""
    source, _ = checked_snapshot_source()
    return source


def main() -> None:
    # Read and verify the snapshot once; honor any inherited snapshot SHA-256 pin.
    # Call through attested_source() when no explicit pin is set so existing test seams
    # overriding attested_source continue to inject a verified snapshot cleanly.
    if os.environ.get(custody.SNAPSHOT_SHA_ENV):
        source, sha256 = checked_snapshot_source()
    else:
        source = attested_source()
        sha256 = hashlib.sha256(source).hexdigest()
    path = str(updater_path())
    command = "core" if sys.argv[1:] == ["--update"] else "core-waiter"
    for key in custody.UNTRUSTED_LOADER_ENV_KEYS:
        os.environ.pop(key, None)
    os.environ[custody.SNAPSHOT_SHA_ENV] = sha256
    os.environ[custody.SNAPSHOT_PATH_ENV] = path
    sys.argv = [path, command]
    namespace = {"__name__": "__main__", "__file__": path, "__package__": None,
                 "__builtins__": __builtins__}
    exec(compile(source, path, "exec"), namespace)


if __name__ == "__main__":
    main()
