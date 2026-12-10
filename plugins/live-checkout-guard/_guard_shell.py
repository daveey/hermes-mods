"""Shell command and working-directory checks.

Loaded into guard.py's namespace; see the compatibility facade.
"""
from __future__ import annotations

def _strip_wrappers(words: list[str], cwd: str) -> tuple[list[str], str, dict]:
    """Drop env assignments and wrapper commands (with their option values). Returns (words, cwd, git_env);
    ``env -C DIR`` / ``sudo -D DIR`` move the cwd for this command only."""
    git_env: dict = {}
    while words:
        w = words[0]
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", w, re.S)
        if m:
            if m.group(1) in {"GIT_DIR", "GIT_WORK_TREE", "HERMES_UPDATE_OK", "COACH_ALLOW_LIVE"}:
                git_env[m.group(1)] = m.group(2)
            words = words[1:]
            continue
        name = os.path.basename(w)
        if name not in WRAPPERS:
            break
        opts, chdir = WRAPPER_OPTS[name], CHDIR_OPTS.get(name, set())
        words = words[1:]
        while words and words[0].startswith("-") and words[0] != "-":
            f = words.pop(0)
            if f == "--":
                break
            val = None
            if f.startswith("--") and "=" in f:
                f, val = f.split("=", 1)
            elif f in opts:
                val = words.pop(0) if words else None
            elif not f.startswith("--") and f[:2] in opts and len(f) > 2:
                f, val = f[:2], f[2:]
            if val is not None and f in chdir:
                cwd = _join(cwd, val)
            if val is not None and name == "env" and f in {"-S", "--split-string"}:
                words = _tokens(val) + words  # env -S 'cmd args': the value is the command
        words = words[WRAPPER_POSITIONALS.get(name, 0):]
    return words, cwd, git_env


def _shell_c_script(args: list[str]) -> Optional[str]:
    """The command string of ``bash -c``, ``bash -lc``, ``bash -l -c``, ``bash -o pipefail -c`` ..., else None."""
    seen_c, i = False, 0
    while i < len(args):
        a = args[i]
        if a in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
            i += 2
            continue
        if a == "--":
            i += 1
            break
        if a.startswith("--"):
            i += 1
            continue
        if len(a) > 1 and a[0] in "-+":
            seen_c = seen_c or (a[0] == "-" and "c" in a[1:])
            i += 1
            continue
        break
    return args[i] if seen_c and i < len(args) else None


def _write_where_nofollow(path: str, cwd: str) -> Optional[str]:
    """Like write_where, but a final symlink component is not followed unless it points at a directory
    (where tools like ln create the new entry inside it)."""
    p = _join(cwd, path)
    if p.startswith(UNKNOWN_CWD):
        return None
    if os.path.isdir(p):
        return write_where(p)
    parent, base = os.path.split(os.path.normpath(p))
    return _write_where(os.path.join(os.path.realpath(parent or "."), base))


def _ln_dest(args: list[str], cwd: str) -> Optional[str]:
    tdir, ops, i, opts_done = None, [], 0, False
    while i < len(args):
        a = args[i]
        if not opts_done and a == "--":
            opts_done = True
        elif not opts_done and a.startswith("--target-directory="):
            tdir = a.split("=", 1)[1]
        elif not opts_done and a == "--target-directory" and i + 1 < len(args):
            tdir, i = args[i + 1], i + 1
        elif not opts_done and a.startswith("-") and len(a) > 1 and not a.startswith("--"):
            k = a.find("t")
            if k > 0:
                tdir = a[k + 1:] or (args[i + 1] if i + 1 < len(args) else None)
                i += 0 if a[k + 1:] else 1
        elif not opts_done and a.startswith("--"):
            pass
        else:
            ops.append(a)
        i += 1
    if tdir:
        return tdir
    if len(ops) >= 2:
        return ops[-1]
    return "." if ops else None


