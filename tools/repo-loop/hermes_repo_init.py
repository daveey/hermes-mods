#!/usr/bin/env python3
"""Bootstrap any repository for the Hermes optimizable repo loop, and materialize card takeover worktrees.

Subcommands:
  init      Inspect a repository and seed idempotent `.hermes/` loop config, SPEC_GUIDE.md,
            3-altitude `.hermes/notes/{project,worker,judge}.md`, `docs/specs/{proposed,active,implemented}/`,
            and an optional `AGENTS.md` pointer section.
  takeover  Validate a card ID, fetch `origin <wip_branch>` when available, and create or update
            a detached git worktree at `<worktree_root>/<card_id>` for live human/agent collaboration.

Stdlib-only (Python 3.11+).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

CARD_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
LANE_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
MERGE_MODES = ("merge_queue", "github_pr", "direct_judge")

KNOWN_SUBSYSTEM_DIRS = (
    "src",
    "app",
    "hub",
    "ios",
    "android",
    "desktop",
    "desktop-plugins",
    "plugins",
    "skills",
    "crates",
    "packages",
    "services",
    "lib",
    "tools",
    "scripts",
    "server",
    "client",
    "web",
    "api",
    "core",
    "cmd",
    "internal",
    "pkg",
)

IGNORED_TOP_DIRS = frozenset({
    ".git",
    ".github",
    ".githooks",
    ".hermes",
    ".husky",
    ".idea",
    ".mypy_cache",
    ".next",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    ".vscode",
    "__pycache__",
    "artifacts",
    "build",
    "coverage",
    "dist",
    "docs",
    "fixtures",
    "node_modules",
    "out",
    "site",
    "target",
    "test",
    "tests",
    "tmp",
    "vendor",
    "venv",
})

CODE_EXTENSIONS = frozenset({
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".rs",
    ".go",
    ".swift",
    ".kt",
    ".java",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".rb",
    ".sh",
    ".zig",
})

AGENTS_HEADING = "## Optimizable Repo Contract (.hermes/)"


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


_YAML_RESERVED_WORDS = frozenset({
    "true",
    "false",
    "null",
    "yes",
    "no",
    "on",
    "off",
    "y",
    "n",
    "inf",
    ".inf",
    "+.inf",
    "-.inf",
    "nan",
    ".nan",
})


def _yaml_scalar(val: Any) -> str:
    if val is True:
        return "true"
    if val is False:
        return "false"
    if val is None:
        return "null"
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return str(val)
    text = str(val)
    if (
        text
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_./-]*", text)
        and text.lower() not in _YAML_RESERVED_WORDS
    ):
        return text
    return json.dumps(text, ensure_ascii=False)


def dump_yaml(data: Any, indent: int = 0) -> str:
    """Deterministic minimal YAML emitter for nested dicts, lists, and scalars."""
    pad = " " * indent
    if isinstance(data, dict):
        if not data:
            return f"{pad}{{}}"
        lines: list[str] = []
        for k, v in data.items():
            key_s = _yaml_scalar(str(k))
            if isinstance(v, dict):
                if not v:
                    lines.append(f"{pad}{key_s}: {{}}")
                else:
                    lines.append(f"{pad}{key_s}:")
                    lines.append(dump_yaml(v, indent + 2))
            elif isinstance(v, list):
                if not v:
                    lines.append(f"{pad}{key_s}: []")
                else:
                    lines.append(f"{pad}{key_s}:")
                    lines.append(dump_yaml(v, indent + 2))
            else:
                lines.append(f"{pad}{key_s}: {_yaml_scalar(v)}")
        return "\n".join(lines)
    if isinstance(data, list):
        if not data:
            return f"{pad}[]"
        lines = []
        for item in data:
            if isinstance(item, dict):
                if not item:
                    lines.append(f"{pad}- {{}}")
                else:
                    items = list(item.items())
                    first_k, first_v = items[0]
                    fk_s = _yaml_scalar(str(first_k))
                    if isinstance(first_v, (dict, list)) and first_v:
                        lines.append(f"{pad}- {fk_s}:")
                        lines.append(dump_yaml(first_v, indent + 4))
                    else:
                        fv_s = "{}" if isinstance(first_v, dict) else ("[]" if isinstance(first_v, list) else _yaml_scalar(first_v))
                        lines.append(f"{pad}- {fk_s}: {fv_s}")
                    for rest_k, rest_v in items[1:]:
                        rk_s = _yaml_scalar(str(rest_k))
                        if isinstance(rest_v, (dict, list)) and rest_v:
                            lines.append(f"{pad}  {rk_s}:")
                            lines.append(dump_yaml(rest_v, indent + 4))
                        else:
                            rv_s = "{}" if isinstance(rest_v, dict) else ("[]" if isinstance(rest_v, list) else _yaml_scalar(rest_v))
                            lines.append(f"{pad}  {rk_s}: {rv_s}")
            elif isinstance(item, list):
                lines.append(f"{pad}-")
                lines.append(dump_yaml(item, indent + 2))
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return "\n".join(lines)
    return f"{pad}{_yaml_scalar(data)}"


def _normalize_lane(raw_name: str) -> str:
    slug = LANE_SLUG_RE.sub("-", raw_name.strip().lower()).strip("-_")
    return slug or "default"


def _sanitize_remote_url(raw_url: str) -> str:
    """Strip embedded credentials, query tokens, and fragments before writing remote URLs to repo files."""
    from urllib.parse import urlsplit, urlunsplit

    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        try:
            parts = urlsplit(cleaned)
        except ValueError:
            return ""
        scheme = parts.scheme.lower()
        netloc = parts.netloc
        if "@" in netloc:
            userinfo, hostport = netloc.rsplit("@", 1)
            if scheme in {"http", "https", "git+http", "git+https", "ftp", "ftps"}:
                netloc = hostport
            elif ":" in userinfo:
                user = userinfo.split(":", 1)[0]
                netloc = f"{user}@{hostport}" if user else hostport
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    m_scp = re.match(r"^([^@/\s]+)@([^:/\s]+:.*)$", cleaned)
    if m_scp:
        userinfo, rest = m_scp.group(1), m_scp.group(2)
        if ":" in userinfo:
            user = userinfo.split(":", 1)[0]
            return f"{user}@{rest}" if user else rest
    return cleaned


def _detect_git_info(repo: Path) -> dict[str, Any]:
    remote_url = ""
    rem = _git(repo, "remote", "get-url", "origin", timeout=5)
    if rem.returncode == 0 and rem.stdout.strip():
        remote_url = _sanitize_remote_url(rem.stdout.strip())
    else:
        rems = _git(repo, "remote", timeout=5)
        if rems.returncode == 0:
            first_remote = next((ln.strip() for ln in rems.stdout.splitlines() if ln.strip()), "")
            if first_remote:
                u = _git(repo, "remote", "get-url", first_remote, timeout=5)
                if u.returncode == 0:
                    remote_url = _sanitize_remote_url(u.stdout.strip())

    default_branch = ""
    sym = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", timeout=5)
    if sym.returncode == 0 and sym.stdout.strip():
        val = sym.stdout.strip()
        default_branch = val.split("/", 1)[1] if val.startswith("origin/") else val
    if not default_branch:
        for cand in ("main", "master"):
            if (
                _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{cand}", timeout=5).returncode == 0
                or _git(repo, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{cand}", timeout=5).returncode == 0
            ):
                default_branch = cand
                break
    if not default_branch:
        cur = _git(repo, "rev-parse", "--abbrev-ref", "HEAD", timeout=5)
        if cur.returncode == 0 and cur.stdout.strip() not in {"", "HEAD"}:
            default_branch = cur.stdout.strip()
    return {
        "remote_url": remote_url,
        "default_branch": default_branch or "main",
    }


def _dir_contains_code(d: Path, max_entries: int = 400) -> bool:
    seen = 0
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if not x.startswith(".") and x not in IGNORED_TOP_DIRS]
        for fname in files:
            seen += 1
            if Path(fname).suffix.lower() in CODE_EXTENSIONS:
                return True
            if seen >= max_entries:
                return False
    return False


def _detect_subsystems(repo: Path, fast_check: str) -> list[dict[str, Any]]:
    found_names: list[str] = []
    seen: set[str] = set()
    for known in KNOWN_SUBSYSTEM_DIRS:
        cand = repo / known
        if cand.is_dir() and not cand.is_symlink():
            found_names.append(known)
            seen.add(known)

    try:
        entries = sorted(repo.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []

    for entry in entries:
        name = entry.name
        if (
            name in seen
            or name.startswith(".")
            or name in IGNORED_TOP_DIRS
            or not entry.is_dir()
            or entry.is_symlink()
        ):
            continue
        if _dir_contains_code(entry):
            found_names.append(name)
            seen.add(name)

    if not found_names:
        return [{"name": "core", "paths": ["**"], "fast_check": fast_check}]
    return [{"name": name, "paths": [f"{name}/**"], "fast_check": fast_check} for name in found_names]


def _unescape_yaml_inline_scalar(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return str(json.loads(s)).strip()
        except ValueError:
            return s[1:-1].strip()
    return s


def _is_nonroot_workdir(val: str) -> bool:
    cleaned = _unescape_yaml_inline_scalar(val)
    return bool(cleaned and cleaned not in {".", "./"})


def _scan_workflows(repo: Path) -> dict[str, Any]:
    wf_dir = repo / ".github" / "workflows"
    workflows: list[str] = []
    ci_commands: list[str] = []
    uses_merge_queue = False
    if not wf_dir.is_dir():
        return {"files": workflows, "commands": ci_commands, "uses_merge_queue": False}

    cmd_patterns = re.compile(
        r"^(?:[\w./\"'$-]+=[^\s]+\s+)*"
        r"(?:pytest|python3?\s+-m\s+(?:pytest|unittest)|uv\s+run\s+pytest|"
        r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|check|lint|typecheck|build)|"
        r"cargo\s+(?:test|check|clippy)|go\s+test|swift\s+test|xcodebuild|"
        r"(?:\./)?scripts/test-all)\b.*"
    )
    stateful_shell_prefix = re.compile(r"^(?:cd|pushd|popd|source|\.|export|eval|conda|pyenv|nvm)\b")

    for wf in sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))):
        workflows.append(wf.relative_to(repo).as_posix())
        try:
            text = wf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(r"^\s*merge_group\s*:", text, re.M):
            uses_merge_queue = True

        # Track workflow-level and job-level defaults.run.working-directory plus step-level working-directory + run blocks
        lines = text.splitlines()
        in_jobs = False
        in_steps = False
        steps_indent = 0
        workflow_has_nonroot_workdir = False
        job_has_nonroot_workdir = False
        step_has_nonroot_workdir = False
        step_candidates: list[str] = []
        in_run_block = False
        run_block_indent = 0
        run_block_tainted = False

        def flush_step() -> None:
            nonlocal step_has_nonroot_workdir, step_candidates
            if not workflow_has_nonroot_workdir and not job_has_nonroot_workdir and not step_has_nonroot_workdir:
                for cand in step_candidates:
                    if cmd_patterns.match(cand) and cand not in ci_commands:
                        ci_commands.append(cand)
            step_has_nonroot_workdir = False
            step_candidates = []

        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(raw_line) - len(raw_line.lstrip(" "))

            if in_run_block:
                if indent > run_block_indent:
                    if not run_block_tainted:
                        if "${{" in stripped or stateful_shell_prefix.match(stripped) or "&&" in stripped or ";" in stripped:
                            run_block_tainted = True
                        elif cmd_patterns.match(stripped):
                            step_candidates.append(stripped)
                    continue
                in_run_block = False
                run_block_tainted = False

            if in_steps and indent < steps_indent:
                flush_step()
                in_steps = False

            if indent == 0 and stripped.endswith(":") and not stripped.startswith("-"):
                flush_step()
                in_steps = False
                in_jobs = stripped == "jobs:"
                job_has_nonroot_workdir = False
                continue

            if in_jobs and indent == 2 and stripped.endswith(":") and not stripped.startswith("-"):
                flush_step()
                in_steps = False
                job_has_nonroot_workdir = False
                continue

            m_wd = re.match(r"^(?:-\s+)?working-directory\s*:\s*(.*)$", stripped)
            if m_wd:
                if _is_nonroot_workdir(m_wd.group(1)):
                    if in_steps:
                        step_has_nonroot_workdir = True
                    elif in_jobs:
                        job_has_nonroot_workdir = True
                    else:
                        workflow_has_nonroot_workdir = True
                continue

            if stripped == "steps:":
                flush_step()
                in_steps = True
                steps_indent = indent + 1
                continue

            if in_steps and raw_line.lstrip(" ").startswith("- ") and indent >= steps_indent - 1:
                flush_step()
                steps_indent = indent

            if in_steps:
                m_run = re.match(r"^(-\s+)?run\s*:\s*(.*)$", stripped)
                if m_run:
                    list_prefix = m_run.group(1) or ""
                    rhs = m_run.group(2).strip()
                    if rhs in {"|", ">", "|-", ">-", "|+", ">+"}:
                        in_run_block = True
                        run_block_indent = indent + len(list_prefix)
                        run_block_tainted = False
                        continue
                    if rhs:
                        unquoted = _unescape_yaml_inline_scalar(rhs)
                        if (
                            "${{" not in unquoted
                            and not stateful_shell_prefix.match(unquoted)
                            and "&&" not in unquoted
                            and ";" not in unquoted
                        ):
                            step_candidates.append(unquoted)
        flush_step()

    return {
        "files": workflows,
        "commands": ci_commands[:8],
        "uses_merge_queue": uses_merge_queue,
    }


def inspect_repo(repo: Path) -> dict[str, Any]:
    git_info = _detect_git_info(repo)
    languages: list[str] = []
    frameworks: list[str] = []
    test_commands: list[str] = []

    def add_lang(lang: str) -> None:
        if lang not in languages:
            languages.append(lang)

    def add_fw(fw: str) -> None:
        if fw not in frameworks:
            frameworks.append(fw)

    def add_cmd(cmd: str) -> None:
        if cmd and cmd not in test_commands:
            test_commands.append(cmd)

    # 1. Python (pyproject.toml / requirements*.txt / pytest.ini / tests)
    pyproject_path = repo / "pyproject.toml"
    req_files = sorted(p for p in repo.glob("requirements*.txt") if p.is_file())
    has_py_files = (
        pyproject_path.is_file()
        or (repo / "setup.py").is_file()
        or bool(req_files)
        or (repo / "pytest.ini").is_file()
    )
    pyproject_data: dict[str, Any] = {}
    pyproject_raw = ""
    if pyproject_path.is_file():
        try:
            pyproject_raw = pyproject_path.read_text(encoding="utf-8")
            pyproject_data = tomllib.loads(pyproject_raw)
        except (OSError, ValueError):
            pyproject_data = {}
    req_raw_parts: list[str] = []
    for rf in req_files[:6]:
        try:
            req_raw_parts.append(rf.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass

    needs_py_unittest_fallback = False
    if has_py_files:
        add_lang("python")
        deps_blob = (
            json.dumps(pyproject_data.get("project", {})).lower()
            + "\n"
            + pyproject_raw.lower()
            + "\n"
            + "\n".join(req_raw_parts).lower()
        )
        for fw_key in ("fastapi", "django", "flask", "pydantic", "sqlalchemy"):
            if fw_key in deps_blob:
                add_fw(fw_key)
        uses_pytest = (
            "pytest" in deps_blob
            or "pytest" in pyproject_data.get("tool", {})
            or (repo / "pytest.ini").is_file()
            or (repo / "conftest.py").is_file()
        )
        if (repo / "scripts" / "test-all").is_file():
            add_cmd("scripts/test-all")
        elif uses_pytest:
            add_cmd("python3 -m pytest -q")
        else:
            needs_py_unittest_fallback = True

    # 2. Node / TypeScript (package.json)
    pkg_json_path = repo / "package.json"
    if pkg_json_path.is_file():
        try:
            pkg = json.loads(pkg_json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pkg = {}
        if isinstance(pkg, dict):
            all_deps = {
                **(pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {}),
                **(pkg.get("devDependencies") if isinstance(pkg.get("devDependencies"), dict) else {}),
            }
            add_lang("typescript" if ("typescript" in all_deps or (repo / "tsconfig.json").is_file()) else "javascript")
            for fw_name in ("next", "react", "vite", "electron", "express", "vitest", "playwright"):
                if fw_name in all_deps:
                    add_fw(fw_name)
            runner = "npm"
            if (repo / "pnpm-lock.yaml").is_file():
                runner = "pnpm"
            elif (repo / "yarn.lock").is_file():
                runner = "yarn"
            elif (repo / "bun.lockb").is_file() or (repo / "bun.lock").is_file():
                runner = "bun"
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            test_script = str(scripts.get("test") or "").strip()
            if test_script and "no test specified" not in test_script.lower():
                add_cmd(f"{runner} test")
            elif "vitest" in all_deps:
                add_cmd("npx vitest run")
            else:
                for alt_script in ("check", "typecheck", "lint", "build"):
                    if str(scripts.get(alt_script) or "").strip():
                        add_cmd(f"{runner} run {alt_script}")
                        break

    # 3. Rust (Cargo.toml)
    if (repo / "Cargo.toml").is_file():
        add_lang("rust")
        add_cmd("cargo test")

    # 4. Go (go.mod)
    if (repo / "go.mod").is_file():
        add_lang("go")
        add_cmd("go test ./...")

    # 5. Swift / iOS (Package.swift, ios/, *.xcodeproj, *.xcworkspace)
    has_xcodeproj = any(repo.glob("*.xcodeproj")) or any(repo.glob("*.xcworkspace"))
    has_ios_dir = (repo / "ios").is_dir() and (
        any((repo / "ios").glob("*.xcodeproj"))
        or any((repo / "ios").glob("*.xcworkspace"))
        or (repo / "ios" / "Package.swift").is_file()
        or _dir_contains_code(repo / "ios")
    )
    if (repo / "Package.swift").is_file():
        add_lang("swift")
        add_cmd("swift test")
    elif has_xcodeproj or has_ios_dir:
        add_lang("swift")
        add_fw("ios")
        if (repo / "ios" / "Package.swift").is_file():
            add_cmd("swift test --package-path ios")
        else:
            add_cmd("xcodebuild -list")

    wf_info = _scan_workflows(repo)
    for wf_cmd in wf_info["commands"]:
        if not test_commands:
            add_cmd(wf_cmd)
    if needs_py_unittest_fallback and not test_commands:
        add_cmd("python3 -m unittest discover")

    if not languages:
        # Fallback language scan from top-level code files
        for p in repo.rglob("*"):
            if any(part in IGNORED_TOP_DIRS or part.startswith(".") for part in p.relative_to(repo).parts):
                continue
            if p.is_file():
                ext = p.suffix.lower()
                if ext == ".py":
                    add_lang("python")
                    add_cmd("python3 -m unittest discover")
                    break
                if ext in {".ts", ".tsx", ".js", ".mjs"}:
                    add_lang("javascript")
                    break
                if ext == ".rs":
                    add_lang("rust")
                    add_cmd("cargo test")
                    break
                if ext == ".swift":
                    add_lang("swift")
                    add_cmd("swift test")
                    break

    fast_check = test_commands[0] if test_commands else "git status --short"
    subsystems = _detect_subsystems(repo, fast_check)

    return {
        "remote_url": git_info["remote_url"],
        "default_branch": git_info["default_branch"],
        "languages": languages or ["unknown"],
        "frameworks": frameworks,
        "test_commands": test_commands,
        "fast_check": fast_check,
        "ci_workflows": wf_info["files"],
        "ci_commands": wf_info["commands"],
        "uses_merge_queue": wf_info["uses_merge_queue"],
        "subsystems": subsystems,
    }


def _build_repo_loop_manifest(lane: str, merge_mode: str, detected: dict[str, Any]) -> dict[str, Any]:
    fast_check = detected["fast_check"]
    probes: list[dict[str, Any]] = [
        {
            "id": "fast_test_health",
            "description": "Verify primary repository test suite passes cleanly on default branch",
            "command": fast_check,
            "direction": "pass_required",
            "cadence": "per_cycle",
        },
        {
            "id": "active_specs_contract_lint",
            "description": "Verify active specs in docs/specs/active/ declare all 5 required sections",
            "command": (
                "python3 -c \"import pathlib,sys; "
                "req=('1. Problem','2. Black-Box','3. Executable','4. Subsystem','5. Decomposition'); "
                "bad=[str(p) for p in pathlib.Path('docs/specs/active').glob('*.md') "
                "if any(r not in p.read_text() for r in req)]; "
                "sys.exit('Missing sections: '+','.join(bad) if bad else 0)\""
            ),
            "direction": "pass_required",
            "cadence": "daily",
        },
    ]
    for idx, extra_cmd in enumerate(detected["test_commands"][1:3], start=2):
        probes.append({
            "id": f"suite_check_{idx}",
            "description": f"Secondary detected test suite ({extra_cmd})",
            "command": extra_cmd,
            "direction": "pass_required",
            "cadence": "daily",
        })

    return {
        "version": 1,
        "lane": lane,
        "manager_session": f"project_inbox_{lane}",
        "merge_mode": merge_mode,
        "repo": {
            "default_branch": detected["default_branch"],
            "remote_url": _sanitize_remote_url(str(detected.get("remote_url") or "")),
            "languages": detected["languages"],
            "frameworks": detected["frameworks"],
        },
        "concurrency": {
            "min": 1,
            "default": 3,
            "max": 6,
            "merge_queue_backpressure_limit": 5,
        },
        "subsystems": detected["subsystems"],
        "verification": {
            "fast_check": fast_check,
            "ci_commands": detected["ci_commands"] or detected["test_commands"],
            "blind_check_hint": (
                "Execute Section 3 (Executable Acceptance / Blind-Check Command) of the spec "
                "and fast_check BEFORE reading the worker's git diff."
            ),
        },
        "self_assessment": {
            "cadence_minutes": 120,
            "require_measurable_delta": True,
            "probes": probes,
        },
        "ideation": {
            "approval_required": True,
            "max_open_proposals": 3,
            "spec_dir": "docs/specs",
        },
        "intake": {
            "github_issues": {
                "enabled": False,
                "label": "builder:queued",
            },
        },
        "memory": {
            "notes_dir": ".hermes/notes",
            "max_tokens_per_file": 4000,
            "files": [
                ".hermes/notes/project.md",
                ".hermes/notes/worker.md",
                ".hermes/notes/judge.md",
            ],
        },
    }


def _render_spec_guide(lane: str, detected: dict[str, Any]) -> str:
    fast_check = detected["fast_check"]
    subsystems_inline = ", ".join(f"`{s['name']}`" for s in detected["subsystems"])
    return f"""# Optimizable Repository Specification Guide (`{lane}`)

