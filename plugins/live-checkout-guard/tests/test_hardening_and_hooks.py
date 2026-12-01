"""Tests for hardened live-checkout-guard shell/git rules, Claude/Codex hooks, and .githooks live-checkout guards."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR.parents[1]
PRE_COMMIT_HOOK = REPO_ROOT / ".githooks" / "pre-commit"
PRE_REBASE_HOOK = REPO_ROOT / ".githooks" / "pre-rebase"

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard = _load("lcg_guard_hardening", "guard.py")


def _git(*args: str, cwd: Path, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    full_env = env if env is not None else {**os.environ, **GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True, env=full_env)


def _init_repo(path: Path, origin: Path) -> None:
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(path)], check=True, capture_output=True)
    (path / "a.txt").write_text("hello\n")
    _git("add", "a.txt", cwd=path)
    _git("commit", "-qm", "init", cwd=path)
    _git("push", "-q", "origin", "HEAD:main", cwd=path)
    _git("fetch", "-q", "origin", cwd=path)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    live = tmp_path / "code" / "hermes-mods"
    live.parent.mkdir(parents=True)
    _init_repo(live, tmp_path / "mods-origin.git")

    wt = tmp_path / "wt-mods"
    _git("worktree", "add", "-q", "--detach", str(wt), "origin/main", cwd=live)
    wt2 = tmp_path / "wt-mods-2"
    _git("worktree", "add", "-q", "--detach", str(wt2), "origin/main", cwd=live)

    core = tmp_path / "home" / ".hermes" / "hermes-agent"
    core.parent.mkdir(parents=True)
    _init_repo(core, tmp_path / "core-origin.git")

    other = tmp_path / "other"
    other.mkdir()

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LIVE_CHECKOUT_ROOT", str(live))
    monkeypatch.setenv("LIVE_CORE_CHECKOUT", str(core))
    monkeypatch.delenv("LIVE_CHECKOUT_GUARD", raising=False)
    return type("E", (), dict(live=live, wt=wt, wt2=wt2, core=core, other=other, tmp=tmp_path, home=tmp_path / "home"))


# ---- hardened git checks (mods + core) ----------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "git add a.txt",
    "git add -A",
    "git rm a.txt",
    "git mv a.txt b.txt",
    "git branch -f main HEAD",
    "git branch -D topic",
    "git branch -d topic",
    "git branch -m old new",
    "git branch -M new",
    "git branch -c old new",
    "git branch -C new",
    "git branch --delete topic",
    "git branch --move old new",
    "git branch --force main HEAD",
    "git branch new-topic",
    "git config user.name foo",
    "git config core.hooksPath /tmp/hooks",
    "git config --add user.name foo",
    "git config --unset user.name",
    "git config --unset-all user.name",
    "git config --replace-all user.name foo",
    "git config --rename-section a b",
    "git config --remove-section a",
    "git config -e",
    "git config --edit",
    "git config set user.name foo",
    "git config unset user.name",
    "git worktree remove",
    "git worktree remove -f",
    "git worktree remove .",
    "git worktree remove -- .",
    "git worktree remove $UNKNOWN_WT",
    "git update-ref HEAD refs/remotes/origin/main",
    "git update-ref refs/heads/main refs/remotes/origin/main",
    "git update-ref -d refs/heads/topic",
    "git reflog expire --expire=now HEAD",
    "git reflog delete HEAD@{0}",
    "git reflog drop refs/heads/main",
])
def test_hardened_git_mutations_blocked_in_live_mods_and_core(env, cmd):
    assert guard.check_shell(cmd, str(env.live)) is not None, f"mods should block: {cmd}"
    assert guard.check_shell(cmd, str(env.core)) is not None, f"core should block: {cmd}"


@pytest.mark.parametrize("cmd", [
    "git branch",
    "git branch -a",
    "git branch -r",
    "git branch -vv",
    "git branch --list 'feat/*'",
    "git branch -l 'feat/*'",
    "git branch --show-current",
    "git branch --contains HEAD",
    "git config --get remote.origin.url",
    "git config --get-all core.hooksPath",
    "git config --get-regexp '^remote\\.'",
    "git config --list",
    "git config -l",
    "git config user.name",
    "git config get user.name",
    "git config list",
    "git worktree list",
    "git reflog show HEAD",
])
def test_read_only_git_commands_remain_allowed(env, cmd):
    assert guard.check_shell(cmd, str(env.live)) is None, f"mods should allow: {cmd}"
    assert guard.check_shell(cmd, str(env.core)) is None, f"core should allow: {cmd}"


def test_git_mutations_allowed_in_worktree_except_removing_live(env):
    for cmd in [
        "git add a.txt",
        "git rm a.txt",
        "git mv a.txt b.txt",
        "git branch -D topic",
        "git config user.name foo",
        f"git worktree remove {env.wt2}",
        "git update-ref refs/heads/topic HEAD",
        "git reflog expire --expire=now HEAD",
    ]:
        assert guard.check_shell(cmd, str(env.wt)) is None, cmd
    # Canonical cleanup: removing an external worktree via `git -C <live> worktree remove <ext>` is ALLOWED.
    assert guard.check_shell(f"git -C {env.live} worktree remove {env.wt2}", str(env.other)) is None
    assert guard.check_shell(f"git -C {env.core} worktree remove {env.wt2}", str(env.other)) is None
    assert guard.check_shell(f"git worktree remove {env.wt2}", str(env.live)) is None
    # Removing a live checkout itself (or missing/unresolvable target in live) is refused.
    assert guard.check_shell(f"git worktree remove {env.live}", str(env.wt)) is not None
    assert guard.check_shell(f"git worktree remove {env.core}", str(env.wt)) is not None
    assert guard.check_shell(f"git -C {env.live} worktree remove {env.live}", str(env.other)) is not None
    assert guard.check_shell(f"git -C {env.live} worktree remove .", str(env.other)) is not None
    assert guard.check_shell(f"git -C {env.live} worktree remove -- .", str(env.other)) is not None
    assert guard.check_shell(f"git -C {env.live} worktree remove $UNKNOWN_WT", str(env.other)) is not None


# ---- patch, dd, package managers ----------------------------------------------------------------

def test_unix_patch_blocked_on_live_and_allowed_elsewhere(env):
    assert guard.check_shell("patch -p1 < /tmp/fix.diff", str(env.live)) is not None
    assert guard.check_shell(f"patch -d {env.live} -p1 < /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell(f"patch --directory={env.live} -p1 < /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell(f"patch {env.live}/a.txt /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell(f"patch -b {env.live}/a.txt /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell(f"patch -o {env.live}/a.txt /tmp/orig /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell(f"patch -d {env.live} -o a.txt /tmp/orig /tmp/fix.diff", str(env.other)) is not None
    assert guard.check_shell("patch -p1 < /tmp/fix.diff", str(env.core)) is not None
    # Allowed in worktree or when writing output outside live checkout
    assert guard.check_shell("patch -p1 < /tmp/fix.diff", str(env.wt)) is None
    assert guard.check_shell(f"patch -d {env.wt} -p1 < /tmp/fix.diff", str(env.other)) is None
    assert guard.check_shell(f"patch -o {env.other}/out.txt {env.live}/a.txt /tmp/fix.diff", str(env.other)) is None
    assert guard.check_shell(f"patch -d {env.live} -o {env.other}/out.txt a.txt /tmp/fix.diff", str(env.other)) is None


def test_dd_of_blocked_on_live_and_allowed_elsewhere(env):
    assert guard.check_shell(f"dd if=/dev/zero of={env.live}/a.txt bs=1 count=1", str(env.other)) is not None
    assert guard.check_shell("dd if=/dev/zero of=a.txt bs=1 count=1", str(env.live)) is not None
    assert guard.check_shell(f"dd if=/dev/zero of={env.core}/a.txt bs=1 count=1", str(env.other)) is not None
    # Reading from live checkout to an external destination is allowed
    assert guard.check_shell(f"dd if={env.live}/a.txt of={env.other}/copy.txt", str(env.other)) is None
    assert guard.check_shell("dd if=/dev/zero of=a.txt bs=1 count=1", str(env.wt)) is None


@pytest.mark.parametrize("cmd", [
    "npm install",
    "npm ci",
    "npm add lodash",
    "npm remove lodash",
    "npm update",
    "pnpm install",
    "pnpm ci",
    "pnpm add lodash",
    "pnpm remove lodash",
    "pnpm update",
    "yarn install",
    "yarn add lodash",
    "yarn remove lodash",
    "yarn update",
    "bun install",
    "bun ci",
    "bun add lodash",
    "bun remove lodash",
    "bun update",
])
def test_pkg_managers_blocked_in_live_and_allowed_in_worktree(env, cmd):
    assert guard.check_shell(cmd, str(env.live)) is not None, cmd
    assert guard.check_shell(cmd, str(env.core)) is not None, cmd
    assert guard.check_shell(cmd, str(env.wt)) is None, cmd


def test_pkg_managers_explicit_dir_and_read_only_controls(env):
    assert guard.check_shell(f"npm --prefix {env.live} install", str(env.other)) is not None
    assert guard.check_shell(f"npm install --prefix={env.live}", str(env.other)) is not None
    assert guard.check_shell(f"pnpm -C {env.live} add foo", str(env.other)) is not None
    assert guard.check_shell(f"pnpm --dir {env.live} ci", str(env.other)) is not None
    assert guard.check_shell(f"yarn --cwd {env.live} remove foo", str(env.other)) is not None
    assert guard.check_shell(f"bun --cwd={env.live} update", str(env.other)) is not None
    # Non-mutating subcommands and global installs stay allowed
    assert guard.check_shell("npm test", str(env.live)) is None
    assert guard.check_shell("pnpm run lint", str(env.live)) is None
    assert guard.check_shell("npm install -g typescript", str(env.live)) is None


# ---- claude_hook.py & codex_hook.py -------------------------------------------------------------

def _run_hook(script: str, payload: dict, env_obj) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(PLUGIN_DIR / script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={**os.environ, "LIVE_CHECKOUT_ROOT": str(env_obj.live), "LIVE_CORE_CHECKOUT": str(env_obj.core)},
    )


def test_claude_hook_checks_terminal_env_hermes_home(env):
    p = _run_hook("claude_hook.py", {
        "tool_name": "Bash",
        "tool_input": {"command": "export HERMES_HOME=$(mktemp -d)"},
        "cwd": str(env.other),
    }, env)
    assert p.returncode == 2
    assert "throwaway HERMES_HOME" in p.stderr
    # One-command prefix form stays allowed
    ok = _run_hook("claude_hook.py", {
        "tool_name": "Bash",
        "tool_input": {"command": "HERMES_HOME=$(mktemp -d) pytest -q"},
        "cwd": str(env.other),
    }, env)
    assert ok.returncode == 0, ok.stderr
    # Malformed non-dict tool_input (e.g. []) must fail closed, never coerce to {}
    bad = _run_hook("claude_hook.py", {"tool_name": "Bash", "tool_input": [], "cwd": str(env.other)}, env)
    assert bad.returncode == 2
    assert "classification failed" in bad.stderr


def test_codex_hook_compatibility_and_install(env, tmp_path: Path):
    # Codex shell_command / exec_command / Bash with cmd string or list
    p = _run_hook("codex_hook.py", {
        "hook_event_name": "PreToolUse",
        "tool_name": "exec_command",
        "tool_input": {"cmd": f"git -C {env.live} add a.txt"},
        "cwd": str(env.other),
    }, env)
    assert p.returncode == 2
    p_list = _run_hook("codex_hook.py", {
        "hook_event_name": "PreToolUse",
        "tool_name": "shell",
        "tool_input": {"command": ["git", "-C", str(env.live), "commit", "-m", "x"]},
        "cwd": str(env.other),
    }, env)
    assert p_list.returncode == 2
    # Codex apply_patch V4A payload targeting live vs worktree
    v4a_live = f"*** Begin Patch\n*** Update File: {env.live}/a.txt\n-hello\n+world\n*** End Patch"
    p_patch = _run_hook("codex_hook.py", {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"input": v4a_live},
        "cwd": str(env.other),
    }, env)
    assert p_patch.returncode == 2
    v4a_wt = f"*** Begin Patch\n*** Update File: {env.wt}/a.txt\n-hello\n+world\n*** End Patch"
    ok_patch = _run_hook("codex_hook.py", {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"input": v4a_wt},
        "cwd": str(env.other),
    }, env)
    assert ok_patch.returncode == 0, ok_patch.stderr

    # Idempotent install into Codex hooks.json
    hooks_json = tmp_path / "codex-hooks.json"
    for _ in range(2):
        res = subprocess.run(
            [sys.executable, str(PLUGIN_DIR / "codex_hook.py"), "--install", "--settings", str(hooks_json)],
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
    data = json.loads(hooks_json.read_text())
    ours = [
        h["command"]
        for entry in data["hooks"]["PreToolUse"]
        for h in entry["hooks"]
        if "codex_hook.py" in h["command"]
    ]
    assert len(ours) == 1


# ---- .githooks/pre-commit & .githooks/pre-rebase ------------------------------------------------

def _hook_env(home: Path, live_root: Path | None = None, **extra: str) -> dict[str, str]:
    clean = {
        k: v for k, v in os.environ.items()
        if k not in {
            "HERMES_AGENT", "HERMES_SESSION_ID", "CLAUDECODE", "ANTIGRAVITY_AGENT", "CODEX_THREAD_ID",
            "HERMES_LIVE_COMMIT_OK", "LIVE_CHECKOUT_ROOT",
        }
    }
    clean.update(GIT_ENV)
    clean["HOME"] = str(home)
    clean["HERMES_MODS_ALLOW_UNSCANNED"] = "1"
    if live_root is not None:
        clean["LIVE_CHECKOUT_ROOT"] = str(live_root)
    clean.update(extra)
    return clean


def _setup_hook_repo(tmp_path: Path):
    home = tmp_path / "home"
    live = home / "code" / "hermes-mods"
    live.parent.mkdir(parents=True)
    _init_repo(live, tmp_path / "origin.git")
    (live / ".githooks").mkdir(exist_ok=True)
    shutil.copy(PRE_COMMIT_HOOK, live / ".githooks" / "pre-commit")
    shutil.copy(PRE_REBASE_HOOK, live / ".githooks" / "pre-rebase")
    shutil.copy(REPO_ROOT / ".gitleaks.toml", live / ".gitleaks.toml")
    (live / ".githooks" / "pre-commit").chmod(0o755)
    (live / ".githooks" / "pre-rebase").chmod(0o755)
    _git("add", ".githooks", ".gitleaks.toml", cwd=live)
    _git("commit", "-qm", "add hooks", cwd=live)
    _git("push", "-q", "origin", "HEAD:main", cwd=live)
    _git("config", "core.hooksPath", ".githooks", cwd=live)

    wt = tmp_path / "wt"
    _git("worktree", "add", "-q", "--detach", str(wt), "origin/main", cwd=live)

    clone = tmp_path / "ci-clone"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(clone)], check=True, capture_output=True)
    _git("config", "core.hooksPath", ".githooks", cwd=clone)
    return home, live, wt, clone


def test_pre_commit_refuses_live_allows_worktree_and_clone(tmp_path: Path):
    home, live, wt, clone = _setup_hook_repo(tmp_path)

    # 1. Direct commit in live checkout is refused.
    (live / "a.txt").write_text("edited in live\n")
    _git("add", "a.txt", cwd=live)
    res_live = _git("commit", "-m", "bad live commit", cwd=live, env=_hook_env(home), check=False)
    assert res_live.returncode != 0
    assert "refusing direct commit inside the live hermes-mods checkout" in res_live.stderr

    # 2. --check-tools mode stays unaffected even inside live checkout.
    check_tools = subprocess.run(
        ["sh", ".githooks/pre-commit", "--check-tools"],
        cwd=live, capture_output=True, text=True, env=_hook_env(home),
    )
    assert "refusing direct commit" not in check_tools.stderr

    # 3. Commit in detached worktree is allowed.
    (wt / "a.txt").write_text("edited in wt\n")
    _git("add", "a.txt", cwd=wt)
    res_wt = _git("commit", "-m", "wt commit", cwd=wt, env=_hook_env(home), check=False)
    assert res_wt.returncode == 0, res_wt.stderr

    # 4. Commit in separate CI/temp clone outside live root is allowed.
    (clone / "a.txt").write_text("edited in clone\n")
    _git("add", "a.txt", cwd=clone)
    res_clone = _git("commit", "-m", "clone commit", cwd=clone, env=_hook_env(home), check=False)
    assert res_clone.returncode == 0, res_clone.stderr


@pytest.mark.parametrize("agent_var", [
    "HERMES_AGENT", "HERMES_SESSION_ID", "CLAUDECODE", "ANTIGRAVITY_AGENT", "CODEX_THREAD_ID",
])
def test_pre_commit_and_pre_rebase_break_glass_rejected_for_agents_allowed_for_human(tmp_path: Path, agent_var: str):
    home, live, _, _ = _setup_hook_repo(tmp_path)
    (live / "a.txt").write_text("break-glass edit\n")
    _git("add", "a.txt", cwd=live)

    # Agent env var + HERMES_LIVE_COMMIT_OK=1 is rejected for pre-commit and pre-rebase.
    r_commit = _git(
        "commit", "-m", "agent break glass", cwd=live,
        env=_hook_env(home, HERMES_LIVE_COMMIT_OK="1", **{agent_var: "1"}), check=False,
    )
    assert r_commit.returncode != 0
    assert "disallowed in agent sessions" in r_commit.stderr

    r_rebase = subprocess.run(
        ["sh", ".githooks/pre-rebase", "origin/main"],
        cwd=live, capture_output=True, text=True,
        env=_hook_env(home, HERMES_LIVE_COMMIT_OK="1", **{agent_var: "1"}),
    )
    assert r_rebase.returncode != 0
    assert "disallowed in agent sessions" in r_rebase.stderr

    # Human break-glass (no agent env vars) is allowed for both hooks.
    r_human_rebase = subprocess.run(
        ["sh", ".githooks/pre-rebase", "origin/main"],
        cwd=live, capture_output=True, text=True,
        env=_hook_env(home, HERMES_LIVE_COMMIT_OK="1"),
    )
    assert r_human_rebase.returncode == 0, r_human_rebase.stderr
    assert "WARNING: HERMES_LIVE_COMMIT_OK=1" in r_human_rebase.stderr

    r_human_commit = _git(
        "commit", "-m", "human break glass", cwd=live,
        env=_hook_env(home, HERMES_LIVE_COMMIT_OK="1"), check=False,
    )
    assert r_human_commit.returncode == 0, r_human_commit.stderr


def test_pre_rebase_refuses_live_allows_worktree_and_clone(tmp_path: Path):
    home, live, wt, clone = _setup_hook_repo(tmp_path)

    r_live = _git("rebase", "--force-rebase", "origin/main", cwd=live, env=_hook_env(home), check=False)
    assert r_live.returncode != 0
    assert "refusing direct rebase inside the live hermes-mods checkout" in r_live.stderr

    r_wt = _git("rebase", "--force-rebase", "origin/main", cwd=wt, env=_hook_env(home), check=False)
    assert r_wt.returncode == 0, r_wt.stderr

    r_clone = _git("rebase", "--force-rebase", "origin/main", cwd=clone, env=_hook_env(home), check=False)
    assert r_clone.returncode == 0, r_clone.stderr
