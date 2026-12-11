"""Git mutation checks for protected checkouts.

Loaded into guard.py's namespace; see the compatibility facade.
"""
from __future__ import annotations

def _git_clean(d: str) -> bool:
    try:
        out = subprocess.run(["git", "-C", d, "status", "--porcelain", "--untracked-files=all"], capture_output=True,
                             text=True, timeout=10)
    except Exception:
        return False
    return out.returncode == 0 and not out.stdout.strip()


def _join(cwd: str, p: str) -> str:
    q = _expand(p)
    if q is None:
        return UNKNOWN_CWD
    return q if os.path.isabs(q) else os.path.join(cwd, q)


_BRANCH_MUTATE_SHORT = set("fDdMmCcu")
_BRANCH_MUTATE_LONG = {
    "--delete", "--move", "--force", "--copy", "--unset-upstream", "--edit-description",
    "--set-upstream-to", "--create-reflog",
}
_BRANCH_LIST_FLAGS = {"-l", "--list", "-a", "--all", "-r", "--remotes", "--show-current"}
_BRANCH_VALUE_FLAGS = {
    "--format", "--sort", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged",
    "--color", "--column", "--abbrev", "--recurse-submodules",
}

_CONFIG_READ_FLAGS = {
    "-l", "--list", "--get", "--get-all", "--get-regexp", "--get-urlmatch",
    "--get-color", "--get-colorbool",
}
_CONFIG_MUTATE_FLAGS = {
    "--add", "--replace-all", "--unset", "--unset-all",
    "--rename-section", "--remove-section", "-e", "--edit",
}
_CONFIG_VALUE_FLAGS = {"--default", "--type", "-f", "--file", "--blob"}
_CONFIG_READ_SUBCMDS = {"get", "list"}
_CONFIG_MUTATE_SUBCMDS = {"set", "unset", "rename-section", "remove-section", "edit"}


def _git_branch_mutates(rest: list[str]) -> bool:
    listing = False
    positionals = []
    i = 0
    opts_done = False
    while i < len(rest):
        a = rest[i]
        if not opts_done and a == "--":
            opts_done = True
            i += 1
            continue
        if not opts_done and a.startswith("--"):
            flag = a.split("=", 1)[0]
            if flag in _BRANCH_MUTATE_LONG:
                return True
            if flag in _BRANCH_LIST_FLAGS:
                listing = True
            elif flag in _BRANCH_VALUE_FLAGS:
                if "=" not in a and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                    i += 1
            i += 1
            continue
        if not opts_done and a.startswith("-") and len(a) > 1:
            chars = set(a[1:])
            if chars & _BRANCH_MUTATE_SHORT:
                return True
            if chars & {"l", "a", "r"}:
                listing = True
            i += 1
            continue
        positionals.append(a)
        i += 1
    return bool(positionals) and not listing


def _git_config_mutates(rest: list[str]) -> bool:
    if not rest:
        return False
    if rest[0] in _CONFIG_MUTATE_SUBCMDS:
        return True
    if rest[0] in _CONFIG_READ_SUBCMDS:
        return False
    read_mode = False
    positionals = []
    i = 0
    opts_done = False
    while i < len(rest):
        a = rest[i]
        if not opts_done and a == "--":
            opts_done = True
            i += 1
            continue
        if not opts_done and a.startswith("--"):
            flag = a.split("=", 1)[0]
            if flag in _CONFIG_MUTATE_FLAGS:
                return True
            if flag in _CONFIG_READ_FLAGS:
                read_mode = True
            elif flag in _CONFIG_VALUE_FLAGS and "=" not in a and i + 1 < len(rest):
                i += 1
            i += 1
            continue
        if not opts_done and a.startswith("-") and len(a) > 1:
            chars = set(a[1:])
            if "e" in chars:
                return True
            if "l" in chars:
                read_mode = True
            if "f" in chars and len(a) == 2 and i + 1 < len(rest):
                i += 1
            i += 1
            continue
        positionals.append(a)
        i += 1
    return (not read_mode) and len(positionals) >= 2