This repository runs an autonomous **Manager -> Worker -> Blind-First Judge** loop configured in `.hermes/repo-loop.yaml`.
Every non-trivial change is driven by an executable black-box specification so an independent Judge can verify behavior **before** reading worker code diffs.

## 1. Specification Lifecycle Directories

All specifications live under `docs/specs/` and progress through three lifecycle states:

- `docs/specs/proposed/<slug>.md` — Ideation or unapproved proposals. **Never executed by workers directly.** The Manager (`project_inbox_{lane}`) gates every proposed spec behind human approval (`POST /v1/cards/{{id}}/escalate-human` with `ask_kind='approval'`, capped at `ideation.max_open_proposals` concurrent proposals).
- `docs/specs/active/<slug>.md` — Approved specs actively being decomposed and implemented by Kanban cards.
- `docs/specs/implemented/<slug>.md` — Completed specs whose acceptance commands passed Blind-First Judge verification and landed on `{detected["default_branch"]}`.

## 2. The 5 Required Sections of Every Spec

Every spec file in `docs/specs/{{proposed,active,implemented}}/<slug>.md` **must** contain these exact five numbered headings so the Manager can serialize subsystem conflicts and the Blind-First Judge can verify outcomes without reading worker diffs first:

### `## 1. Problem & Measurable Goal`
State the concrete defect, bottleneck, or missing capability, current baseline evidence, and the measurable target condition when solved. Explicitly list non-goals so workers do not widen scope.

