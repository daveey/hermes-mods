#!/usr/bin/env python3
"""Materialize or update detached Kanban card WIP worktrees for live session takeover.

Supports both ``takeover.py takeover --card-id ...`` and ``takeover.py --card-id ...``.
Stdlib-only (Python 3.11+).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

CARD_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _enforce_batchmode_ssh_command(raw_cmd: str) -> str:
    """Insert first-match -oBatchMode=yes right after ssh while preserving user arguments verbatim."""
    cleaned = (raw_cmd or "").strip()
    if not cleaned:
        return "ssh -oBatchMode=yes"
    m = re.match(
        r'^((?:env\s+(?:[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|\'[^\']*\'|\S+)\s+)*)?(?:"[^"]*/ssh"|\'[^\']*/ssh\'|(?:[^\s"\']*/)?ssh))(?=\s|$)(.*)$',
        cleaned,
    )
    if not m:
        return cleaned
    prefix, tail = m.group(1), m.group(2).strip()
    if re.match(r"^-o\s*[Bb]atch[Mm]ode=yes(?=\s|$)", tail):
        return cleaned
    return f"{prefix} -oBatchMode=yes {tail}" if tail else f"{prefix} -oBatchMode=yes"


def _read_repo_ssh_command(repo: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", "core.sshCommand"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def _descendant_pids(root_pid: int) -> list[int]:
    try:
        ps_res = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if ps_res.returncode != 0:
        return []
    children_by_ppid: dict[int, list[int]] = {}
    for line in ps_res.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            pid_i, ppid_i = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children_by_ppid.setdefault(ppid_i, []).append(pid_i)
    descendants: list[int] = []
    stack = list(children_by_ppid.get(root_pid, ()))
    seen: set[int] = {root_pid}
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        descendants.append(cur)
        stack.extend(children_by_ppid.get(cur, ()))
    return descendants


def _terminate_git_process(proc: subprocess.Popen[str], *, spawned_new_session: bool) -> None:
    import signal

    if spawned_new_session:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    # Freeze proc + descendants before killing proc so children cannot fork or reparent to PID 1 mid-scan.
    initial_desc = _descendant_pids(proc.pid)
    for pid_to_stop in (proc.pid, *initial_desc):
        try:
            os.kill(pid_to_stop, signal.SIGSTOP)
        except OSError:
            pass
    all_desc = set(initial_desc) | set(_descendant_pids(proc.pid))
    try:
        proc.kill()
    except OSError:
        pass
    for dpid in all_desc:
        try:
            os.kill(dpid, signal.SIGKILL)
        except OSError:
            pass


def _git(repo: Path, *args: str, timeout: int | float = 30) -> subprocess.CompletedProcess[str]:
    import shlex

    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_ASKPASS": "/usr/bin/false",
        "SSH_ASKPASS": "/usr/bin/false",
        "SSH_ASKPASS_REQUIRE": "force",
    }
    git_cmd_prefix: list[str] = ["git", "-C", str(repo)]
    raw_env_ssh_cmd = str(os.environ.get("GIT_SSH_COMMAND") or "").strip()
    raw_env_git_ssh = str(os.environ.get("GIT_SSH") or "").strip()
    if raw_env_ssh_cmd:
        env["GIT_SSH_COMMAND"] = _enforce_batchmode_ssh_command(raw_env_ssh_cmd)
    elif raw_env_git_ssh:
        env.pop("GIT_SSH_COMMAND", None)
        if Path(raw_env_git_ssh).name == "ssh":
            env["GIT_SSH_COMMAND"] = f"{shlex.quote(raw_env_git_ssh)} -oBatchMode=yes"
    else:
        env.pop("GIT_SSH_COMMAND", None)
        if args and args[0] == "fetch":
            cfg_ssh_cmd = _read_repo_ssh_command(repo)
            if cfg_ssh_cmd:
                git_cmd_prefix.extend(["-c", f"core.sshCommand={_enforce_batchmode_ssh_command(cfg_ssh_cmd)}"])
            else:
                env["GIT_SSH_COMMAND"] = "ssh -oBatchMode=yes"

    # When already running as a detached session/process-group leader (e.g. spawned by
    # session-panel's takeover supervisor with start_new_session=True), stay in the SAME
    # process group so an outer os.killpg() terminates git and ssh descendants atomically.
    already_group_leader = False
    try:
        already_group_leader = os.getpgrp() == os.getpid()
    except OSError:
        already_group_leader = False
    spawn_new_session = not already_group_leader

    proc = subprocess.Popen(
        [*git_cmd_prefix, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=spawn_new_session,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_git_process(proc, spawned_new_session=spawn_new_session)
        try:
            out, err = proc.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            out, err = "", ""
        return subprocess.CompletedProcess(proc.args, 124, out or "", (err or "") + "\ngit command timed out")
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def validate_card_id(card_id: str) -> str:
    raw = (card_id or "").strip()
    if not raw or raw in {".", ".."} or raw.startswith("-") or not CARD_ID_RE.fullmatch(raw):
        raise ValueError(
            f"Invalid card_id {card_id!r}: must match ^[A-Za-z0-9._-]{{1,128}}$ and not start with '-'."
        )
    return raw


def validate_branch_name(branch: str, repo: Path | None = None) -> str:
    raw = (branch or "").strip()
    if (
        not raw
        or len(raw) > 256
        or raw.startswith(("-", "/"))
        or raw.endswith(("/", ".lock", "."))
        or ".." in raw
        or "//" in raw
        or "@{" in raw
        or any(ch.isspace() or ord(ch) < 32 or ch in "~^:?*[\\" for ch in raw)
    ):
        raise ValueError(f"Invalid git branch name: {branch!r}")
    if repo is not None:
        chk = _git(repo, "check-ref-format", "--branch", raw, timeout=5)
        if chk.returncode != 0:
            raise ValueError(f"Invalid git branch name {branch!r}: {chk.stderr.strip()}")
    return raw


def _fetch_branch_isolated(
    repo_path: Path,
    branch_name: str,
    *,
    timeout: int = 10,
) -> tuple[str, str | None, str | None]:
    """Fetch origin's branch into a unique temporary ref so concurrent takeovers never race on FETCH_HEAD.

    Returns ``(status, commit_sha, error_detail)`` where ``status`` is one of:
    - ``"fetched"``: remote branch existed and resolved to ``commit_sha``
    - ``"missing"``: origin was reachable and confirmed ``refs/heads/<branch_name>`` does not exist
    - ``"error"``: transport, authentication, timeout, or repository error
    """
    import uuid

    tmp_ref = f"refs/hermes-takeover/{uuid.uuid4().hex}"
    try:
        fetch_res = _git(
            repo_path,
            "fetch",
            "--quiet",
            "--no-write-fetch-head",
            "origin",
            "--",
            f"+refs/heads/{branch_name}:{tmp_ref}",
            timeout=timeout,
        )
        if fetch_res.returncode != 0:
            err_txt = (fetch_res.stderr or fetch_res.stdout or "").strip()
            low = err_txt.lower()
            if "couldn't find remote ref" in low or "no such remote ref" in low:
                return "missing", None, None
            return "error", None, err_txt or f"git fetch exited {fetch_res.returncode}"
        rev = _git(repo_path, "rev-parse", "--verify", f"{tmp_ref}^{{commit}}", timeout=5)
        if rev.returncode == 0 and rev.stdout.strip():
            return "fetched", rev.stdout.strip(), None
        return "error", None, f"fetched {branch_name!r} into {tmp_ref} but rev-parse failed"
    finally:
        _git(repo_path, "update-ref", "-d", tmp_ref, timeout=5)


def _resolve_takeover_commit(
    repo_path: Path,
    branch: str | None,
    card_id: str,
) -> tuple[str, str | None, dict[str, Any]]:
    has_origin = _git(repo_path, "remote", "get-url", "origin", timeout=5).returncode == 0

    if branch:
        clean_branch = validate_branch_name(branch, repo_path)
        if has_origin:
            f_status, fetched_sha, f_err = _fetch_branch_isolated(repo_path, clean_branch, timeout=10)
            if f_status == "fetched" and fetched_sha:
                return fetched_sha, clean_branch, {}
            if f_status == "error":
                raise RuntimeError(f"Failed to fetch branch {clean_branch!r} from origin: {f_err}")
        for candidate_ref in (
            f"refs/heads/{clean_branch}^{{commit}}",
            f"refs/remotes/origin/{clean_branch}^{{commit}}",
            f"{clean_branch}^{{commit}}",
        ):
            rev = _git(repo_path, "rev-parse", "--verify", candidate_ref, timeout=5)
            if rev.returncode == 0 and rev.stdout.strip():
                meta: dict[str, Any] = {"used_local_ref": True} if has_origin else {}
                return rev.stdout.strip(), clean_branch, meta
        raise RuntimeError(f"Branch {clean_branch!r} not found on origin or locally in {repo_path}")

    # No explicit --branch provided: try wip/<card_id> first; only fall back when wip/<card_id> is genuinely absent.
    inferred_wip = f"wip/{card_id}"
    if has_origin:
        f_status, fetched_wip, f_err = _fetch_branch_isolated(repo_path, inferred_wip, timeout=10)
        if f_status == "fetched" and fetched_wip:
            return fetched_wip, inferred_wip, {}
        if f_status == "error":
            raise RuntimeError(f"Failed to fetch {inferred_wip!r} from origin: {f_err}")
    for wip_ref in (f"refs/heads/{inferred_wip}^{{commit}}", f"refs/remotes/origin/{inferred_wip}^{{commit}}"):
        rev = _git(repo_path, "rev-parse", "--verify", wip_ref, timeout=5)
        if rev.returncode == 0 and rev.stdout.strip():
            meta = {"used_local_ref": True} if has_origin else {}
            return rev.stdout.strip(), inferred_wip, meta

    for fallback_ref in ("refs/remotes/origin/HEAD^{commit}", "refs/remotes/origin/main^{commit}", "HEAD^{commit}"):
        rev = _git(repo_path, "rev-parse", "--verify", fallback_ref, timeout=5)
        if rev.returncode == 0 and rev.stdout.strip():
            return rev.stdout.strip(), None, {"fallback_to_base": True}
    raise RuntimeError(f"Unable to resolve any commit in {repo_path}")


def _git_common_dir(path: Path) -> Path | None:
    res = _git(path, "rev-parse", "--git-common-dir", timeout=5)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    raw = Path(res.stdout.strip())
    return (raw if raw.is_absolute() else (path / raw)).resolve()


def _registered_worktree_roots(repo_path: Path) -> set[Path]:
    res = _git(repo_path, "worktree", "list", "--porcelain", timeout=10)
    if res.returncode != 0:
        return set()
    roots: set[Path] = set()
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            roots.add(Path(line[len("worktree ") :].strip()).resolve())
    return roots


def run_takeover(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    try:
        card_id = validate_card_id(args.card_id)
    except ValueError as exc:
        return 2, {"ok": False, "card_id": args.card_id, "error": str(exc)}

    repo_path = Path(args.repo or ".").expanduser().resolve()
    repo_common = _git_common_dir(repo_path) if repo_path.exists() else None
    if repo_common is None:
        return 2, {
            "ok": False,
            "card_id": card_id,
            "error": f"Not a git repository: {repo_path}",
        }

    wt_root_raw = Path(args.worktree_root).expanduser() if args.worktree_root else (Path.home() / "code" / "_card_wt")
    if wt_root_raw.is_symlink():
        return 2, {"ok": False, "card_id": card_id, "error": f"Refusing symlink worktree root: {wt_root_raw}"}
    wt_root = wt_root_raw.resolve()
    wt_candidate = wt_root / card_id
    if wt_candidate.is_symlink():
        return 2, {"ok": False, "card_id": card_id, "error": f"Refusing symlink worktree path: {wt_candidate}"}
    wt_path = wt_candidate.resolve()
    if wt_path.parent != wt_root or wt_path == repo_path or wt_path == repo_common:
        return 2, {
            "ok": False,
            "card_id": card_id,
            "error": f"Unsafe worktree path target: {wt_path}",
        }

    try:
        target_sha, resolved_branch, resolve_meta = _resolve_takeover_commit(repo_path, args.branch, card_id)
    except (ValueError, RuntimeError) as exc:
        return 1, {
            "ok": False,
            "card_id": card_id,
            "branch": args.branch,
            "error": str(exc),
        }

    wt_root.mkdir(parents=True, exist_ok=True)
    _git(repo_path, "worktree", "prune", timeout=10)

    if wt_path.exists():
        registered_roots = _registered_worktree_roots(repo_path)
        top_res = _git(wt_path, "rev-parse", "--show-toplevel", timeout=5)
        wt_top = Path(top_res.stdout.strip()).resolve() if (top_res.returncode == 0 and top_res.stdout.strip()) else None
        wt_common = _git_common_dir(wt_path)
        is_exact_matching_worktree = bool(
            wt_top == wt_path
            and wt_common == repo_common
            and wt_path in registered_roots
        )
        if is_exact_matching_worktree:
            status_res = _git(wt_path, "status", "--porcelain", timeout=10)
            if status_res.returncode != 0:
                return 1, {
                    "ok": False,
                    "card_id": card_id,
                    "worktree_path": str(wt_path),
                    "branch": resolved_branch,
                    "error": f"git status failed in worktree: {status_res.stderr.strip()}",
                }
            is_dirty = bool(status_res.stdout.strip())
            cur_head_res = _git(wt_path, "rev-parse", "--verify", "HEAD^{commit}", timeout=5)
            cur_head = cur_head_res.stdout.strip() if cur_head_res.returncode == 0 else ""
            sym_ref_res = _git(wt_path, "symbolic-ref", "-q", "HEAD", timeout=5)
            on_named_branch = sym_ref_res.returncode == 0
            preserved_local_commits = False
            if args.force:
                co = _git(wt_path, "checkout", "--detach", "--force", target_sha, timeout=20)
                if co.returncode != 0:
                    return 1, {
                        "ok": False,
                        "card_id": card_id,
                        "worktree_path": str(wt_path),
                        "branch": resolved_branch,
                        "error": f"git checkout --detach failed: {co.stderr.strip()}",
                    }
            elif not is_dirty:
                if on_named_branch:
                    preserved_local_commits = True
                elif cur_head == target_sha:
                    pass
                elif not cur_head or _git(wt_path, "merge-base", "--is-ancestor", cur_head, target_sha, timeout=5).returncode == 0:
                    co = _git(wt_path, "checkout", "--detach", target_sha, timeout=20)
                    if co.returncode != 0:
                        return 1, {
                            "ok": False,
                            "card_id": card_id,
                            "worktree_path": str(wt_path),
                            "branch": resolved_branch,
                            "error": f"git checkout --detach failed: {co.stderr.strip()}",
                        }
                else:
                    preserved_local_commits = True
            head_res = _git(wt_path, "rev-parse", "HEAD", timeout=5)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else target_sha
            out: dict[str, Any] = {
                "ok": True,
                "card_id": card_id,
                "worktree_path": str(wt_path),
                "branch": resolved_branch,
                "head_sha": head_sha,
                **resolve_meta,
            }
            if is_dirty and not args.force:
                out["preserved_dirty_worktree"] = True
            if preserved_local_commits:
                out["preserved_local_commits"] = True
            return 0, out
        # Empty directory created inside an unrelated enclosing git repo must ONLY be reused if
        # git worktree add will initialize it cleanly; non-empty or foreign checkouts fail closed.
        if wt_path.is_dir() and not (wt_path / ".git").exists() and not any(wt_path.iterdir()):
            wt_path.rmdir()
        else:
            return 1, {
                "ok": False,
                "card_id": card_id,
                "worktree_path": str(wt_path),
                "branch": resolved_branch,
                "error": f"Target path exists and is not a registered worktree of {repo_path}: {wt_path}",
            }

    add_res = _git(repo_path, "worktree", "add", "--detach", "--", str(wt_path), target_sha, timeout=10)
    if add_res.returncode != 0:
        return 1, {
            "ok": False,
            "card_id": card_id,
            "worktree_path": str(wt_path),
            "branch": resolved_branch,
            "error": f"git worktree add failed: {add_res.stderr.strip()}",
        }

    head_res = _git(wt_path, "rev-parse", "HEAD", timeout=5)
    head_sha = head_res.stdout.strip() if head_res.returncode == 0 else target_sha
    return 0, {
        "ok": True,
        "card_id": card_id,
        "worktree_path": str(wt_path),
        "branch": resolved_branch,
        "head_sha": head_sha,
        **resolve_meta,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="takeover.py",
        description="Materialize or update a detached Kanban card worktree for live session takeover.",
    )
    parser.add_argument(
        "subcommand",
        nargs="?",
        choices=("takeover",),
        default="takeover",
        help="Optional 'takeover' subcommand preserved for caller compatibility.",
    )
    parser.add_argument("--card-id", required=True, help="Kanban card ID (^[A-Za-z0-9._-]{1,128}$).")
    parser.add_argument("--repo", default=".", help="Local git repository or mirror path.")
    parser.add_argument("--branch", default=None, help="WIP branch name to fetch from origin (e.g. wip/<card_id>).")
    parser.add_argument(
        "--worktree-root",
        default=None,
        help="Parent directory for materialized card worktrees (default: ~/code/_card_wt).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force-update detached HEAD even if the existing takeover worktree has uncommitted changes.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output (default output format for takeover).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.subcommand != "takeover":
        return 2
    rc, payload = run_takeover(args)
    print(json.dumps(payload))
    return rc


if __name__ == "__main__":
    sys.exit(main())