def _git_worktree_remove_target(rest: list[str], cwd: str, *, in_live: bool = False) -> Optional[str]:
    if not rest or rest[0] != "remove":
        return None
    operands = []
    opts_done = False
    for a in rest[1:]:
        if not opts_done and a == "--":
            opts_done = True
            continue
        if not opts_done and a.startswith("-"):
            continue
        operands.append(a)
    if not operands:
        return "git worktree remove with no target path inside a live checkout" if in_live else None
    for a in operands:
        resolved = _resolve(a, cwd)
        if resolved is None:
            if in_live:
                return f"git worktree remove with unresolvable target ({a}) inside a live checkout"
            continue
        if base := _match_root(resolved):
            return f"git worktree remove targeting {_where(base)} ({a})"
    return None


def _git_worktree_sprawl(rest: list[str], cwd: str) -> Optional[str]:
    """Keep ad-hoc linked trees out of the top-level code discovery root.

    Repository-internal managed trees and scratch fixtures elsewhere are unaffected.
    This is a tool-call guard, not a Git wrapper or an OS sandbox.
    """
    if not rest or rest[0] not in {"add", "move"}:
        return None
    operands = []
    i, opts_done = 1, False
    while i < len(rest):
        arg = rest[i]
        if not opts_done and arg == "--":
            opts_done = True
        elif not opts_done and arg.startswith("--"):
            # Git accepts unambiguous long-option abbreviations.
            option = arg.split("=", 1)[0]
            if "--reason".startswith(option) and "=" not in arg:
                i += 1
        elif not opts_done and arg.startswith("-"):
            # parse-options accepts short bundles, including -fb <branch>.
            for pos, flag in enumerate(arg[1:], 1):
                if flag in "bB":
                    if pos == len(arg) - 1:
                        i += 1
                    break
        else:
            operands.append(arg)
        i += 1
    index = 0 if rest[0] == "add" else 1
    if len(operands) <= index:
        return None  # Git itself rejects a missing destination.
    target = operands[index]
    resolved = _resolve(target, cwd)
    effective_target = target
    # Git appends the source basename when moving into an existing directory.
    # Check the resulting entry, not its managed parent (e.g. ~/code/_wt).
    if rest[0] == "move" and resolved is not None and os.path.isdir(resolved):
        basename = os.path.basename(os.path.normpath(operands[0]))
        effective_target = os.path.join(target, basename)
        resolved = _resolve(effective_target, cwd)
    code = os.path.realpath(os.path.expanduser("~/code"))
    expanded = _expand(effective_target)
    lexical = os.path.abspath(os.path.join(cwd, expanded)) if expanded is not None else None
    # Resolve the parent independently: an outward final symlink must not hide
    # a directory entry in code, even when code itself is reached via an alias.
    paths = [p for p in (resolved, lexical) if p is not None]
    if lexical is not None:
        paths.append(os.path.join(os.path.realpath(os.path.dirname(lexical)),
                                  os.path.basename(lexical)))
    # `move <tree> <existing-directory>` appends the source basename.
    into_code = rest[0] == "move" and resolved == code
    if into_code or any(os.path.dirname(p) == code for p in paths):
        return f"worktree discovery-root sprawl: git worktree {rest[0]} destination {target}"
    return None


