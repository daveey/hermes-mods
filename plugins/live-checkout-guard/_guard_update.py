"""Fenced core-update detection, including heredocs and pipelines.

Loaded by guard.py into its compatibility namespace; see that facade.
"""

def _update_split_heredocs(text: str, _level: int = 0) -> str:
    """Only command text plus positive stdin-shell bodies for the additive updater rule.

    Keep the shared checkout-write parser above byte-identical to its peers: it
    intentionally promotes unknown readers and later-executed data conservatively.
    This local projection uses the same quote/comment/delimiter lexing, but retains
    bodies only for `_update_hd_feeds_shell` and unquoted body substitutions. No
    written/assigned data replay or arbitrary-reader inference is added here.
    """
    if "<<" not in text and "#" not in text:
        return text
    out, pending, stack = [], [], []
    n, i, line_start = len(text), 0, 0

    def take_bodies(i: int) -> int:
        for delim, strip_tabs, quoted, op_start, nl in pending:
            lines = []
            while i < n:
                e = text.find("\n", i)
                e = n if e < 0 else e
                line = text[i:e]
                i = min(e + 1, n)
                if strip_tabs:
                    line = line.lstrip("\t")
                if line.rstrip("\r") == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            if _update_hd_feeds_shell(text[line_start:op_start], text[op_start:nl]):
                runs = [body]
            else:
                runs = [] if quoted else _hd_substitutions(body)
            for run in runs:
                out.append((_update_split_heredocs(run, _level + 1) if _level < 16 else run) + "\n")
        pending.clear()
        return i

    while i < n:
        c = text[i]
        top = stack[-1] if stack else ""
        if top == '"':
            if c == "\\":
                out.append(text[i:i + 2])
                i += 2
                continue
            if c == '"':
                stack.pop()
            elif text.startswith("$((", i):
                j = _hd_arith_end(text, i + 1)
                out.append(text[i:j])
                i = j
                continue
            elif text.startswith("$(", i):
                stack.append(0)
                out.append("$(")
                i += 2
                continue
            elif c == "`":
                stack.append("`")
            out.append(c)
            i += 1
            continue
        if c == "\\":
            out.append(text[i:i + 2])
            i += 2
        elif c == "'" or text.startswith("$'", i):
            j = i + 1 + (c == "$")
            while j < n and text[j] != "'":
                j += 2 if c == "$" and text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif c == '"':
            stack.append('"')
            out.append(c)
            i += 1
        elif c == "`" and top == "`":
            stack.pop()
            out.append(c)
            i += 1
        elif c == "`":
            stack.append("`")
            out.append(c)
            i += 1
        elif isinstance(top, int) and c in "()":
            if c == ")" and top == 0:
                stack.pop()
            else:
                stack[-1] += 1 if c == "(" else -1
            out.append(c)
            i += 1
        elif text.startswith("$((", i) or (text.startswith("((", i) and _hd_word_start(text, i)):
            j = _hd_arith_end(text, i + (c == "$"))
            out.append(text[i:j])
            i = j
        elif text.startswith("$(", i) or (c in "<>" and text.startswith("(", i + 1)):
            stack.append(0)
            out.append(text[i:i + 2])
            i += 2
        elif text.startswith("${", i):
            j, depth = i + 2, 1
            while j < n and depth:
                if text[j] == "\\":
                    j += 1
                elif text[j] in "{}":
                    depth += 1 if text[j] == "{" else -1
                j += 1
            out.append(text[i:j])
            i = j
        elif c == "#" and _hd_word_start(text, i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("<<", i) and not text.startswith("<<<", i) and (i == 0 or text[i - 1] != "<"):
            k = i + 2
            strip_tabs = text.startswith("-", k)
            k += strip_tabs
            while k < n and text[k] in " \t":
                k += 1
            word, quoted, w = [], False, k
            while w < n and text[w] not in _HD_WORD_BREAK:
                if text[w] in "'\"":
                    e = text.find(text[w], w + 1)
                    e = n if e < 0 else e
                    word.append(text[w + 1:e])
                    quoted, w = True, e + 1
                elif text[w] == "\\":
                    word.append(text[w + 1:w + 2])
                    quoted, w = True, w + 2
                else:
                    word.append(text[w])
                    w += 1
            if w == k:
                out.append("<<")
                i += 2
                continue
            nl = text.find("\n", w)
            pending.append(("".join(word), strip_tabs, quoted, i, n if nl < 0 else nl))
            out.append(text[i:w])
            i = w
        elif c == "\n":
            out.append(c)
            i += 1
            if pending:
                i = take_bodies(i)
            line_start = i
        else:
            out.append(c)
            i += 1
    return "".join(out)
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
