"""Shell quoting, tokenization, segments and redirect targets.

Loaded by guard.py into its compatibility namespace; see that facade.
"""

class _Unclosed(Exception):
    pass


def _expose_substitutions(text: str) -> str:
    """`text` with each command substitution moved out of its double quotes, and backticks spelled `$(...)`.

    Bash runs `"$(cmd)"` and "`cmd`" exactly like the unquoted forms, but shlex keeps a double-quoted string as one
    word, so `out="$(rm -f x 2>&1)"` hid the rm that `out=$(rm -f x 2>&1)` shows. `echo "a $(cmd) b"` becomes
    `echo "a "$(cmd)" b"` (`"$(cmd)"` becomes `$(cmd)`): the substitution is lexed as code, the text around it stays
    quoted data. Quotes inside a substitution start fresh, as in bash (plugins/coach/agent_rules.py `_mask_quoted`).
    Single quotes, `$'...'`, escaped `\\$(`/`` \\` ``, `$((...))` arithmetic and `#` comments are copied unchanged.
    Text whose quotes or substitutions do not close comes back unchanged."""
    n = len(text)

    def comment_at(i: int) -> bool:
        return text[i] == "#" and (i == 0 or text[i - 1] in " \t\n;&|()")

    def arithmetic(i: int) -> int:  # `$((...))` starting at i: index just past it
        depth, j = 0, i + 1
        while j < n:
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        raise _Unclosed

    def single(i: int, ansi: bool) -> int:  # quote opening at i: index just past its close
        j = i + 1
        while j < n:
            if ansi and text[j] == "\\":
                j += 2
                continue
            if text[j] == "'":
                return j + 1
            j += 1
        raise _Unclosed

    def code(i: int, stop: str, level: int) -> tuple:
        if level > 32:
            raise _Unclosed
        out, depth = [], 0
        while i < n:
            c = text[i]
            if c == "\\":
                out.append(text[i:i + 2])
                i += 2
            elif stop == "`" and c == "`":
                return "".join(out), i + 1
            elif comment_at(i):
                j = text.find("\n", i)
                j = n if j < 0 else j
                out.append(text[i:j])
                i = j
            elif c == "'" or text.startswith("$'", i):
                j = single(i + (c == "$"), c == "$")
                out.append(text[i:j])
                i = j
            elif c == '"':
                s, i = dquote(i + 1, level)
                out.append(s)
            elif text.startswith("$((", i):
                j = arithmetic(i + 1)
                out.append(text[i:j])
                i = j
            elif text.startswith("$(", i):
                s, i = code(i + 2, ")", level + 1)
                out.append("$(" + s + ")")
            elif c == "`":
                s, i = code(i + 1, "`", level + 1)
                out.append("$(" + s + ")")
            else:
                if stop == ")" and c == "(":
                    depth += 1
                elif stop == ")" and c == ")":
                    if depth == 0:
                        return "".join(out), i + 1
                    depth -= 1
                out.append(c)
                i += 1
        if stop:
            raise _Unclosed
        return "".join(out), n

    def dquote(i: int, level: int) -> tuple:  # body of a "..." opened just before i
        parts, data = [], []
        while i < n:
            c = text[i]
            if c == "\\":
                data.append(text[i:i + 2])
                i += 2
            elif c == '"':
                if not parts:
                    return '"' + "".join(data) + '"', i + 1
                if data:
                    parts.append('"' + "".join(data) + '"')
                return "".join(parts), i + 1
            elif text.startswith("$((", i):
                j = arithmetic(i + 1)
                data.append(text[i:j])
                i = j
            elif text.startswith("$(", i) or c == "`":
                if data:
                    parts.append('"' + "".join(data) + '"')
                    data = []
                s, i = code(i + 2, ")", level + 1) if c == "$" else code(i + 1, "`", level + 1)
                parts.append("$(" + s + ")")
            else:
                data.append(c)
                i += 1
        raise _Unclosed

    if "$(" not in text and "`" not in text:
        return text
    try:
        return code(0, "", 0)[0]
    except (_Unclosed, RecursionError):
        return text


_FD_PREFIX = re.compile(r"\d+(?=[<>])")