### `## 2. Black-Box Behavioral Contract & Edge Cases`
Specify observable inputs, outputs, HTTP/CLI/API schemas, state transitions, idempotency, error codes, and edge/failure cases. Describe *what* the system must do from an external caller's perspective, not internal helper names that bias implementation.

### `## 3. Executable Acceptance / Blind-Check Command`
Provide deterministic, non-interactive shell command(s) that exit `0` if and only if the behavioral contract holds, alongside the repo baseline check (`{fast_check}`).
- A Blind-First Judge runs this command **before** inspecting `git diff`.
- Commands must test real externally observable behavior (CLI invocations, public API calls, state invariants), never `grep` for variable names in the worker's diff.

### `## 4. Subsystem Touch-Set`
Declare the exact subsystem names from `.hermes/repo-loop.yaml` (detected subsystems: {subsystems_inline}) and path globs this spec is allowed to modify.
- The Manager uses `Subsystem Touch-Set` to add `card_dependencies` edges across concurrent cards touching overlapping subsystems, preventing merge conflicts.
- Judges flag out-of-touch-set edits unless justified in the card thread.

### `## 5. Decomposition Slices`
Break the work into 1 to N self-contained, independently shippable Kanban card slices:
- Each slice names its `Subsystem Touch-Set`, dependencies on earlier slices, and slice-level acceptance command.
- Keep one end-to-end owner card per PR (implementation -> green CI -> Judge verification -> merge).

