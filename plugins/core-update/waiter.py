"""Checked local-custody updater entry; state never selects code or argv.

Only the fixed installed runner is read through checked parent/file descriptors.
These checks are not independent source approval. An optional inherited digest
is enforced against the exact bytes compiled here. Exporting it does NOT prove
that an older runner checks it across its own reexec/detach boundaries.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

_spec = importlib.util.spec_from_file_location("core_update_custody", Path(__file__).with_name("custody.py"))
custody = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(custody)


def updater_path() -> Path:
    return Path.home() / ".hermes" / "sync-runner" / "hermes-sync"


def attested_source() -> bytes:
    """Legacy API name; returns locally checked bytes, NOT source attestation."""
    source = custody.read_checked_bytes(updater_path())
    custody.snapshot_digest(source)
    return source


def main() -> None:
    source = attested_source()
    # Validate even when a caller injects the legacy byte-source seam. Never
    # branch around malformed/empty pins and never reopen the pathname to exec.
    digest = custody.snapshot_digest(source)
    path = str(updater_path())
    command = "core" if sys.argv[1:] == ["--update"] else "core-waiter"
    for key in custody.UNTRUSTED_LOADER_ENV_KEYS:
        os.environ.pop(key, None)
    os.environ[custody.SNAPSHOT_SHA_ENV] = digest
    os.environ[custody.SNAPSHOT_PATH_ENV] = path
    sys.argv = [path, command]
    namespace = {"__name__": "__main__", "__file__": path, "__package__": None,
                 "__builtins__": __builtins__}
    exec(compile(source, path, "exec"), namespace)


if __name__ == "__main__":
    main()
