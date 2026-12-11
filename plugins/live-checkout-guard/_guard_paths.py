"""live-checkout-guard core: decide whether a tool call would mutate the protected live checkout in place.

Pure functions, no Hermes imports, shared by the Hermes plugin (__init__.py) and the Claude Code hook.
Each ``check_*`` returns None (allow) or a short reason string (refuse).

Protected roots, compared after ``realpath`` so symlinks into them (e.g. ``~/.hermes/plugins/<name>``) count as
inside: ``$LIVE_CHECKOUT_ROOT`` (default ``~/code/hermes-mods``) and the live Hermes core checkout(s)
(``core_roots()``: ``$LIVE_CORE_CHECKOUT``, else ``~/.hermes/hermes-agent`` plus the checkout the running
``hermes_cli`` was imported from). Kill switch: ``LIVE_CHECKOUT_GUARD=0``.

Best-effort lexical analysis, not a sandbox. See README.md for limitations.
"""

from __future__ import annotations

import ast
import contextvars
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

DEFAULT_ROOT = "~/code/hermes-mods"

GIT_BLOCKED = {"commit", "stash", "rebase", "reset", "checkout", "restore", "apply", "am", "cherry-pick",
               "merge", "switch", "pull", "revert", "clean", "add", "rm", "mv"}
