"""Local checked-byte custody, not independent source approval.

Only active plugin checks live here. Runner reexec, helpers and parser caches
remain the runner's separate boundary; exporting a digest does not close it.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

SNAPSHOT_SHA_ENV = "HERMES_CORE_UPDATE_SNAPSHOT_SHA256"
SNAPSHOT_PATH_ENV = "HERMES_CORE_UPDATE_SNAPSHOT_PATH"
UNTRUSTED_LOADER_ENV_KEYS = ("HERMES_SYNC_YAML_PATH", "HERMES_SYNC_REPO")
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")


def _directory(info):
    # Sticky shared ancestors such as /tmp are safe only when root owns them.
    # An arbitrary uid-owned sticky directory is not an exemption.
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
            or (info.st_mode & 0o022 and not
                (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
        raise ValueError("unsafe parent directory ownership or permissions")


@contextmanager
def checked_directory(path: Path):
    """Pin each canonical ancestor with openat/fstat; never reopen the raw path.

    Canonical parent symlinks (e.g. macOS /var) are allowed only through the
    checked resolved chain. Each next component is O_NOFOLLOW relative to its
    checked parent fd, so replacing a pathname cannot redirect the final read.
    No chmod, migration or private-group exception is performed here.
    """
    path = Path(path).absolute()
    # Check the spelling as well as its canonical destination. Otherwise a
    # writable alias directory could choose a different safe target at resolve.
    for ancestor in (path, *path.parents):
        info = ancestor.lstat()
        if stat.S_ISLNK(info.st_mode):
            if info.st_uid not in (0, os.getuid()):
                raise ValueError("unsafe parent symlink ownership or permissions")
        else:
            _directory(info)
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as exc:  # pathlib <=3.12 reports symlink loops this way
        raise ValueError("unsafe parent directory ownership or permissions: symlink loop") from exc
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(resolved.anchor, flags)
    try:
        _directory(os.fstat(fd))
        for component in resolved.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _directory(os.fstat(fd))
        yield fd
    finally:
        os.close(fd)


def read_checked_bytes(path: Path) -> bytes:
    path = Path(path)
    with checked_directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o022):
                raise ValueError("unsafe file ownership or permissions")
            return stream.read()


def read_checked_json(path: Path) -> dict:
    try:
        value = json.loads(read_checked_bytes(path))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def snapshot_digest(source: bytes) -> str:
    """Check the optional inherited pin against exactly the bytes to be compiled."""
    actual = hashlib.sha256(source).hexdigest()
    pinned = os.environ.get(SNAPSHOT_SHA_ENV)
    if pinned is not None:
        if not _SHA64.fullmatch(pinned):
            raise ValueError("malformed snapshot SHA-256 pin")
        if not hmac.compare_digest(pinned, actual):
            raise ValueError("runner snapshot SHA-256 mismatch")
    return actual


def is_contained_app_path(value, cu_dir: Path) -> bool:
    """Admit only canonical stage[/app] or builds/<sha40>[/app] directories.

    This is plugin admission, not validation of every bundle member or authority
    over the runner's later use. Storage symlinks escaping CU_DIR are refused.
    """
    if not isinstance(value, (str, Path)) or not str(value):
        return False
    raw = Path(value)
    if not raw.is_absolute() or ".." in raw.parts:
        return False
    try:
        # Resolve the parent only: a leaf symlink must never become admissible.
        canonical = raw.parent.resolve(strict=True) / raw.name
        root = Path(cu_dir).resolve(strict=True)
        parts = canonical.relative_to(root).parts
        if not ((parts[:1] == ("stage",) and len(parts) in (1, 2)) or
                (parts[:1] == ("builds",) and len(parts) in (2, 3)
                 and _SHA40.fullmatch(parts[1]))):
            return False
        # Preserve the supplied lexical ancestry too: resolving first must not
        # hide a writable alias parent that can redirect a later runner use.
        with checked_directory(raw.parent) as parent:
            fd = os.open(raw.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                info = os.fstat(fd)
                return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                        and not info.st_mode & 0o022)
            finally:
                os.close(fd)
    except (OSError, ValueError, RuntimeError):
        # Python <=3.12 uses RuntimeError for resolve() symlink loops.
        return False
