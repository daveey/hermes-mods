"""Local file, parent-chain, snapshot, helper, parser-cache and staged-app custody for core-update.

Important trust-boundary note: owner/mode and parent-directory checks enforce local host
custody only. They are NOT independent content attestation unless pinned to an independently
reviewed SHA-256 digest.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Dict, Mapping, Optional, Tuple

SNAPSHOT_SHA_ENV = "HERMES_CORE_UPDATE_SNAPSHOT_SHA256"
SNAPSHOT_PATH_ENV = "HERMES_CORE_UPDATE_SNAPSHOT_PATH"
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")

# Environment variables that must never redirect helper or parser loading in full-authority runs.
UNTRUSTED_LOADER_ENV_KEYS = ("HERMES_SYNC_YAML_PATH", "HERMES_SYNC_REPO")


def verify_safe_parent_chain(path: Path, *, uid: Optional[int] = None) -> None:
    """Reject foreign-owned or non-sticky group/other-writable ancestor directories."""
    expected_uid = os.getuid() if uid is None else uid
    # Walk from immediate parent up to filesystem root using lstat on the unresolved path
    # and on the resolved realpath so symlinked parent components are also checked.
    checked: set[Path] = set()
    for base in (path.parent, path.parent.resolve()):
        cur = base
        while True:
            if cur not in checked:
                checked.add(cur)
                st = os.lstat(cur)
                if stat.S_ISLNK(st.st_mode):
                    # Follow system symlinks like /var -> /private/var only if owned by root/uid;
                    # verify the resolved target via the resolved walk as well.
                    if st.st_uid not in (0, expected_uid):
                        raise ValueError(f"foreign owner on parent symlink {cur}")
                    st = os.stat(cur)
                if not stat.S_ISDIR(st.st_mode):
                    raise ValueError(f"non-directory parent component {cur}")
                if st.st_uid not in (0, expected_uid):
                    raise ValueError(f"foreign owner on parent directory {cur}")
                if (st.st_mode & 0o022) and not (st.st_mode & stat.S_ISVTX):
                    raise ValueError(f"unsafe writable parent directory {cur}")
            if cur.parent == cur:
                break
            cur = cur.parent


def read_checked_bytes(path: Path, *, uid: Optional[int] = None,
                       check_parents: bool = True) -> Tuple[bytes, str]:
    """Read regular file bytes via O_NOFOLLOW + fstat (uid, no g/o write) and return (bytes, sha256)."""
    expected_uid = os.getuid() if uid is None else uid
    if check_parents:
        verify_safe_parent_chain(path, uid=expected_uid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or (info.st_mode & 0o022):
            raise ValueError("unsafe file ownership or permissions")
        data = stream.read()
    return data, hashlib.sha256(data).hexdigest()


def read_checked_json(path: Path, *, uid: Optional[int] = None,
                      check_parents: bool = True) -> Dict[str, Any]:
    """Checked fd/fstat JSON dict read matching plugin _read_state custody boundary."""
    try:
        raw, _ = read_checked_bytes(path, uid=uid, check_parents=check_parents)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def verify_snapshot_binding(path: Path, *, expected_sha: Optional[str] = None,
                            uid: Optional[int] = None) -> Tuple[bytes, str]:
    """F1: Read checked runner snapshot bytes and enforce inherited SHA-256 binding when present."""
    data, actual_sha = read_checked_bytes(path, uid=uid, check_parents=True)
    pinned = expected_sha if expected_sha is not None else os.environ.get(SNAPSHOT_SHA_ENV)
    if pinned is not None:
        if not isinstance(pinned, str) or not _SHA64_RE.fullmatch(pinned):
            raise ValueError("malformed snapshot SHA-256 pin")
        if not hmac.compare_digest(actual_sha, pinned):
            raise ValueError("runner snapshot SHA-256 mismatch across execution boundary")
    return data, actual_sha


def managed_waiter_python(home: Optional[Path] = None, *, uid: Optional[int] = None) -> list[str]:
    """F1: Launch waiter.py via the managed parser-equipped Python when safe, always retaining -I."""
    expected_uid = os.getuid() if uid is None else uid
    root = home if home is not None else Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    candidates = [
        root / "hermes-agent" / ".venv" / "bin" / "python3",
        root / "hermes-agent" / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        try:
            if not candidate.exists():
                continue
            verify_safe_parent_chain(candidate, uid=expected_uid)
            resolved = candidate.resolve(strict=True)
            verify_safe_parent_chain(resolved, uid=expected_uid)
            st = os.stat(resolved)
            if (stat.S_ISREG(st.st_mode) and st.st_uid in (0, expected_uid)
                    and not (st.st_mode & 0o022) and os.access(resolved, os.X_OK)):
                return [str(candidate), "-I"]
        except (OSError, ValueError):
            continue
    return ["/usr/bin/python3", "-I"]


def load_checked_sibling_helper(runner_dir: Path, filename: str, *, expected_sha: str,
                                uid: Optional[int] = None) -> bytes:
    """F2: Load a runner-directory helper ONLY from runner_dir with fd/fstat + content pin.

    Never searches HERMES_SYNC_REPO, checkout trees, HOME/scripts or ~/.hermes/scripts.
    """
    if "/" in filename or "\\" in filename or filename in ("", ".", ".."):
        raise ValueError("helper filename must be a single path segment")
    if not isinstance(expected_sha, str) or not _SHA64_RE.fullmatch(expected_sha):
        raise ValueError("helper content pin must be a lowercase 64-hex SHA-256")
    helper_path = runner_dir / filename
    data, actual_sha = read_checked_bytes(helper_path, uid=uid, check_parents=True)
    if not hmac.compare_digest(actual_sha, expected_sha):
        raise ValueError("helper SHA-256 mismatch")
    return data


def _is_within(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def read_checked_yaml_runtime(cache_path: Path, *, managed_root: Path,
                              inherited_env: Optional[Mapping[str, str]] = None,
                              verified_reexec_token: Optional[str] = None,
                              uid: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """F3: Checked read of yaml-runtime.json constraining interpreter and import_roots to managed_root.

    Inherited HERMES_SYNC_YAML_PATH is rejected unless accompanied by this process's own verified
    re-exec token. Returns None when the cache is absent, unsafe, or points outside managed_root
    (preserving the safe no-parser warning fallback).
    """
    expected_uid = os.getuid() if uid is None else uid
    env = os.environ if inherited_env is None else inherited_env
    if env.get("HERMES_SYNC_YAML_PATH") and not verified_reexec_token:
        return None
    try:
        managed_real = managed_root.resolve(strict=True)
        verify_safe_parent_chain(managed_real, uid=expected_uid)
        raw, _ = read_checked_bytes(cache_path, uid=expected_uid, check_parents=True)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    interp = data.get("interpreter")
    roots = data.get("import_roots")
    if not isinstance(interp, str) or not interp.strip():
        return None
    if roots is None:
        roots = []
    if not isinstance(roots, list) or not all(isinstance(r, str) and r.strip() for r in roots):
        return None
    try:
        interp_path = Path(interp)
        verify_safe_parent_chain(interp_path, uid=expected_uid)
        interp_real = interp_path.resolve(strict=True)
        if not _is_within(interp_real, managed_real):
            return None
        verify_safe_parent_chain(interp_real, uid=expected_uid)
        st = os.stat(interp_real)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, expected_uid) or (st.st_mode & 0o022):
            return None
        checked_roots: list[str] = []
        for entry in roots:
            rpath = Path(entry)
            verify_safe_parent_chain(rpath, uid=expected_uid)
            rreal = rpath.resolve(strict=True)
            if not _is_within(rreal, managed_real):
                return None
            verify_safe_parent_chain(rreal, uid=expected_uid)
            rst = os.stat(rreal)
            if not stat.S_ISDIR(rst.st_mode) or rst.st_uid not in (0, expected_uid) or (rst.st_mode & 0o022):
                return None
            checked_roots.append(str(rreal))
    except (OSError, ValueError):
        return None
    return {"interpreter": str(interp_real), "import_roots": checked_roots}


def is_contained_app_path(app_path: Any, cu_dir: Path, *, uid: Optional[int] = None) -> bool:
    """F4: Constrain staged app_path realpath to CU_DIR/stage or CU_DIR/builds/<sha40>.

    Rejects symlinks, outside paths, foreign ownership, group/other writable permissions,
    and unsafe parent chains. Accepts either the stage/build root directory itself or a
    single-segment app bundle directory inside it (e.g. stage/Hermes.app, builds/<sha40>/Hermes.app).
    """
    if not isinstance(app_path, (str, Path)):
        return False
    text = str(app_path).strip()
    if not text:
        return False
    expected_uid = os.getuid() if uid is None else uid
    raw = Path(text)
    try:
        if not raw.is_absolute():
            return False
        # Reject symlink at app_path itself (never follow a staged symlink out or in).
        lst = os.lstat(raw)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
            return False
        if lst.st_uid != expected_uid or (lst.st_mode & 0o022):
            return False
        verify_safe_parent_chain(raw, uid=expected_uid)
        cu_real = cu_dir.resolve(strict=True)
        app_real = raw.resolve(strict=True)
        rel = app_real.relative_to(cu_real)
    except (OSError, ValueError):
        return False
    parts = rel.parts
    if not parts:
        return False
    if parts[0] == "stage" and len(parts) in (1, 2):
        return True
    if parts[0] == "builds" and len(parts) in (2, 3) and _SHA40_RE.fullmatch(parts[1]):
        return True
    return False