def _check_segment(words: list[str], targets: list[str], cwd: str) -> tuple[Optional[str], str]:
    """Returns (reason, new_cwd)."""
    for t in targets:
        if where := write_where(t, cwd):
            return f"output redirection to {t}, inside {where}", cwd
    seg_cwd = cwd
    lead = words[1:] if words and words[0] in {"export", "declare", "typeset", "readonly", "local"} else words
    assigns = [re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", w, re.S) for w in lead]
    shell_vars = _SHELL_VARS.get()
    if lead and all(assigns) and shell_vars is not None:  # `D=x` / `export D=x` alone: D holds for later segments
        for m in filter(None, assigns):
            shell_vars[m.group(1)] = _expand(m.group(2)) if m.group(2) else ""
        return None, seg_cwd
    shell_chdir = bool(words and words[0] in {"cd", "pushd", "command", "builtin"})
    words, cwd, git_env = _strip_wrappers(words, cwd)
    if not words:
        return None, seg_cwd
    why, new_cwd = _check_words(words, cwd, git_env)
    # env -C / sudo -D move the cwd for that one command only; cd/pushd move it for later segments
    return why, (new_cwd if shell_chdir and words[0] in {"cd", "pushd"} else seg_cwd)


def _check_words(words: list[str], cwd: str, git_env: dict) -> tuple[Optional[str], str]:
    cmd = os.path.basename(words[0])
    args = words[1:]
    if cmd in {"cd", "pushd"}:
        operands = args[:]
        while operands and operands[0] in {"-L", "-P", "-e"}:
            operands.pop(0)
        if operands[:1] == ["--"]:
            operands.pop(0)
        if len(operands) > 1 or (operands and operands[0].startswith(("-", "+"))):
            return None, UNKNOWN_CWD
        if not operands and cmd == "pushd":
            return None, UNKNOWN_CWD  # directory stack is not statically known
        raw = operands[0] if operands else "~"
        tgt = _expand(raw)
        if tgt is None or (not os.path.isabs(tgt) and cwd.startswith(UNKNOWN_CWD)):
            return None, UNKNOWN_CWD  # `cd $UNSET` / `cd $(...)`: later relative paths are not proven inside
        return None, os.path.normpath(tgt if os.path.isabs(tgt) else os.path.join(cwd, tgt))
    if cmd == "hermes-sync":
        return None, cwd
    if cmd in SHELLS:
        script = _shell_c_script(args)
        if script is not None:
            return check_shell(script, cwd, _update_checked=True), cwd
    if cmd == "eval" and args:
        return check_shell(" ".join(args), cwd, _update_checked=True), cwd
    if cmd == "git":
        return _check_git(args, cwd, git_env), cwd
    if cmd == "ln":  # only the link being created matters; a source inside the root is just read
        dest = _ln_dest(args, cwd)
        if dest is not None and (where := _write_where_nofollow(dest, cwd)):
            return f"ln creates a link inside {where} ({dest})", cwd
        return None, cwd
    files = [a for a in args if not a.startswith("-")]
    if cmd in {"sed", "gsed"} and any(re.match(r"^-[a-zA-Z]*i|^--in-place", a) for a in args):
        for f in files[1:] if files else []:  # files[0] may be the script
            if where := write_where(f, cwd):
                return f"in-place sed on {f}, inside {where}", cwd
        for f in files[:1]:
            if (where := write_where(f, cwd)) and not any(a == "-e" for a in args) and len(files) == 1:
                return f"in-place sed on {f}, inside {where}", cwd
    if cmd == "perl" and any(re.match(r"^-[a-zA-Z]*i", a) for a in args):
        for f in files:
            if where := write_where(f, cwd):
                return f"in-place perl edit of {f}, inside {where}", cwd
    if cmd == "tee":
        for f in files:
            if where := write_where(f, cwd):
                return f"tee writes {f}, inside {where}", cwd
    if cmd in WRITE_ALL:
        for f in files:
            if where := write_where(f, cwd):
                return f"{cmd} on {f}, inside {where}", cwd
    if cmd in {"cp", "install", "rsync"} and files and (where := write_where(files[-1], cwd)):
        return f"{cmd} into {where} ({files[-1]})", cwd
    if cmd == "patch":
        patch_dir = cwd
        out_file = None
        patch_ops = []
        i, opts_done = 0, False
        val_opts = {
            "-p", "--strip", "-i", "--input", "-r", "--reject-file", "-B", "--prefix",
            "-Y", "--basename-prefix", "-z", "--suffix", "-V", "--version-control",
            "-F", "--fuzz", "-g", "--get", "-D", "--ifdef", "--read-only", "--quoting-style",
        }
        while i < len(args):
            a = args[i]
            if not opts_done and a == "--":
                opts_done = True
            elif not opts_done and a in {"-d", "--directory"} and i + 1 < len(args):
                patch_dir = _join(cwd, args[i + 1])
                i += 1
            elif not opts_done and a.startswith("--directory="):
                patch_dir = _join(cwd, a.split("=", 1)[1])
            elif not opts_done and a.startswith("-d") and len(a) > 2:
                patch_dir = _join(cwd, a[2:])
            elif not opts_done and a in {"-o", "--output"} and i + 1 < len(args):
                out_file = args[i + 1]
                i += 1
            elif not opts_done and a.startswith("--output="):
                out_file = a.split("=", 1)[1]
            elif not opts_done and a.startswith("-o") and len(a) > 2:
                out_file = a[2:]
            elif not opts_done and a in val_opts and i + 1 < len(args):
                i += 1
            elif not opts_done and a.startswith("-"):
                pass
            else:
                patch_ops.append(a)
            i += 1
        if out_file is not None:
            if where := write_where(out_file, patch_dir):
                return f"patch writes {out_file}, inside {where}", cwd
            return None, cwd
        if patch_ops:
            if where := write_where(patch_ops[0], patch_dir):
                return f"patch modifies {patch_ops[0]}, inside {where}", cwd
        elif where := write_where(".", patch_dir):
            return f"patch modifies files inside {where}", cwd
        return None, cwd
    if cmd == "dd":
        for a in args:
            if a.startswith("of="):
                target = a[3:]
                if target and (where := write_where(target, cwd)):
                    return f"dd writes {target}, inside {where}", cwd
        return None, cwd
    if cmd in PKG_MANAGERS:
        pkg_dir = cwd
        explicit_dir = False
        is_global = False
        sub = None
        i = 0
        dir_opts = {"--prefix", "--dir", "--cwd", "-C"}
        val_opts = {"--registry", "--cache", "--userconfig", "--config", "-w", "--workspace", "--filter", "-F"}
        while i < len(args):
            a = args[i]
            if a == "--":
                break
            if a in {"-g", "--global"}:
                is_global = True
            elif a in dir_opts and i + 1 < len(args):
                pkg_dir = _join(cwd, args[i + 1])
                explicit_dir = True
                i += 1
            elif any(a.startswith(opt + "=") for opt in ("--prefix", "--dir", "--cwd")):
                pkg_dir = _join(cwd, a.split("=", 1)[1])
                explicit_dir = True
            elif a in val_opts and i + 1 < len(args):
                i += 1
            elif a.startswith("-"):
                pass
            elif sub is None:
                sub = a
            i += 1
        if sub in PKG_MUTATING_SUBS and (explicit_dir or not is_global):
            if where := write_where(".", pkg_dir):
                return f"{cmd} {sub} targets {where}", cwd
        return None, cwd
    return None, cwd


def _cwd_segments(toks: list[str]) -> list[tuple[list[str], str]]:
    """Keep operators: a successful cd only dominates the rest of its && list."""
    out, cur = [], []
    for t in toks:
        if t in SEPARATORS or t and set(t) <= set(";&|()"):
            out.append((cur, t))
            cur = []
        else:
            cur.append(t)
    out.append((cur, ""))
    return out


_CWD_PREFIXES = {"{", "!", "then", "do", "else", "elif", "if", "while", "until"}
_CWD_COMPOUND = _CWD_PREFIXES | {"for", "select", "case", "function", "done", "fi", "}", "popd"}


def _check_cwd_flow(toks: list[str], cwd: str) -> Optional[str]:
    segments = _cwd_segments(toks)
    # This is deliberately not a full shell CFG. With compounds, pipes, or
    # subshells, retain every possible cwd and iterate for loop back-edges.
    # Never infer success from exists(): cd can fail after this hook returns.
    compound = any((seg and seg[0] in _CWD_COMPOUND) or
                   (op and op not in {";", "&&", "||"}) for seg, op in segments)
    looping = any(seg and seg[0] in {"for", "select", "while", "until"} for seg, _ in segments)
    possible, skipped = {cwd}, set()
    for _ in range(64 if looping else 1):
        before = possible.copy()
        for seg, op in segments:
            words, targets = _redirect_targets(seg)
            while words and words[0] in _CWD_PREFIXES:
                words = words[1:]
            successors = set()
            for current in sorted(possible):
                why, destination = _check_segment(words[:], targets, current)
                if why:
                    return why
                # Unknown destinations must not erase a known protected cwd.
                if destination.startswith(UNKNOWN_CWD):
                    # cd - / directory-stack operations can return to a cwd
                    # from earlier in this AND-list, not just stay here.
                    successors.update(possible | skipped)
                else:
                    successors.add(destination)
            skipped.update(possible)  # failed/skipped commands retain their cwd
            if not compound and op == "&&":
                possible = successors
            else:
                possible |= successors | skipped
                skipped.clear()
            if len(possible | skipped) > 64:
                return "directory control flow exceeds safe analysis bound; use explicit workdir and absolute paths"
        if not looping or possible == before:
            return None
    return "directory control flow does not converge; use explicit workdir and absolute paths"


def check_shell(cmd: str, cwd: Optional[str] = None, *, _update_checked: bool = False) -> Optional[str]:
    cwd = os.path.expanduser(cwd) if cwd else os.getcwd()
    if not _update_checked and (why := _check_update(cmd, cwd)):
        return why
    if not cmd.strip():
        return None
    token = _SHELL_VARS.set({}) if _SHELL_VARS.get() is None else None  # nested sh -c / eval share the outer vars
    try:
        return _check_cwd_flow(_tokens(cmd), cwd)
    finally:
        if token is not None:
            _SHELL_VARS.reset(token)


# ---- a throwaway HERMES_HOME that would persist in the terminal session -------------------------
