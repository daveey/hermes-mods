"""Updater pipeline and script checks.

Loaded into guard.py's namespace; see the compatibility facade.
"""
from __future__ import annotations

# Flags verified against `hermes update --help`; none of the backup/restart flags is read-only.
UPDATE_READ_ONLY = {"-h", "--help", "--check", "--plan", "--list-venv-holders", "--install-id"}
SSH_VALUE_OPTIONS = set("BbcDEeFIiJLlmOopPQRSWw")


def _update_tokens(source: str) -> list[str]:
    # Preserve quoted newlines as data; turn only unquoted command boundaries into
    # semicolons. shlex otherwise consumes the newline terminating a comment.
    cooked, quote, escaped, comment = [], "", False, False
    for char in _expose_substitutions(source):  # `out="$(hermes update)"` updates like `out=$(hermes update)`
        if comment:
            if char == "\n":
                cooked.append(" ; ")
                comment = False
            continue
        if escaped:
            cooked.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            cooked.append(char)
            escaped = True
        elif char in {"'", '"'} and (not quote or quote == char):
            quote = "" if quote else char
            cooked.append(char)
        elif char == "#" and not quote and (not cooked or cooked[-1][-1:].isspace()):
            comment = True
        elif char == "\n" and not quote:
            cooked.append(" ; ")
        else:
            cooked.append(char)
    lex = shlex.shlex("".join(cooked), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return _tokens(source)


def _update_source(source: str) -> str:
    """Remove heredoc data, not following commands. This pass is update-only: existing
    checkout-write analysis deliberately retains its conservative heredoc behavior."""
    lines, pending = [], []
    for line in source.splitlines(keepends=True):
        if pending:
            delimiter, strip_tabs, execute = pending[0]
            candidate = line.rstrip("\r\n")
            if (candidate.lstrip("\t") if strip_tabs else candidate) == delimiter:
                pending.pop(0)
            elif execute:
                lines.append(line)
            continue
        lines.append(line)
        toks = _update_tokens(line)
        words, _, assignments = _strip_wrappers(toks[:], os.getcwd())
        execute = bool(words and os.path.basename(words[0]) in SHELLS | {"ssh"})
        for i, token in enumerate(toks[:-1]):
            if token == "<<" and "$((" not in line:
                delimiter = toks[i + 1]
                pending.append((delimiter.lstrip("-"), delimiter.startswith("-"), execute))
    return "".join(lines)


def _ssh_script(args: list[str]) -> str:
    """SSH concatenates remote argv with spaces; options before the host belong to SSH."""
    i, host_seen = 0, False
    while i < len(args):
        arg = args[i]
        if arg == "--":
            i += 1
            if host_seen:
                break
            continue
        if not arg.startswith("-") or arg == "-":
            if host_seen:
                break
            host_seen = True
            i += 1
            continue
        for j, flag in enumerate(arg[1:], 1):
            if flag in SSH_VALUE_OPTIONS:
                if j == len(arg) - 1:
                    i += 1
                break
        i += 1
    return " ".join(args[i:])


def _update_printed_script(words: list[str]) -> Optional[str]:
    """Literal echo / printf %s output only; not a shell evaluator.

    Preserve operand concatenation: scanning each quoted argument separately
    would mistake `printf '%s' 'echo ' 'hermes update' | bash` for an updater.
    Unsupported formats/expansions stay outside this bounded advisory rule.
    """
    cmd, args = os.path.basename(words[0]), words[1:]
    if not args or any('$' in a or '`' in a for a in args):
        return None
    if cmd == 'echo':
        if args[0] == '-n':
            args = args[1:]
        if args and args[0].startswith('-'):
            return None
        return ' '.join(args)
    if cmd != 'printf':
        return None
    if args[0] == '--':
        args = args[1:]
    if not args or args[0].startswith('-'):
        return None
    fmt, values = args[0], args[1:]
    # Only fixed escapes and string conversions; no %b, numeric formatting,
    # command computation, or locale-dependent evaluation.
    parts = re.split(r'(%s|%%|\\[nrt\\])', fmt)
    if any('%' in p or '\\' in p for p in parts[::2]):
        return None
    slots = parts.count('%s')
    rounds = max(1, (len(values) + slots - 1) // slots) if slots else 1
    if len(fmt) * rounds + sum(map(len, values)) > 131072:
        return None  # unsupported output size; never allocate an expanded product
    out, at = [], 0
    escapes = {r'\n': '\n', r'\r': '\r', r'\t': '\t', '\\\\': '\\', '%%': '%'}
    for _ in range(rounds):
        for part in parts:
            if part == '%s':
                out.append(values[at] if at < len(values) else '')
                at += 1
            else:
                out.append(escapes.get(part, part))
    return ''.join(out)


def _update_hd_feeds_shell(prefix: str, rest: str) -> bool:
    """Positive stdin path only; unknown readers are not an updater sandbox.

    The default shared parser stays conservative for checkout writes. The additive
    updater rule instead requires plain cat stages reaching a stdin-reading shell.
    Its original updater pass still supplies the unchanged refusal floor.
    """
    header = _HD_SEPARATOR.split(prefix)[-1] + rest
    for index, (stage, op) in enumerate(_cwd_segments(_update_tokens(header))):
        # The first stage owns this heredoc. Any other redirection can replace
        # stdin or divert the original body away from the downstream shell.
        if any(('<' in t or '>' in t) and not (index == 0 and t == '<<') for t in stage):
            return False
        if index == 0 and '<<' in stage:
            at = stage.index('<<')
            stage = stage[:at] + stage[at + 2:]  # the heredoc operator and its delimiter, not argv
        words, _ = _redirect_targets(stage)
        words, _, _ = _strip_wrappers(words, os.getcwd())
        if not words:
            return False
        name = os.path.basename(words[0])
        if name in SHELLS and all(re.fullmatch(r'-[seuxv]+|--noprofile|--norc', a) for a in words[1:]):
            return True
        if name != 'cat' or len(words) != 1 or op not in {'|', '|&'}:
            return False
    return False


def _check_update_pipelines(source: str, cwd: str, depth: int = 0) -> Optional[str]:
    """Literal printer -> zero or more cat -> stdin shell, with normal wrappers.

    Never reinterpret a printer merely because some later unrelated command is
    a shell. No commands or custom helpers are executed during classification.
    """
    stages = _cwd_segments(_update_tokens(source))
    for i, (seg, op) in enumerate(stages):
        if op not in {'|', '|&'}:
            continue
        words, targets = _redirect_targets(seg)
        words, _, _ = _strip_wrappers(words, cwd)
        if targets or not words or os.path.basename(words[0]) not in {'printf', 'echo'}:
            continue
        for following, next_op in stages[i + 1:]:
            # A redirect can replace the pipe's stdin or divert a stage's output.
            if any(not isinstance(t, _Quoted) and ('<' in t or '>' in t) for t in following):
                break
            consumer, _ = _redirect_targets(following)
            consumer, _, _ = _strip_wrappers(consumer, cwd)
            if not consumer:
                break
            name = os.path.basename(consumer[0])
            if name in SHELLS and all(re.fullmatch(r'-[seuxv]+|--noprofile|--norc', a)
                                      for a in consumer[1:]):
                script = _update_printed_script(words)
                if script is not None:
                    if depth > 20:
                        return 'update inspection exceeds safe analysis depth'
                    if why := _check_update(script, cwd, depth=depth + 1):
                        return why
                break
            if name != 'cat' or len(consumer) != 1 or next_op not in {'|', '|&'}:
                break
    return None


def _check_update(source: str, cwd: str, approved: bool = False, depth: int = 0,
                  *, _prepared: bool = False) -> Optional[str]:
    """Inspect command positions, not arbitrary strings mentioning an update.
    Explicit approval is scoped to one command and its nested shell/SSH payload."""
    if depth > 20:
        return "update inspection exceeds safe analysis depth"
    for seg in _segments(_update_tokens(source if _prepared else _update_source(source))):
        words, _ = _redirect_targets(seg)
        while words and words[0] in {"{", "!", "then", "do", "else", "elif", "if", "while", "until"}:
            words = words[1:]
        words, _, assignments = _strip_wrappers(words, cwd)
        if not words:
            continue
        allowed = False  # agent-inline strings are not authenticated user approval
        cmd, args = os.path.basename(words[0]), words[1:]
        if cmd == "hermes":
            cli = args
        elif re.fullmatch(r"python(?:\d+(?:\.\d+)*)?t?", cmd):
            cli = []
            for i, arg in enumerate(args):
                if arg == "-m" and args[i + 1:i + 2] == ["hermes_cli.main"]:
                    cli = args[i + 2:]
                    break
                if arg == "-mhermes_cli.main":
                    cli = args[i + 1:]
                    break
        else:
            cli = []
        while cli and (cli[0] in {"-p", "--profile"} or cli[0].startswith("--profile=")):
            cli = cli[1:] if cli[0].startswith("--profile=") else cli[2:]
        if cli and cli[0] == "update" and not allowed and not UPDATE_READ_ONLY.intersection(cli[1:]):
            return "unfenced hermes update"
        script = None
        if cmd == "ssh":
            script = _ssh_script(args)
        elif cmd in SHELLS:
            script = _shell_c_script(args)
        elif cmd == "eval":
            script = " ".join(args)
        if cmd in SHELLS | {"ssh"} and "<<<" in args:
            i = args.index("<<<")
            script = args[i + 1] if i + 1 < len(args) else script
        if script and (why := _check_update(script, cwd, allowed, depth + 1)):
            return why
    if _prepared:
        return _check_update_pipelines(source, cwd, depth)
    # Preserve the original decision above as a refusal floor. Add executable
    # stdin provenance without scanning the shared parser's inert data bodies.
    executable = _update_split_heredocs(source)
    if executable == _update_source(source):
        return _check_update_pipelines(executable, cwd, depth)
    return _check_update(executable, cwd, depth=depth, _prepared=True)