def _check_git(args: list[str], cwd: str, git_env: Optional[dict] = None) -> Optional[str]:
    """``git_env``: GIT_DIR / GIT_WORK_TREE assignments that prefixed the command (relative to ``cwd``)."""
    git_env = git_env or {}
    d, i = cwd, 0
    git_dir = _join(cwd, git_env["GIT_DIR"]) if git_env.get("GIT_DIR") else None
    work_tree = _join(cwd, git_env["GIT_WORK_TREE"]) if git_env.get("GIT_WORK_TREE") else None
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a == "-C" and i + 1 < len(args):
            d = _join(d, args[i + 1])
            i += 1
        elif a in {"--git-dir", "--work-tree"} and i + 1 < len(args):
            if a == "--git-dir":
                git_dir = _join(d, args[i + 1])
            else:
                work_tree = _join(d, args[i + 1])
            i += 1
        elif a.startswith("--git-dir="):
            git_dir = _join(d, a.split("=", 1)[1])
        elif a.startswith("--work-tree="):
            work_tree = _join(d, a.split("=", 1)[1])
        elif a in {"-c", "--namespace", "--exec-path"}:
            i += 1
        i += 1
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    via = ""
    base = None
    if git_dir and (base := root_of(git_dir)):
        via = " (via --git-dir/GIT_DIR)"
    elif work_tree and (base := root_of(work_tree)):
        via = " (via --work-tree/GIT_WORK_TREE)"
    elif not git_dir and not work_tree:
        base = root_of(d)
    if sub == "worktree":
        if why := _git_worktree_sprawl(rest, d):
            return why
        if why := _git_worktree_remove_target(rest, d, in_live=base is not None):
            return why
    if base is None:
        return None  # an explicit git dir / work tree elsewhere wins over the cwd
    if base != root():
        return _check_core_git(sub, rest, _where(base) + via)
    clean_dir = d if in_root(d) else root()
    if sub == "update-ref":
        # stdin can name arbitrary refs; never infer safety from shell input.
        if "--stdin" in rest or any(
                a == "HEAD" or a.startswith("refs/heads/")
                or a == "refs/stash" or a.startswith("refs/hermes-retire/") for a in rest):
            return f"raw git update-ref on protected refs in the live checkout{via}"
    if sub == "reflog" and rest and rest[0] in {"delete", "expire", "drop", "write"}:
        if "--all" in rest or any(
                a == "HEAD" or a.startswith("HEAD@{") or a.startswith("refs/heads/")
                or a == "stash" or a.startswith("stash@{") or a == "refs/stash"
                or a.startswith("refs/stash@{") or a.startswith("refs/hermes-retire/") for a in rest[1:]):
            return f"raw git reflog mutation on protected refs in the live checkout{via}"
    if sub == "branch" and _git_branch_mutates(rest):
        return f"mutating git branch in the live checkout{via}"
    if sub == "config" and _git_config_mutates(rest):
        return f"mutating git config in the live checkout{via}"
    if sub == "stash":
        return None if rest and rest[0] in GIT_STASH_READ else f"git stash in the live checkout{via}"
    if sub == "pull":  # only a clean `git merge --ff-only origin/main` may update the live checkout
        return f"git pull in the live checkout{via} (use `git fetch origin && git merge --ff-only origin/main`)"
    if sub == "merge":
        refs = [a for a in rest if not a.startswith("-")]
        if "--ff-only" not in rest:
            return f"git merge without --ff-only in the live checkout{via}"
        if refs != ["origin/main"]:
            return f"git merge --ff-only is only allowed for origin/main in the live checkout{via}"
        if not _git_clean(clean_dir):
            return "git merge --ff-only with uncommitted changes in the live checkout (dirty or untracked files)"
        return None
    if sub in GIT_BLOCKED:
        return f"git {sub} in the live checkout{via}"
    return None


def _check_core_git(sub: str, rest: list[str], where: str) -> Optional[str]:
    """The core checkout: every HEAD move or tree write is refused, including a clean ff-only merge and pull
    (only the fenced core updater moves it). Reads, fetch, ``stash list|show`` and ``worktree add`` stay allowed."""
    if sub == "update-ref" and ("--stdin" in rest or any(a == "HEAD" or a.startswith("refs/heads/")
                                                         or a == "refs/stash" for a in rest)):
        return f"git update-ref in {where}"
    if sub == "reflog" and rest and rest[0] in {"expire", "delete", "drop", "write"}:
        return f"git reflog {rest[0]} in {where}"
    if sub == "branch" and _git_branch_mutates(rest):
        return f"mutating git branch in {where}"
    if sub == "config" and _git_config_mutates(rest):
        return f"mutating git config in {where}"
    if sub == "stash":
        return None if rest and rest[0] in GIT_STASH_READ else f"git stash in {where}"
    if sub in GIT_BLOCKED:
        return f"git {sub} in {where}"
    return None