GIT_STASH_READ = {"list", "show"}
PKG_MANAGERS = {"npm", "pnpm", "yarn", "bun"}
PKG_MUTATING_SUBS = {"install", "i", "ci", "add", "remove", "rm", "uninstall", "update", "up", "upgrade"}
# commands whose every path argument is written/removed
WRITE_ALL = {"rm", "mv", "touch", "truncate", "rmdir", "mkdir", "chmod", "unlink"}
# wrapper -> options that take a value (as the next word, ``--opt=value`` or attached ``-nVALUE``)
WRAPPER_OPTS = {
    "sudo": {"-u", "-g", "-p", "-C", "-U", "-r", "-t", "-T", "-D", "-h", "--user", "--group", "--prompt",
             "--close-from", "--other-user", "--role", "--type", "--command-timeout", "--chdir", "--host"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"},
    "time": {"-f", "-o", "--format", "--output"},
    "caffeinate": {"-t", "-w"},
    "exec": {"-a"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "nohup": set(), "command": set(), "builtin": set(),
}
WRAPPERS = set(WRAPPER_OPTS)
WRAPPER_POSITIONALS = {"timeout": 1}  # `timeout DURATION cmd`
CHDIR_OPTS = {"env": {"-C", "--chdir"}, "sudo": {"-D", "--chdir"}}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")", ";;"}
FILE_MUTATORS = {"write_file", "patch"}


def enabled() -> bool:
    return os.environ.get("LIVE_CHECKOUT_GUARD", "1").strip().lower() not in {"0", "false", "off", "no"}


def root() -> str:
    return os.path.realpath(os.path.expanduser(os.environ.get("LIVE_CHECKOUT_ROOT") or DEFAULT_ROOT))


def root_label() -> str:
    return os.environ.get("LIVE_CHECKOUT_ROOT") or DEFAULT_ROOT


# ---- the live core checkout ----------------------------------------------------------------------
# Every running backend imports from it and the core updater only fast-forwards it while it is clean and on
# main. On 2026-11-12 a worker agent ran `cd ~/.hermes/hermes-agent && git checkout -q --detach ...` on a node
# without the coach plugin (whose rule covered it) and the updater skipped every pass for 1h25m.
DEFAULT_CORE = "~/.hermes/hermes-agent"
CORE_WHERE = "the live core checkout"
_OFF = {"", "0", "off", "false", "no", "none"}


def core_roots() -> list[str]:
    """Realpaths of the live core checkout(s) to protect. ``$LIVE_CORE_CHECKOUT`` (``os.pathsep`` list; empty /
    ``0`` / ``off`` disables) replaces the defaults: ``~/.hermes/hermes-agent`` and the checkout the in-process
    ``hermes_cli`` was imported from (the mini runs core from ``~/code/hermes-agent``). A candidate counts only
    when it is a git checkout; the in-process one only when it is a main clone (``.git`` directory), never a
    linked worktree, so a backend started from a scratch worktree does not lock that worktree."""
    env = os.environ.get("LIVE_CORE_CHECKOUT")
    cands: list[tuple[str, bool]] = []
    if env is not None:
        if env.strip().lower() in _OFF:
            return []
        cands = [(c, False) for c in env.split(os.pathsep) if c.strip()]
    else:
        cands.append((DEFAULT_CORE, False))
        f = getattr(sys.modules.get("hermes_cli"), "__file__", None)
        if isinstance(f, str) and f:
            cands.append((str(Path(f).resolve().parents[1]), True))
    mods, out = root(), []
    for c, main_clone_only in cands:
        r = os.path.realpath(os.path.expanduser(c.strip()))
        dot = os.path.join(r, ".git")
        if (os.path.isdir(dot) if main_clone_only else os.path.exists(dot)) and r not in out and r != mods:
            out.append(r)
    return out


def _label(r: str) -> str:
    home = os.path.realpath(os.path.expanduser("~"))
    return "~" + r[len(home):] if r == home or r.startswith(home + os.sep) else r


def _inside(r: str, base: str) -> bool:
    return r == base or r.startswith(base + os.sep)


def _match_root(r: str) -> Optional[str]:
    """The protected root containing realpath ``r`` (the mods root first), else None."""
    for base in [root(), *core_roots()]:
        if _inside(r, base):
            return base
    return None


def _where(base: str) -> str:
    return "the live checkout" if base == root() else f"{CORE_WHERE} {_label(base)}"


def _core_ignored(r: str, base: str) -> bool:
    """A gitignored runtime path in a core checkout (logs, venv, build output): writable, like coach's rule.
    ``node_modules`` is ignored but is the live dependency install, so it is not. Unknown counts as tracked."""
    rel = os.path.relpath(r, base)
    parts = Path(rel).parts
    if rel == "." or not parts or parts[0] == ".git" or "node_modules" in parts[:2]:
        return False
    try:
        out = subprocess.run(["git", "-C", base, "check-ignore", "-q", "--", rel], capture_output=True, timeout=3)
    except Exception:
        return False
    return out.returncode == 0


def _write_where(r: Optional[str]) -> Optional[str]:
    """Where a write to realpath ``r`` would land ("the live checkout" / "the live core checkout ~/..."), or None."""
    if r is None:
        return None
    base = _match_root(r)
    if base is None or (base != root() and _core_ignored(r, base)):
        return None
    return _where(base)


# Shell analysis only: variables assigned earlier in the same command (``D=$TMPDIR/x; rm -rf $D``; a None value
# means "assigned, value unknown"). None outside check_shell, so file-tool and python paths are taken literally.
_SHELL_VARS: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("lcg_shell_vars", default=None)
# A cwd we cannot know (``cd $UNSET``, ``cd $(...)``): relative paths under it are not proven inside the root.
UNKNOWN_CWD = "\x00unknown-cwd"
_VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def _expand(path: str) -> Optional[str]:
    """Expand ``~``, ``$NAME`` and ``${NAME}`` (in-command assignments first, then the environment) while
    analysing a shell command. None when something stays unresolved (unset variable, ``$(...)``, backticks,
    other ``${...}`` forms): such a path is not proven inside the root."""
    shell_vars = _SHELL_VARS.get()
    if shell_vars is None:
        return os.path.expanduser(path)
    missing = False

    def sub(m: re.Match) -> str:
        nonlocal missing
        name = m.group(1) or m.group(2)
        val = shell_vars[name] if name in shell_vars else os.environ.get(name)
        if val is None:
            missing = True
            return ""
        return val

    out = _VAR.sub(sub, os.path.expanduser(path))
    if missing or "$" in out or "`" in out:
        return None
    return os.path.expanduser(out)


def _resolve(path: str, cwd: Optional[str] = None) -> Optional[str]:
    """Realpath of ``path`` relative to ``cwd``; None when it cannot be known."""
    if not path or path.startswith(UNKNOWN_CWD):
        return None
    p = _expand(path)
    if p is None:
        return None
    if not os.path.isabs(p):
        if cwd and cwd.startswith(UNKNOWN_CWD):
            return None
        p = os.path.join(cwd or os.getcwd(), p)
    return os.path.realpath(p)


def root_of(path: str, cwd: Optional[str] = None) -> Optional[str]:
    """The protected root (mods root or a core checkout) ``path`` resolves into, else None."""
    r = _resolve(path, cwd)
    return _match_root(r) if r is not None else None


def in_root(path: str, cwd: Optional[str] = None) -> bool:
    """True if ``path`` (relative to ``cwd``) resolves, through symlinks, to a protected root or below."""
    return root_of(path, cwd) is not None


def write_where(path: str, cwd: Optional[str] = None) -> Optional[str]:
    """Where writing ``path`` would land, when that is refused (see ``_write_where``); else None."""
    resolved = _resolve(path, cwd)
    if resolved is None and path and path[0] not in "/~$`" and _SHELL_VARS.get() is not None:
        # A relative output such as pr$n.json can still hit the current checkout
        # even when a loop variable is not statically known. Absolute evidence
        # paths retain their existing treatment.
        return _write_where(_resolve(".", cwd))
    return _write_where(resolved)


def core_message(why: str) -> str:
    m = re.search(re.escape(CORE_WHERE) + r" (\S+?)[),.]?(?:\s|$)", why)
    c = m.group(1) if m else DEFAULT_CORE
    return (f"[live-checkout-guard] Refused: {why}.\n"
            f"{c} is the live Hermes core checkout: every running backend imports from it, and the core updater "
            "only fast-forwards it while it is clean and on main. A HEAD move (checkout/switch --detach, reset, "
            "merge, ...) or a source edit there makes the updater skip every pass (\"checkout not on main\") and "
            "leaves running backends on skewed code.\n"
            "  read another revision without moving HEAD:  "
            f"git -C {c} show origin/main:<path>\n"
            "  change core in a worktree:  ~/.hermes/bin/hermes-core-wt new <slug>   "
            f"(or git -C {c} worktree add --detach ~/code/_wt/core-<slug> origin/main)\n"
            "Allowed on the core checkout: reads (log/show/diff/status/grep), git fetch, git worktree add, and "
            "writes to gitignored runtime paths (logs, venv, build output; not node_modules). Updates go through "
            "the fenced core updater. Only for a git step the user explicitly asked for in the live tree (e.g. "
            "putting a detached checkout back on main): use an authenticated operator terminal, not an agent-inline approval flag.")


def message(why: str) -> str:
    if why.startswith("worktree discovery-root sprawl:"):
        return (f"[live-checkout-guard] Refused: {why}.\n"
                "Create ad-hoc linked worktrees under ~/code/_wt/<slug>, not directly in ~/code/. "
                "Repository-internal managed .worktrees remain allowed. After merge, remove your clean "
                "tree with `git -C <repo> worktree remove <path>`; do not force-remove dirty or active trees. "
                "Existing worktree ownership/GC handles retained trees; this guard never deletes them.")
    if why.startswith(HOME_EXPORT_WHY):
        return home_export_message(why)
    if CORE_WHERE in why:
        return core_message(why)
    if why == "unfenced hermes update":
        return ("[live-checkout-guard] Refused: unfenced hermes update. Core updates go through each "
                "host's fenced route: the hub's hermes-core-update.timer (every 10 min, drain-first, "
                "batched) and hermes-sync's drain windows on the Macs. To wait for a commit, schedule "
                "the card with a wake check like `ssh <hub> 'git -C ~/.hermes/hermes-agent "
                "merge-base --is-ancestor <sha> HEAD'`. Read-only update flags are allowed. "
                "An agent-inline HERMES_UPDATE_OK=1 is not user approval; use an authenticated operator terminal for a user-approved update only.")
    r = root_label()
    return (f"[live-checkout-guard] Refused: {why}.\n"
            f"{r} is the live checkout that the sync job and other agents load from; edit it in place and "
            "you break their view of it. Work in a detached worktree instead:\n"
            f"  git -C {r} fetch origin\n"
            f"  git -C {r} worktree add --detach ~/code/_wt/mods-<slug> origin/main   # outside the live checkout\n"
            "  cd <that worktree>; edit, test, git commit\n"
            "  git push origin HEAD:main            # publish; the sync job fast-forwards the live checkout\n"
            f"  git -C {r} worktree remove <that worktree>   # when done\n"
            f"Allowed on the live checkout: reads, git fetch, git worktree add, a clean `git merge --ff-only "
            "origin/main`, hermes-sync, skill_manage.")


# ---- paths: patch / write_file / editor tools --------------------------------------------------

_V4A = re.compile(r"^\*\*\* (?:Update|Add|Delete) File:\s*(.+?)\s*$|^\*\*\* Move to:\s*(.+?)\s*$", re.M)


def check_file_tool(tool: str, args: dict, cwd: Optional[str] = None) -> Optional[str]:
    cwd = args.get("workdir") or cwd
    paths = [args.get(k) for k in ("path", "file_path", "notebook_path") if isinstance(args.get(k), str)]
    if isinstance(args.get("patch"), str):
        for m in _V4A.finditer(args["patch"]):
            paths.append(m.group(1) or m.group(2))
    for p in paths:
        if where := write_where(p, cwd):
            return f"{tool} would write {p}, inside {where}"
    return None


# ---- shell -------------------------------------------------------------------------------------
