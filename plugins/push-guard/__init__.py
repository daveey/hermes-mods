"""push-guard: refuse direct `git push` of code to a guarded branch; point at the repo's landing path.

``pre_tool_call`` checks terminal / process / execute_code (and nested ``tool_call``) for `git push` whose destination
is a guarded branch (``$HERMES_HOME/push-guards.json``, see guard.py). A merge-train guard blocks it unless every
changed file is in an allowed path (docs); a ``require_check`` guard blocks it unless the pushed sha's named CI
check-run is ``success``, and holds every `gh pr merge` to the same rule (admin credentials can bypass
branch protection without --admin), as well as REST ``PUT .../pulls/<n>/merge`` (gh api, curl, Python HTTP); GraphQL
merge mutations on a guarded repo and ``gh pr merge --auto`` on a require_check branch are refused. ``PUSH_GUARD=off`` in the command skips this local hook, not server protection.

On every host (no push-guards.json needed) it also refuses a hand cancel of a GitHub Actions run (`gh run cancel`,
`gh api .../actions/runs/<id>/(force-)cancel`, curl or Python HTTP to it) and names github-ci-wait
``scripts/ci_run_cancel.py --expect-attempt N``, which re-reads the run's attempt before cancelling.
``CI_CANCEL_GUARD=off`` skips that check.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Keep this boundary in the activation module, not in the code it reloads.
# Each guard currently has exactly one sibling decision module: guard.py.
from functools import wraps as _wraps
import hashlib as _hashlib
import hmac as _hmac
import importlib.machinery as _machinery
import importlib.util as _import_util
import re as _re
import stat as _stat
from pathlib import Path as _Path
from threading import RLock as _RLock

_SHA64_RE = _re.compile(r"^[0-9a-f]{64}$")
_ACTIVATION_SHA_ENV = "PUSH_GUARD_ACTIVATION_SHA256"


class _VerifiedBytesLoader(_machinery.SourceFileLoader):
    def __init__(self, fullname, path, data: bytes):
        super().__init__(fullname, path)
        self._verified_data = data

    def get_data(self, path):
        return self._verified_data

    def get_code(self, fullname):
        # Never touch pyc caches or re-read mutable paths: compile the exact verified fd bytes.
        return self.source_to_code(self._verified_data, self.path)


_decision_path = _Path(__file__).with_name("guard.py")
_decision_lock = _RLock()


def _verify_safe_parents(path: _Path) -> None:
    uid = os.getuid()
    checked: set[_Path] = set()
    for base in (path.parent, path.parent.resolve()):
        cur = base
        while True:
            if cur not in checked:
                checked.add(cur)
                st = os.lstat(cur)
                if _stat.S_ISLNK(st.st_mode):
                    if st.st_uid not in (0, uid):
                        raise ValueError(f"foreign owner on parent symlink {cur}")
                    st = os.stat(cur)
                if not _stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, uid):
                    raise ValueError(f"unsafe parent directory {cur}")
                if (st.st_mode & 0o022) and not (st.st_mode & _stat.S_ISVTX):
                    raise ValueError(f"writable parent directory {cur}")
            if cur.parent == cur:
                break
            cur = cur.parent


def _read_decision_snapshot() -> tuple[bytes, str]:
    """Read decision source once via O_NOFOLLOW + fstat + parent checks and return (bytes, sha256)."""
    _verify_safe_parents(_decision_path)
    fd = os.open(_decision_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not _stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o022):
            raise ValueError("unsafe guard.py ownership or permissions")
        data = stream.read()
    digest = _hashlib.sha256(data).hexdigest()
    pinned = os.environ.get(_ACTIVATION_SHA_ENV)
    if pinned is not None:
        if not isinstance(pinned, str) or not _SHA64_RE.fullmatch(pinned):
            raise ValueError("malformed PUSH_GUARD_ACTIVATION_SHA256 pin")
        if not _hmac.compare_digest(digest, pinned):
            raise ValueError("guard.py SHA-256 does not match activation digest")
    return data, digest


def _load_decision_bytes(data: bytes):
    # Compile and execute the exact verified bytes read from the checked fd.
    name = __name__ + ".guard"
    loader = _VerifiedBytesLoader(name, str(_decision_path), data)
    spec = _import_util.spec_from_file_location(name, _decision_path, loader=loader)
    assert spec is not None and spec.loader is not None
    fresh = _import_util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    return fresh


_init_data, _decision_seen = _read_decision_snapshot()
guard = _load_decision_bytes(_init_data)
del _init_data


def _refresh_decisions():
    global guard, _decision_seen
    with _decision_lock:
        try:
            data, digest = _read_decision_snapshot()
        except Exception:
            logger.warning("push-guard: decision custody/digest check failed; keeping last good guard.py", exc_info=True)
            return
        if digest == _decision_seen:
            return
        try:
            fresh = _load_decision_bytes(data)
        except Exception:
            logger.warning("push-guard: decision reload failed; keeping last good guard.py", exc_info=True)
            return
        guard = fresh
        _decision_seen = digest
        logger.info("push-guard: reloaded guard.py (sha256=%s)", digest[:12])


def _with_decisions(fn):
    @_wraps(fn)
    def call(*args, **kwargs):
        # Keep enabled/classify/message on one module version across threads.
        with _decision_lock:
            _refresh_decisions()
            return fn(*args, **kwargs)
    return call


SHELL_TOOLS = {"terminal", "process_manage", "process"}
PY_TOOLS = {"execute_code"}


def _cwd(args: dict) -> Optional[str]:
    return args.get("workdir") or os.environ.get("TERMINAL_CWD") or None


def classify(tool_name: str, args: Any) -> Optional[str]:
    args = args if isinstance(args, dict) else {}
    if tool_name in SHELL_TOOLS:
        cmd = " ; ".join(str(args.get(k) or "") for k in ("command", "input", "data"))
        what = guard.check_run_cancel(cmd)
        if what:
            return guard.cancel_message(what)
        return guard.check_shell(cmd, _cwd(args))
    if tool_name in PY_TOOLS:
        what = guard.check_python_run_cancel(str(args.get("code") or ""))
        if what:
            return guard.cancel_message(what)
        return guard.check_python(str(args.get("code") or ""), _cwd(args))
    if tool_name in {"tool_call", "mcp__tool_call"}:
        for call in args.get("calls") or []:
            if isinstance(call, dict):
                why = classify(str(call.get("name") or ""), call.get("arguments"))
                if why:
                    return why
    return None


@_with_decisions
def _pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> Optional[dict]:
    try:
        why = classify(tool_name, args)
    except Exception:  # never let this plugin break a tool call
        logger.debug("push-guard classify failed", exc_info=True)
        return None
    if not why:
        return None
    logger.info("push-guard blocked %s: %s", tool_name, why.split("||")[0])
    return {"action": "block", "message": guard.message(why)}


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _pre_tool_call)