## 3. Git-Native 3-Altitude Memory (`.hermes/notes/`)

Operational lessons live in Git alongside the code they describe — never hidden only in ephemeral chat history:

1. `.hermes/notes/project.md` (**Manager / Architecture altitude**): Subsystem boundaries, merge policy, release invariants, historical design decisions, and recurring conflict hotspots. The Manager consults `project.md` first to resolve `clear_authority='owning_session'` worker blocks without bothering a human.
2. `.hermes/notes/worker.md` (**Worker / Implementation altitude**): Exact build/test commands, fixture conventions, worktree rules (`wip/<card_id>`), and known repo footguns.
3. `.hermes/notes/judge.md` (**Blind-First Judge altitude**): Independent verification recipes, anti-gaming checks, performance/security invariants, and regressions to probe before approving a PR.

**Maintenance rules:**
- Update the relevant `.hermes/notes/*.md` file **in the same commit/PR** whenever repo invariants, commands, or boundaries change.
- Keep each notes file concise and high-signal (**`<= 4,000` tokens** per file). Prune obsolete notes when the underlying code is removed or refactored.

## 4. Self-Assessment Probes & Approval-Gated Ideation

- **Deterministic Self-Assessment (`.hermes/repo-loop.yaml` -> `self_assessment`)**: Lightweight, zero-LLM commands run by the Manager to measure test health, spec hygiene, or performance drift. Failing deterministic probes generate concrete Tier-3 maintenance cards.
- **Approval-Gated Ideation (`docs/specs/proposed/`)**: When the backlog is healthy and open proposals are below `ideation.max_open_proposals` (`3`), the Manager may draft a candidate spec in `docs/specs/proposed/<slug>.md` and escalate a single approval card (`ask_kind='approval'`) summarizing impact, cost, and trade-offs. Only human-approved specs move to `docs/specs/active/`.
"""


def _render_project_notes(lane: str, merge_mode: str, detected: dict[str, Any]) -> str:
    subsystems_lines = "\n".join(
        f"- `{s['name']}`: `{', '.join(s['paths'])}`" for s in detected["subsystems"]
    )
    workflows_lines = (
        "\n".join(f"- `{wf}`" for wf in detected["ci_workflows"])
        if detected["ci_workflows"]
        else "- None detected under `.github/workflows/`"
    )
    return f"""# Project Memory — `{lane}` (Manager & Architecture Altitude)