def _drop_fd_prefixes(cmd: str) -> str:
    """Remove the file-descriptor number of each unquoted redirect (`2>x`, `2>>x`, `2>&1`, `1>|x`, `0<x`).

    shlex with punctuation_chars splits `2>/dev/null` into `2`, `>`, `/dev/null` and drops whitespace, so the
    `2` would read as an operand (`rm -r "$X" 2>/dev/null` was refused as "rm on 2"). Only a digit run that
    starts a word and directly touches `<`/`>` is an fd; a spaced `2 > x` keeps `2` as an operand, as in bash."""
    out, quote, i, n = [], "", 0, len(cmd)
    while i < n:
        c = cmd[i]
        if quote:
            out.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(cmd[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            quote = c
        elif c.isdigit() and (i == 0 or cmd[i - 1].isspace() or cmd[i - 1] in ";&|()"):
            m = _FD_PREFIX.match(cmd, i)
            if m:
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


_QUOTE_MASK = {"<": "\ue03c", ">": "\ue03e"}
_QUOTE_UNMASK = str.maketrans({v: k for k, v in _QUOTE_MASK.items()})


class _Quoted(str):
    """A word whose `<`/`>` were quoted or escaped (`'>>'`, `"2>x"`, `\\>`): an argument, never a redirect."""


def _mask_quoted_redirects(cmd: str) -> str:
    """Mark each quoted or backslash-escaped `<`/`>` so it survives shlex as data.

    shlex drops the quotes, so `grep -c '>' README.md` lexes exactly like `grep -c > README.md` and README.md
    read as a redirect target. Returns `cmd` unchanged when its quotes do not balance (shlex then fails and the
    caller's fallback judges the raw text, as before)."""
    out, quote, i, n = [], "", 0, len(cmd)
    while i < n:
        c = cmd[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(c + _QUOTE_MASK.get(cmd[i + 1], cmd[i + 1]))
                i += 2
                continue
            if c == quote:
                quote = ""
                out.append(c)
            else:
                out.append(_QUOTE_MASK.get(c, c))
        elif c == "\\" and i + 1 < n:
            out.append(_QUOTE_MASK.get(cmd[i + 1]) or cmd[i:i + 2])
            i += 2
            continue
        else:
            if c in "'\"":
                quote = c
            out.append(c)
        i += 1
    return cmd if quote else "".join(out)


def _unmask_quoted(toks: list[str]) -> list[str]:
    return [_Quoted(t.translate(_QUOTE_UNMASK)) if any(m in t for m in _QUOTE_MASK.values()) else t for t in toks]
def _lex(cmd: str) -> list[str]:
    cmd = _expose_substitutions(cmd)  # `out="$(rm x)"` runs rm like `out=$(rm x)`
    cmd = _drop_fd_prefixes(re.sub(r"\n", " ; ", cmd))
    lex = shlex.shlex(_mask_quoted_redirects(cmd), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return _unmask_quoted(list(lex))


def _tokens(cmd: str) -> list[str]:
    """Tokens of the commands in `cmd`, `;` between lines. Comments are dropped and heredoc bodies are split off
    first (`_split_heredocs`), so an apostrophe in either (`it's`) no longer hides the commands after it, and the
    substitutions of an unquoted-delimiter body are scanned as commands. Each body is then scanned as commands
    too (documented over-approximation), on its own so its quotes cannot reach the real commands. A line whose
    quotes never close is dropped, never the whole command (`_lexable`)."""
    code, bodies = _split_heredocs(cmd.replace("\r", ""), remote_heredocs=True)
    dropped: list[str] = []
    toks = _lex(_lexable(code, _lex, dropped))
    for line in dropped:  # a line whose quotes never close: judged by its whitespace words, as before
        toks += [";"] + line.split()
    for body, _quoted in bodies:
        toks += [";"] + _lex(_lexable(body, _lex))
    return toks


def _segments(toks: list[str]) -> list[list[str]]:
    out, cur = [], []
    for t in toks:
        if t in SEPARATORS or set(t) <= set(";&|()") and t:
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def _redirect_targets(seg: list[str]) -> tuple[list[str], list[str]]:
    """Split a segment into (words, redirect targets that are written). A quoted `'>'` is a word (`_Quoted`)."""
    words, targets, i = [], [], 0
    while i < len(seg):
        t = seg[i]
        m = None if isinstance(t, _Quoted) else re.match(r"^(\d*)(&>>?|>&|>\||>>?)(.*)$", t)
        if m and not t.startswith("<"):
            op, rest = m.group(2), m.group(3)
            if not rest and i + 1 < len(seg):
                rest = seg[i + 1]
                i += 1
            if op == ">&" and (rest.isdigit() or rest == "-"):
                pass
            elif rest:
                targets.append(rest)
        elif not isinstance(t, _Quoted) and re.match(r"^\d*<", t) and not t.startswith("<<"):
            if re.fullmatch(r"\d*<&?", t):
                i += 1  # input redirect target (read only) or input-dup fd (`2<&1`, `<&-`): not an operand
        else:
            words.append(t)
        i += 1
    return words, targets