> Keep concise (`<= 4,000` tokens). Update in the same commit/PR whenever subsystem boundaries, merge policy, or architectural invariants change.

## Repository Overview
- **Lane**: `{lane}` (`manager_session: project_inbox_{lane}`)
- **Default branch**: `{detected["default_branch"]}`
- **Remote**: `{_sanitize_remote_url(str(detected.get("remote_url") or "")) or "(local repository)"}`
- **Merge mode**: `{merge_mode}`
- **Detected languages**: `{", ".join(detected["languages"])}`
- **Primary fast check**: `{detected["fast_check"]}`

## Subsystem Map & Serialization Boundaries
Cards touching overlapping subsystems must be serialized via `card_dependencies` by `project_inbox_{lane}`:
{subsystems_lines}

## CI Workflows
{workflows_lines}

## Architectural Invariants & Settled Decisions
- Specifications in `docs/specs/active/` are the source of truth for behavioral acceptance.
- One card owns each PR end-to-end (implementation, green CI, blind-first Judge check, and merge).
"""


def _render_worker_notes(lane: str, detected: dict[str, Any]) -> str:
    cmds = detected["test_commands"] or [detected["fast_check"]]
    cmd_lines = "\n".join(f"- `{c}`" for c in cmds)
    ci_lines = (
        "\n".join(f"- `{c}`" for c in detected["ci_commands"])
        if detected["ci_commands"]
        else "- Run primary test commands above before pushing."
    )
    return f"""# Worker Memory — `{lane}` (Implementation Altitude)

> Keep concise (`<= 4,000` tokens). Update in the same commit/PR whenever build/test commands, fixtures, or local workflow rules change.

## Build & Test Commands
{cmd_lines}

## CI Parity Checks
{ci_lines}

## Worker Execution & Escalation Discipline
- Work inside an isolated git worktree/branch (`wip/<card_id>`) off `origin/{detected["default_branch"]}`.
- Keep edits strictly within your card's declared `Subsystem Touch-Set`.
- Run `{detected["fast_check"]}` before every commit/push, and update `.hermes/notes/*.md` in the same PR when invariants change.
- Commit and push your WIP checkpoint (`wip/<card_id>`) before blocking or escalating so human/manager takeover has your exact working tree and `card_sess_<card_id>` context.
- When genuinely blocked on a human trade-off, provide complete structured fields: `situation`, `tried`, `why_human`, `if_skipped`, `choices` (each with `consequence`), and `worker_session_id`.
"""


def _render_judge_notes(lane: str, detected: dict[str, Any]) -> str:
    return f"""# Judge Memory — `{lane}` (Blind-First Verification Altitude)

> Keep concise (`<= 4,000` tokens). Update in the same commit/PR whenever verification craft, regression traps, or acceptance invariants evolve.

## Blind-First Verification Protocol (`role: judge`, `blind_first: true`)
1. **Phase 1 — Blind Behavioral Check (BEFORE reading worker diffs)**:
   - Read the governing spec in `docs/specs/active/<slug>.md` (Sections 1–4) and this file (`.hermes/notes/judge.md`).
   - Do **not** read the worker's `git diff`, PR description claims, or worker transcript yet.
   - Execute Section 3 (`Executable Acceptance / Blind-Check Command`), `{detected["fast_check"]}`, and independent black-box probes covering Section 2 edge cases (empty/malformed inputs, idempotency, error paths).
2. **Phase 2 — Diff & Invariant Audit (ONLY after Phase 1 passes)**:
   - Inspect `git diff origin/{detected["default_branch"]}...HEAD`.
   - Reject test gaming (weakened assertions, mocked-out units under test, skipped suites, hardcoded fixture outputs).
   - Verify edits stay within Section 4 (`Subsystem Touch-Set`) and `.hermes/notes/*.md` stayed accurate and `<= 4,000` tokens.
3. **Verdict**:
   - Emit structured PASS/FAIL evidence with exact commands run, exit codes, and observed outputs.
"""


def _agents_pointer_block(lane: str) -> str:
    return f"""{AGENTS_HEADING}

This repository participates in the Hermes optimizable repo loop (`lane: {lane}`):
- **Loop manifest**: `.hermes/repo-loop.yaml` (subsystems, verification commands, concurrency, self-assessment probes)
- **Spec guide & 5-section contract**: `.hermes/SPEC_GUIDE.md` (`docs/specs/{{proposed,active,implemented}}/`)
- **3-altitude Git memory**: `.hermes/notes/project.md`, `.hermes/notes/worker.md`, `.hermes/notes/judge.md` — keep each `<= 4,000` tokens and update in the same commit/PR when repo invariants change.
"""


def run_init(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    repo_path = Path(args.repo).expanduser().resolve()
    if not repo_path.is_dir():
        return 2, {"ok": False, "error": "repo_not_found", "repo": str(repo_path)}

    detected = inspect_repo(repo_path)
    raw_lane = args.lane
    if not raw_lane:
        remote_url = detected["remote_url"]
        if remote_url:
            remote_tail = remote_url.split(":", 1)[1] if ("://" not in remote_url and ":" in remote_url) else remote_url
            base = remote_tail.rstrip("/").rsplit("/", 1)[-1]
            if base.endswith(".git"):
                base = base[:-4]
            raw_lane = base or repo_path.name
        else:
            raw_lane = repo_path.name
    lane = _normalize_lane(raw_lane)
    merge_mode = args.merge_mode or ("merge_queue" if detected["uses_merge_queue"] else "github_pr")

    created: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []

    def _safe_repo_dest(rel: str) -> Path:
        parts = Path(rel).parts
        if not parts or Path(rel).is_absolute() or any(p in ("", ".", "..") for p in parts):
            raise RuntimeError(f"Unsafe relative destination path: {rel}")
        cur = repo_path
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                raise RuntimeError(f"Refusing symlink escape inside repository: {cur}")
        resolved_parent = cur.parent.resolve()
        if not resolved_parent.is_relative_to(repo_path):
            raise RuntimeError(f"Destination escapes repository root: {cur}")
        if cur.exists() and not cur.resolve().is_relative_to(repo_path):
            raise RuntimeError(f"Destination resolves outside repository root: {cur}")
        return cur

    def write_managed(rel: str, content: str) -> None:
        dest = _safe_repo_dest(rel)
        existed = dest.exists()
        if existed and not args.force:
            skipped.append(rel)
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        if existed:
            updated.append(rel)
        else:
            created.append(rel)

    try:
        manifest = _build_repo_loop_manifest(lane, merge_mode, detected)
        manifest_yaml = (
            "# Canonical Hermes Optimizable Repo Loop Manifest\n"
            "# Generated/managed by tools/repo-loop/hermes_repo_init.py\n"
            + dump_yaml(manifest)
            + "\n"
        )
        write_managed(".hermes/repo-loop.yaml", manifest_yaml)
        write_managed(".hermes/SPEC_GUIDE.md", _render_spec_guide(lane, detected))
        write_managed(".hermes/notes/project.md", _render_project_notes(lane, merge_mode, detected))
        write_managed(".hermes/notes/worker.md", _render_worker_notes(lane, detected))
        write_managed(".hermes/notes/judge.md", _render_judge_notes(lane, detected))

        for stage in ("proposed", "active", "implemented"):
            rel_keep = f"docs/specs/{stage}/.gitkeep"
            keep_path = _safe_repo_dest(rel_keep)
            if not keep_path.exists():
                keep_path.parent.mkdir(parents=True, exist_ok=True)
                keep_path.write_text("", encoding="utf-8")
                created.append(rel_keep)
            else:
                skipped.append(rel_keep)

        agents_path = _safe_repo_dest("AGENTS.md")
        block = _agents_pointer_block(lane)
        if agents_path.is_file():
            existing_agents = agents_path.read_text(encoding="utf-8")
            if ".hermes/repo-loop.yaml" not in existing_agents:
                sep = "" if existing_agents.endswith("\n\n") else ("\n" if existing_agents.endswith("\n") else "\n\n")
                agents_path.write_text(existing_agents + sep + block, encoding="utf-8")
                updated.append("AGENTS.md")
            elif args.force and AGENTS_HEADING in existing_agents:
                prefix, _, rest = existing_agents.partition(AGENTS_HEADING)
                next_h2 = re.search(r"\n##\s+", rest)
                tail = rest[next_h2.start():] if next_h2 else ""
                rebuilt = prefix.rstrip() + ("\n\n" if prefix.strip() else "") + block.rstrip() + (tail if tail else "\n")
                agents_path.write_text(rebuilt, encoding="utf-8")
                updated.append("AGENTS.md")
            else:
                skipped.append("AGENTS.md")
        elif args.ensure_agents_md:
            agents_path.write_text(f"# Repository Agent Instructions\n\n{block}", encoding="utf-8")
            created.append("AGENTS.md")
    except RuntimeError as exc:
        return 2, {"ok": False, "repo": str(repo_path), "error": str(exc)}

    result = {
        "ok": True,
        "repo": str(repo_path),
        "lane": lane,
        "manager_session": f"project_inbox_{lane}",
        "merge_mode": merge_mode,
        "detected": detected,
        "created": created,
        "updated": updated,
        "skipped": skipped,
    }
    return 0, result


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
        prog="hermes_repo_init.py",
        description="Bootstrap an optimizable repository (.hermes/) or materialize a card takeover worktree.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("init", help="Inspect a repo and bootstrap .hermes/ loop manifest, SPEC_GUIDE, and notes.")
    p_init.add_argument("--repo", default=".", help="Repository root path (default: current directory).")
    p_init.add_argument("--lane", default=None, help="Explicit Kanban lane slug (default: derived from repo name).")
    p_init.add_argument(
        "--merge-mode",
        choices=MERGE_MODES,
        default=None,
        help="Merge strategy (default: merge_queue if workflow uses merge_group, else github_pr).",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .hermes/ bootstrap files.")
    p_init.add_argument(
        "--ensure-agents-md",
        action="store_true",
        help="Create AGENTS.md with an Optimizable Repo Contract pointer if AGENTS.md does not exist.",
    )
    p_init.add_argument("--json", action="store_true", help="Emit JSON summary to stdout.")

    p_take = sub.add_parser("takeover", help="Materialize or update a detached card worktree for live session takeover.")
    p_take.add_argument("--card-id", required=True, help="Kanban card ID (^[A-Za-z0-9._-]{1,128}$).")
    p_take.add_argument("--repo", default=".", help="Local git repository or mirror path.")
    p_take.add_argument("--branch", default=None, help="WIP branch name to fetch from origin (e.g. wip/<card_id>).")
    p_take.add_argument(
        "--worktree-root",
        default=None,
        help="Parent directory for materialized card worktrees (default: ~/code/_card_wt).",
    )
    p_take.add_argument(
        "--force",
        action="store_true",
        help="Force-update detached HEAD even if the existing takeover worktree has uncommitted changes.",
    )
    p_take.add_argument("--json", action="store_true", help="Emit JSON output (default output format for takeover).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.subcommand == "init":
        rc, payload = run_init(args)
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            if not payload.get("ok"):
                sys.stderr.write(f"hermes_repo_init init failed: {payload.get('error')} ({payload.get('repo')})\n")
            else:
                print(f"Initialized optimizable repo loop for lane '{payload['lane']}' at {payload['repo']}")
                if payload["created"]:
                    print("  Created: " + ", ".join(payload["created"]))
                if payload["updated"]:
                    print("  Updated: " + ", ".join(payload["updated"]))
                if payload["skipped"]:
                    print("  Preserved existing: " + ", ".join(payload["skipped"]))
        return rc

    if args.subcommand == "takeover":
        rc, payload = run_takeover(args)
        print(json.dumps(payload))
        return rc

    return 2


if __name__ == "__main__":
    sys.exit(main())
