"""Decide whether a shell command or Python snippet would damage a live Hermes SQLite database.

A live database is a ``*.db`` file (or its ``-wal`` / ``-shm`` / ``-journal`` sidecar) under the Hermes
home (``~/.hermes``, ``$HERMES_HOME``), outside scratch, cache, archive and backup paths. Blocked:

- ``rm`` / ``unlink`` / ``shred`` / ``truncate`` / ``mv`` of a live file, or a live file as the target of
  ``cp`` / ``install`` / ``rsync`` / ``ln`` / ``dd of=`` / a ``>`` redirect. Deleting the ``-wal`` or
  ``-shm`` of a database that another process has open, or swapping the main file under it, splits the
  writers onto different WAL views, and the next checkpoint corrupts the b-trees.
- ``sqlite3`` maintenance against a live file (``REINDEX``, ``VACUUM``, checkpoint / journal-mode pragmas,
  ``.restore``); ``sqlite3`` writes (DML/DDL) into a live Kanban board (``kanban.db``) at any time, with the
  refusal naming the ``hermes kanban`` verb that makes the change; and ``sqlite3`` writes into any other live
  file that was quarantined as corrupt in the last few hours (a ``<db>.corrupt.*.bak`` sibling). Reads,
  ``-readonly`` and ``mode=ro``/``immutable=1`` URIs pass.
- Opening a live database at all (reads included) with a ``sqlite3`` CLI or a ``python -c`` / ``python -m sqlite3``
  whose SQLite has the WAL-reset bug (3.7.0-3.51.2, https://sqlite.org/wal.html#walresetbug). Hermes holds these
  files with SQLite 3.53.1; Ubuntu 24.04's ``/usr/bin/sqlite3`` and ``python3`` are 3.45.1, macOS's are 3.51.0. Only root-owned system
  binaries are ever run to ask their version; anything else is unknown and not blocked. A ``sqlite3`` CLI that an
  ``ssh`` command runs on another host (directly, via ``bash -c``/``-lc`` or a shell reading a heredoc) against a live
  Hermes database there (``~/.hermes/...``, ``$HOME/.hermes/...``, ``/home/<user>/.hermes/...``, ``$HERMES_HOME/...``)
  is refused too: the remote build cannot be probed, so it is assumed affected.
  The refusal names ``~/.hermes/bin/hermes-core-python -m sqlite3`` (managed SQLite), which the write and
  maintenance rules above still judge like ``sqlite3``.
- ``rm`` / ``mv`` / ``truncate`` of a live database's ``<db>.corrupt.*.bak`` quarantine: deleting it once
  switched the raw-write block off and destroyed the evidence a recovery reads (self-heal agent-6eb3a51e94).

A damaged Kanban board is rebuilt with ``hermes kanban [--board <slug>] recover``: it holds the board's
recovery lock, installs in place through the SQLite backup API (no rename under open WAL connections) and
writes a loss report. The refusal names that command and, while a recovery runs, its holder (pid, session,
card from ``<db>.recover.pid``). Other databases' recovered copies go in through ``swap_db.py`` next to this
file (same lock; it refuses Kanban boards unless an operator passes ``--allow-kanban``). Every refusal is
appended to ``<home>/logs/sqlite-live-guard.log`` (JSON lines; ``HERMES_SQLITE_GUARD_LOG`` overrides).
"""

from __future__ import annotations

import ast
import contextvars
import json
import os
import stat
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Iterable, Optional

HELPER = Path(__file__).resolve().parent / "swap_db.py"
HELPER_DISPLAY = str(HELPER).replace(str(Path.home()), "~")

DISABLE_ENV = "HERMES_SQLITE_GUARD"  # "off" disables (an operator-approved, single-owner recovery only)
LOG_ENV = "HERMES_SQLITE_GUARD_LOG"

_LIVE_NAME = re.compile(r"\.db(?:-wal|-shm|-journal)?$")
# Paths under the Hermes home that never hold a live database.
_NOT_LIVE_PARTS = ("/cache/", "/archive/", "/backups/", "/.hermes-sync-trash/", "/tmp/", "kanban-recovery")
_BOARDS_CHILD = re.compile(r"/kanban/boards/([^/]+)/")
_BOARD_SLUG = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,63}$")  # core kanban_db._BOARD_SLUG_RE
_NOT_LIVE_MARKERS = (".bak", ".corrupt.", ".pre-", ".recovered", ".new", ".orig", ".snapshot")
_HOME_PREFIX = re.compile(
    r"^(?:~|\$\{?HOME\}?|/home/[^/]+|/Users/[^/]+|/root)/\.hermes(?:/|$)|^\$\{?HERMES_HOME\}?(?:/|$)")
_SEPARATORS = {";", "&&", "||", "|", "&", "\n", "(", ")", "|&"}
_WRAPPERS = {"sudo", "env", "command", "nice", "nohup", "exec", "time", "ionice", "stdbuf"}
_SQL_MAINT = re.compile(
    r"^\s*(?:reindex|vacuum|attach)\b"
    r"|^\s*pragma\s+(?:\w+\.)?(?:journal_mode\s*=|wal_checkpoint\b|writable_schema\s*=|page_size\s*=|auto_vacuum\s*=|"
    r"incremental_vacuum\b|schema_version\s*=)"
    r"|^\s*\.(?:restore|clone)\b",
    re.IGNORECASE,
)
_SQL_DML = re.compile(r"^\s*(?:insert|update|delete|replace|upsert|drop|create|alter|begin|with)\b", re.IGNORECASE)
QUARANTINE_WINDOW_S = 2 * 3600

# ---- SQLite build of the program that would open a live database
WAL_RESET_MARK = "has the WAL-reset bug"
MANAGED_SQLITE_CLI = "~/.hermes/bin/hermes-core-python -m sqlite3"
_PROBE_TIMEOUT_S = 5
_VERSION_CACHE: dict = {}


def wal_reset_vulnerable(info) -> bool:
    """Core's rule (hermes_cli.sqlite_runtime): 3.7.0..3.51.2, except the 3.50.7+ and 3.44.6+ backports."""
    info = (tuple(int(x) for x in info) + (0, 0, 0))[:3]
    return not (info < (3, 7, 0) or info >= (3, 51, 3) or (3, 50, 7) <= info < (3, 51, 0)
                or (3, 44, 6) <= info < (3, 45, 0))


# Only programs installed by the OS or a system package manager are ever run to ask their SQLite version: never a
# path the agent wrote, never with the gateway's environment (it carries provider secrets the terminal strips).
_TRUSTED_DIRS = ("/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin", "/opt/homebrew/Cellar",
                 "/Library/Developer/CommandLineTools", "/Applications/Xcode.app", "/usr/lib", "/usr/libexec")
_SYSTEM_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def _resolve(word: str) -> Optional[str]:
    """Absolute path of the program ``word`` names, or None. A relative path depends on the command's working
    directory, which this hook does not know: unresolved. A bare name is looked up on the system directories the
    terminal tool always carries (core's _SANE_PATH), not on this process's PATH."""
    if "/" in word:
        path = _expand(word)
        return path if path.startswith("/") and os.path.isfile(path) else None
    return shutil.which(word, path=_SYSTEM_PATH)


def _trusted(path: str) -> bool:
    """Root-owned, not writable by group/others, in a system directory: safe to run with an empty environment."""
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except OSError:
        return False
    return (st.st_uid == 0 and not (st.st_mode & 0o022) and real.startswith(tuple(d + "/" for d in _TRUSTED_DIRS))
            and os.access(real, os.X_OK))


def program_sqlite_version(word: str, kind: str) -> Optional[tuple]:
    """(major, minor, patch) of the SQLite that program ``word`` (``kind`` "cli" or "python") uses, or None when it is
    unknown: not resolvable, not a trusted system binary (it is never run then), or it did not answer in time. Asked
    once per binary file and process (a timeout is not remembered)."""
    path = _resolve(word)
    if not path or not _trusted(path):
        return None
    path = os.path.realpath(path)  # run exactly the file that was judged, not a symlink that may be swapped
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.realpath(path), st.st_mtime_ns, st.st_size, kind)
    if key in _VERSION_CACHE:
        return _VERSION_CACHE[key]
    argv = [path, "--version"] if kind == "cli" else [path, "-I", "-c", "import sqlite3; print(sqlite3.sqlite_version)"]
    env = {"PATH": _SYSTEM_PATH, "LC_ALL": "C", "HOME": "/nonexistent"}
    if os.environ.get("DEVELOPER_DIR"):
        env["DEVELOPER_DIR"] = os.environ["DEVELOPER_DIR"]  # macOS /usr/bin stubs pick Xcode by it
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                text=True, cwd="/", env=env, start_new_session=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            pass
        proc.communicate()
        return None  # not cached: a slow host must not switch the check off for this binary
    m = re.match(r"\s*(\d+)\.(\d+)(?:\.(\d+))?", out or "")
    version = tuple(int(g or 0) for g in m.groups()) if m else None
    _VERSION_CACHE[key] = version
    return version


def _unsafe_program(word: str, kind: str, db: str) -> Optional[str]:
    if os.path.basename(word) == "hermes-core-python":
        return None
    version = program_sqlite_version(word, kind)
    if version is None or not wal_reset_vulnerable(version):
        return None
    return (f"`{word}` uses SQLite {'.'.join(map(str, version))}, which {WAL_RESET_MARK} (3.7.0-3.51.2); it must not "
            f"open live database {db}, which Hermes holds open with its managed SQLite (3.51.3 or later). Use "
            f"`{MANAGED_SQLITE_CLI} {db} \"<sql>\"`")


def _statements(text: str) -> Iterable[str]:
    for stmt in re.split(r"[;\n]", text or ""):
        yield re.sub(r"^\s*(?:--[^\n]*|/\*.*?\*/)\s*", "", stmt, flags=re.S)


def _sql_kind(text: str) -> Optional[str]:
    """``"maintenance"`` (REINDEX, VACUUM, checkpoint/journal pragmas), ``"write"`` (DML/DDL) or ``None``.
    Only a statement's leading verb counts: ``replace(`` or ``like '%delete%'`` inside a SELECT do not."""
    kind = None
    for stmt in _statements(text):
        if _SQL_MAINT.search(stmt):
            return "maintenance"
        if _SQL_DML.search(stmt):
            kind = "write"
    return kind


def recently_quarantined(db: str) -> Optional[str]:
    """Name of a ``<db>.corrupt.*.bak`` quarantine younger than the window, if any (the board was judged
    corrupt recently, so raw writes into it are a repair attempt on a damaged file)."""
    path = Path(_expand(db[5:].split("?", 1)[0] if db.startswith("file:") else db))
    try:
        now = time.time()
        for bak in path.parent.glob(path.name + ".corrupt.*.bak"):
            if now - bak.stat().st_mtime < QUARANTINE_WINDOW_S:
                return bak.name
    except OSError:
        return None
    return None


def _home() -> str:
    return os.path.realpath(os.environ.get("HERMES_HOME") or os.path.join(os.path.expanduser("~"), ".hermes"))


def _expand(path: str) -> str:
    """Expand the home spellings an agent uses (``~``, ``$HOME``, ``${HOME}``, ``$HERMES_HOME``)."""
    path = re.sub(r"^\$\{?HERMES_HOME\}?", _home(), path)
    path = re.sub(r"^\$\{?HOME\}?", os.path.expanduser("~"), path)
    return os.path.expanduser(path)


def _under_home(path: str) -> bool:
    if _HOME_PREFIX.match(path):
        return True
    if path.startswith("/"):
        home = _home()
        return path == home or path.startswith(home.rstrip("/") + "/")
    return False


def _normalized_path(path: str, in_home: bool | str | tuple = False, resolve_local: bool = True) -> str:
    """Normalize before exclusions; only local paths may consult this host's symlinks."""
    path = _expand(path)
    if in_home and not path.startswith(("/", "~", "$")):
        path = os.path.join(in_home if isinstance(in_home, str) else _home(), path)
    if resolve_local and path.startswith("/"):
        return os.path.realpath(path)
    return os.path.normpath(path)


def is_live(path: str, in_home: bool | str | tuple = False, resolve_local: bool = True) -> bool:
    """True for live Hermes files; context is True (home), a known cwd, or False (unknown)."""
    if isinstance(in_home, tuple):
        return any(is_live(path, context, resolve_local) for context in in_home)
    if not path or path.startswith("-"):
        return False
    if path.startswith("file:"):
        path = path[5:].split("?", 1)[0]
    if in_home is _UNRESOLVED_CWD and not _expand(path).startswith("/"):
        return True  # any relative name can be a pre-existing alias to a live file
    path = _normalized_path(path, in_home, resolve_local)
    base = path.rsplit("/", 1)[-1]
    if not _LIVE_NAME.search(base) or any(m in base for m in _NOT_LIVE_MARKERS):
        return False
    rooted = _under_home(path) or (in_home and not path.startswith(("/", "~", "$")))
    if not rooted:
        return False
    # Judge scratch/backup locations only below the Hermes home (the home itself may sit under /tmp in tests).
    full = _expand(path)
    home = _home().rstrip("/") + "/"
    rel = "/" + (full[len(home):] if full.startswith(home) else _HOME_PREFIX.sub("", path))
    if any(part in rel for part in _NOT_LIVE_PARTS):
        return False
    # Only a board-slug folder under kanban/boards/ holds a board (core's ``named_board_db_files``); ``_archived/``
    # and other non-slug folders hold archived copies or strays no Hermes process opens.
    board = _BOARDS_CHILD.search(rel)
    return not (board and not _BOARD_SLUG.match(board.group(1)))


def protects_directory(path: str, in_home: bool | str | tuple = False, resolve_local: bool = True) -> bool:
    """Protect home ancestors and potentially live subtrees without enumerating databases.

    Conservative for empty live subdirectories; cache/archive/backup exclusions still apply.
    Remote callers use lexical normalization only, never this host's filesystem.
    """
    if isinstance(in_home, tuple):
        return any(protects_directory(path, context, resolve_local) for context in in_home)
    if not path or path.startswith("-"):
        return False
    if in_home is _UNRESOLVED_CWD and not _expand(path).startswith("/"):
        return True
    full = _normalized_path(path, in_home, resolve_local).rstrip("/") or "/"
    home = _home().rstrip("/")
    # A database/backup-shaped operand is a file, not a subtree. Existing local
    # directories still count even when named like a database or backup.
    if not path.endswith("/") and re.search(r"\.db(?:[.-]|$)", full.rsplit("/", 1)[-1]) and not (
            resolve_local and os.path.isdir(full)):
        return False
    if full == home or home.startswith(full.rstrip("/") + "/"):
        return True
    if _under_home(full):
        return is_live(full.rstrip("/") + "/__guard__.db", resolve_local=resolve_local)
    return False


def destructive_directory(word: str, args: list[str]) -> bool:
    return word == "mv" or (word == "rm" and any(
        a == "--recursive" or (a.startswith("-") and not a.startswith("--") and set(a[1:]) & {"r", "R"})
        for a in args[:args.index("--") if "--" in args else len(args)]))


def move_sources(args: list[str], ops: list[str]) -> list[str]:
    """GNU target-directory options put every non-option operand in the source set."""
    for i, arg in enumerate(args):
        if arg == "--":
            break
        short = re.fullmatch(r"-[finuvTZb]*t(.*)", arg)
        option, equals, _ = arg.partition("=")
        target_option = option.startswith("--t") and "--target-directory".startswith(option)
        if ((target_option and not equals) or (short and not short.group(1))) and i + 1 < len(args):
            sources = list(ops)
            if args[i + 1] in sources:
                sources.remove(args[i + 1])
            return sources
        if (target_option and equals) or (short and short.group(1)):
            return ops
    return ops[:-1]


# Directories whose entries name per-process or device state: `/proc/self/cwd`, `/proc/thread-self/root`,
# `/proc/<pid>/cwd`, `/dev/fd/N`, `/sys/...`. A symlink into one resolves differently in the guard's process
# than in the shell that will run the command.
_PROCESS_RELATIVE_ROOTS = ("/proc", "/sys", "/dev")
_START_CWD: contextvars.ContextVar = contextvars.ContextVar("sqlite_live_guard_start_cwd", default=None)
_MAX_CD_LINKS = 40
# Distinct from legacy False (no supplied cwd): no finite set bounds this directory.
_UNRESOLVED_CWD = object()


def _in_process_root(path: str) -> bool:
    return any(path == r or path.startswith(r + "/") for r in _PROCESS_RELATIVE_ROOTS)


def _process_relative_walk(path: str):
    """Walk the absolute ``path`` component by component (following every symlink, ``..`` applied physically).

    Returns None when the walk stays out of /proc, /sys and /dev. Otherwise returns the components still to walk,
    starting at the process root it entered (``["proc", "self", "cwd", "sub"]``), or ``[]`` when the walk needs
    more than 40 symlink hops or cannot be read."""
    pending = [c for c in path.split("/") if c]
    cur, hops = "/", 0
    try:
        while pending:
            comp = pending.pop(0)
            if comp == ".":
                continue
            if comp == "..":
                cur = os.path.dirname(cur)
                continue
            nxt = os.path.join(cur, comp)
            if _in_process_root(nxt):
                return [c for c in nxt.split("/") if c] + pending
            try:
                mode = os.lstat(nxt).st_mode
            except FileNotFoundError:
                mode = 0
            if stat.S_ISLNK(mode):
                hops += 1
                if hops > _MAX_CD_LINKS:
                    return []
                target = os.readlink(nxt)
                pending = [c for c in target.split("/") if c] + pending
                if target.startswith("/"):
                    cur = "/"
                continue
            cur = nxt
    except (OSError, ValueError):
        return []
    return None


def process_relative_path(path: str) -> bool:
    """True when walking the absolute ``path`` component by component (following every symlink, ``..`` applied
    physically) passes through /proc, /sys or /dev, needs more than 40 symlink hops, or cannot be read.

    Such a directory is not one the guard can name independently of its own process: `/proc/self/cwd` is the
    guard's cwd here and the shell's start directory there. Checked before resolution, because realpath
    would already have replaced the procfs link with the guard's own directory."""
    return _process_relative_walk(path) is not None


def _proc_link_suffix(parts: list):
    """For components ``proc/<pid>[/task/<tid>]/(cwd|root)/<rest...>`` (``.``/``..`` before the link applied
    lexically, as bash's logical ``cd`` does), return ``(link, rest)``; otherwise None. ``rest`` stays raw so its
    ``..`` is resolved physically (realpath) against the real directory."""
    stack = []
    for i, c in enumerate(parts):
        if c in ("", "."):
            continue
        if c == "..":
            if stack:
                stack.pop()
            continue
        stack.append(c)
        if stack[0] == "proc" and c in ("cwd", "root") and (
                len(stack) == 3 or (len(stack) == 5 and stack[2] == "task")):
            return c, parts[i + 1:]
    return None


_MAX_CD_DEPTH = 4


def directory_context(target, context, resolve_local=True, _depth=0):
    """Directory(ies) a `cd target` can land in.

    Unknown-cwd predicate: the target (joined to each current context when relative) enters /proc, /sys or /dev
    lexically, or (local paths) its physical walk does, needs more than 40 symlink hops, or cannot be read. Then the
    result includes an explicit unresolved sentinel, which makes every relative destination potentially live.
    Relative cd and shell context merges preserve it; it is never replaced by a finite candidate set.
    It also keeps every prior directory and adds the directory the check started in and the Hermes home; when the
    target is, or links to, ``/proc/<pid>[/task/<tid>]/cwd/<rest>`` it also adds ``<rest>`` joined to each of those
    directories, and for ``.../root/<rest>`` it adds ``/<rest>``. A relative live-DB name below any of them is
    judged live."""
    contexts = context if isinstance(context, tuple) else (context,)
    start = _START_CWD.get() or False
    out = []
    for c in contexts:
        raw = _expand(target)
        if c is _UNRESOLVED_CWD and not raw.startswith("/"):
            out.append(_UNRESOLVED_CWD)
            continue
        if c and not raw.startswith(("/", "~", "$")):
            raw = os.path.join(c if isinstance(c, str) else _home(), raw)
        walked = _process_relative_walk(raw) if resolve_local and raw.startswith("/") else None
        if not raw.startswith("/") or (not _in_process_root(os.path.normpath(raw)) and walked is None):
            out.append(_normalized_path(target, c, resolve_local))
            continue
        bases = [*contexts, True, start]
        out += [*bases, _UNRESOLVED_CWD]
        if _depth >= _MAX_CD_DEPTH:
            continue
        for parts in ([p for p in raw.split("/") if p], walked or []):
            hit = _proc_link_suffix(parts)
            if not hit:
                continue
            link, rest = hit
            roots = ["/"] if link == "root" else [b if isinstance(b, str) else _home() for b in bases if b]
            for r in roots:
                cand = os.path.join(r, *rest) if rest else r
                out.append(directory_context(cand, False, resolve_local, _depth + 1))
    return merge_directory_contexts(*out)


def merge_directory_contexts(*contexts):
    paths = tuple(dict.fromkeys(p for c in contexts for p in (c if isinstance(c, tuple) else (c,))))
    if len(paths) > 32:
        raise ValueError("too many possible working directories")
    return paths[0] if len(paths) == 1 else paths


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


def _drop_fd_prefixes(text: str) -> str:
    """`text` without the file-descriptor number of each unquoted redirect (`2>x`, `2>>x`, `2>&1`, `1>|x`, `0<x`).
    shlex drops whitespace, so this is decided on the raw text: only a digit run that starts a word and directly
    touches `<`/`>` is an fd; a spaced `2 > x` keeps `2` as an operand, as in bash."""
    out, quote, i, n = [], "", 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            quote = c
        elif c.isdigit() and (i == 0 or text[i - 1].isspace() or text[i - 1] in ";&|()"):
            m = _FD_PREFIX.match(text, i)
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


def _mask_quoted_redirects(text: str) -> str:
    """Mark each quoted or backslash-escaped `<`/`>` so it survives shlex as data: shlex drops the quotes, so
    `grep -c '>' f` would lex like `grep -c > f`. `text` comes back unchanged when its quotes do not balance."""
    out, quote, i, n = [], "", 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(c + _QUOTE_MASK.get(text[i + 1], text[i + 1]))
                i += 2
                continue
            if c == quote:
                quote = ""
                out.append(c)
            else:
                out.append(_QUOTE_MASK.get(c, c))
        elif c == "\\" and i + 1 < n:
            out.append(_QUOTE_MASK.get(text[i + 1]) or text[i:i + 2])
            i += 2
            continue
        else:
            if c in "'\"":
                quote = c
            out.append(c)
        i += 1
    return text if quote else "".join(out)


def _unmask_quoted(tokens: list) -> list:
    """Tokens lexed from `_mask_quoted_redirects` text, each word that held a quoted `<`/`>` as `_Quoted`."""
    return [_Quoted(t.translate(_QUOTE_UNMASK)) if any(m in t for m in _QUOTE_MASK.values()) else t for t in tokens]


# ---- heredoc bodies, comments, partial lexing ----------------------------------------------------------------
# Byte-identical in live-checkout-guard, mac-heavy-guard, busy-tree-guard, sqlite-live-guard, service-owner-guard,
# evidence-clobber-guard and coach/agent_rules.py (each plugin loads standalone). Change every copy together.

# Readers known to read a heredoc body only as data. A body is data only when every command that reads it is one
# of these; any other reader, or one this can't name (`su -`, `sudo -s`, `source /dev/stdin`, `"$SHELL"`, `eval`,
# `xargs sh`, `{ ...; }`), may run it as shell code, so the body stays code (fail closed).
_HD_DATA_READERS = frozenset({
    "cat", "tee", "grep", "egrep", "fgrep", "rg", "head", "tail", "wc", "sort", "uniq", "tr", "cut", "paste",
    "column", "fold", "fmt", "nl", "rev", "base64", "md5sum", "sha1sum", "sha256sum", "shasum", "xxd", "od",
    "diff", "cmp", "jq", "yq", "less", "more", "git", "gh", "patch", "pbcopy", "true", ":"})
_HD_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?\Z")
# Commands known to use a command substitution's output only as data (`git commit -m "$(cat <<'EOF' ...)"`,
# `x=$(cat <<EOF ...)`). Any other consumer (a shell, `eval`, `source`, `ssh`, `xargs`, `python -c`, ...) may run it.
_HD_DATA_CONSUMERS = frozenset({"git", "gh", "export", "local", "declare", "typeset", "readonly"})
_HD_WRAPPERS = frozenset({"sudo", "doas", "env", "nohup", "command", "exec", "time"})
_HD_ARG_OPTS = frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U", "--user", "--group"})
_HD_REDIRECT = re.compile(r"(?:\d+|&)?(?:<<<|<<-?|<>|>>|>\||>&|<&|&>>?|<|>)")
_HD_SEPARATOR = re.compile(r"\|\||&&|\|&?|;|\(|\)|(?<![<>])&(?!>)")
_HD_WORD_BREAK = " \t\r\n;&|()<>"


def _hd_word_start(text: str, i: int) -> bool:
    return i == 0 or text[i - 1] in _HD_WORD_BREAK


def _hd_arith_end(text: str, i: int) -> int:
    """Index just past the `((...))` whose first `(` is at i (the end of text when it never closes)."""
    depth, n = 0, len(text)
    while i < n:
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _hd_subst_end(text: str, i: int) -> int:
    """Index just past the `)` closing a `$(` whose body starts at i, by command rules (quotes are quotes)."""
    depth, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                return n
            i = j + 1
        elif c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 2
                elif text.startswith("$(", i):
                    i = _hd_subst_end(text, i + 2)
                else:
                    i += 1
            i += 1
        elif text.startswith("$(", i):
            i = _hd_subst_end(text, i + 2)
        elif c == "(":
            depth += 1
            i += 1
        elif c == ")":
            if depth == 0:
                return i + 1
            depth -= 1
            i += 1
        else:
            i += 1
    return n


def _hd_substitutions(body: str) -> list:
    """The command text of each `$(...)` and backtick substitution in an unquoted-delimiter heredoc body.

    Heredoc rules: `'` and `"` are literal characters (`it's $(rm x)` runs rm), `\\$`, `` \\` `` and `\\\\` are
    escapes, `$((...))` is arithmetic. Inside a substitution quotes start fresh, as in bash."""
    found, i, n = [], 0, len(body)
    while i < n:
        c = body[i]
        if c == "\\":
            i += 2
        elif body.startswith("$((", i):
            i = _hd_arith_end(body, i + 1)
        elif body.startswith("$(", i):
            j = _hd_subst_end(body, i + 2)
            found.append(body[i + 2:j - 1] if j <= n and body[j - 1:j] == ")" else body[i + 2:])
            i = j
        elif c == "`":
            j = i + 1
            while j < n and body[j] != "`":
                j += 2 if body[j] == "\\" else 1
            found.append(re.sub(r"\\([\\`$])", r"\1", body[i + 1:j]))
            i = j + 1
        else:
            i += 1
    return found


def _hd_data_reader(words: list, consumer: bool = False) -> bool:
    """True when the simple command `words` reads its stdin only as data: a `_HD_DATA_READERS` name or Python,
    also behind `sudo`/`env`/`exec`-style wrappers, or no command word at all (`> f <<EOF`). `sudo -s`/`-i` is
    a shell. With `consumer`: whether it uses a command substitution in its words only as data instead (one of
    `_HD_DATA_CONSUMERS`, or a bare assignment)."""
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        m = _HD_REDIRECT.match(w)
        if m:
            i += 2 if m.end() == len(w) else 1
            continue
        if re.match(r"[A-Za-z_]\w*\+?=", w):
            i += 1
            continue
        base = os.path.basename(w)
        if base in _HD_WRAPPERS:
            i += 1
            while i < n and words[i].startswith("-") and words[i] != "-":
                opt = words[i]
                if base in ("sudo", "doas") and (opt in ("--shell", "--login") or (
                        not opt.startswith("--") and set(opt[1:]) & {"s", "i"})):
                    return False
                i += 2 if opt in _HD_ARG_OPTS else 1
            continue
        if consumer:
            return base in _HD_DATA_CONSUMERS
        return base in _HD_DATA_READERS or bool(_HD_PYTHON.match(base))
    return True


def _hd_feeds_shell(prefix: str, rest: str) -> bool:
    """False only when a heredoc body is known to be read as data; True (its body may run as code) otherwise.
    `prefix` is the line before the `<<` operator, `rest` the line from it on. The body goes to the command that
    holds the operator and, through `|`/`|&`, to each later stage of that pipeline: every one must be a data
    reader (`_hd_data_reader`). So `su - <<EOF`, `sudo -s <<EOF`, `source /dev/stdin <<EOF`, `"$SHELL" <<EOF`
    and `cat <<EOF | sudo -s` are all code, and so is any reader this does not know (fail closed)."""
    import shlex

    def words(seg: str) -> list:
        try:
            return shlex.split(seg)
        except ValueError:
            return seg.split()

    stages, pos = [], 0
    for m in _HD_SEPARATOR.finditer(rest):
        stages.append(rest[pos:m.start()])
        pos = m.end()
        if m.group() not in ("|", "|&"):
            pos = -1
            break
    if pos >= 0:
        stages.append(rest[pos:])
    stages[0] = _HD_SEPARATOR.split(prefix)[-1] + stages[0]
    if re.search(r"[<>]\(", prefix + rest):  # a process substitution on the line (`tee >(bash)`) may run it
        return True
    return not all(_hd_data_reader(words(seg)) for seg in stages)


# ssh options that give a heredoc no local effect: flags, and value options whose value is only read.
_HD_SSH_FLAGS = frozenset("46AaCKkNnqTtvXxY")
_HD_SSH_VALUE_OPTS = frozenset("ilop")
_HD_SSH_CONFIG_KEYS = frozenset({
    "addressfamily", "batchmode", "checkhostip", "compression", "connectionattempts", "connecttimeout",
    "forwardagent", "hostkeyalias", "identitiesonly", "identityfile", "loglevel", "numberofpasswordprompts",
    "passwordauthentication", "port", "preferredauthentications", "pubkeyauthentication", "requesttty",
    "sendenv", "serveralivecountmax", "serveraliveinterval", "setenv", "stricthostkeychecking", "tcpkeepalive",
    "user"})
_HD_REMOTE_SHELLS = frozenset({"bash", "sh", "/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh"})


def _hd_fixed(tok: str):
    """The word a non-posix shlex token `tok` always becomes, or None when quoting does not prove it: unquoted
    characters bash never expands, splits or globs (a leading `~` is one word), '...' text, "..." without $ ` \\."""
    out, i = [], 0
    while i < len(tok):
        c = tok[i]
        if c in "'\"":
            j = tok.find(c, i + 1)
            if j < 0 or (c == '"' and any(ch in tok[i + 1:j] for ch in "$`\\")):
                return None
            out.append(tok[i + 1:j])
            i = j + 1
        elif re.match(r"[A-Za-z0-9_.,:=/@%+-]", c) or (c == "~" and i == 0):
            out.append(c)
            i += 1
        else:
            return None
    return "".join(out) if tok else None


def _hd_remote_shell(before: str, line_start: int, rest: str) -> bool:
    """True only when a heredoc is the stdin of `ssh` running a shell that reads it on the remote host, so its text
    never runs here: `ssh [opts] HOST ['bash -s' | 'bash -l -s' | sh -s | nothing] <<'EOS'`, optionally behind
    `NAME=v`, `env NAME=v`, `timeout DUR`, `nice -n N` or `nohup`. `before` is the text up to the `<<` operator,
    `line_start` the index in it where the operator's line starts, `rest` that line from the operator on.

    The caller applies it to a quoted delimiter only: an unquoted body expands here first. Every word of the ssh
    stage must pass the allowlist (options without a local file, socket, log or command; a fixed host or `$NAME`;
    a remote stdin shell with -s/-l/-e/-x/-u flags), each later `|` stage on the line must read only data, and
    nothing before it may remap `ssh` (a function, alias, `hash -p`, PATH). Anything else is False (the body keeps
    its local reading). This is the one permissive exit."""
    import shlex

    prefix = before[line_start:]
    if (re.search(r"(?<![\w./-])ssh\s*\(\s*\)|\bfunction\s+ssh\b|\balias\b[^\n;&|]*\bssh=|\bhash\b[^\n;&|]*\s-\w*p"
                  r"|\bPATH\+?=", before)
            or re.search(r"[<>]\(", prefix + rest) or before[line_start - 2:line_start] == "\\\n"):
        return False
    line = prefix + rest
    seps = list(_HD_SEPARATOR.finditer(_hd_mask(line)))
    lead = [m for m in seps if m.end() <= len(prefix)]
    if lead and lead[-1].group() == ")":  # `A=$(x) ssh`: the stage began before that `)`
        return False
    start = lead[-1].end() if lead else 0
    after = [m for m in seps if m.start() >= len(prefix)]
    for k, m in enumerate(after):  # later pipeline stages read the remote output: data readers only
        if m.group() not in ("|", "|&"):
            break
        try:
            reader = shlex.split(line[m.end():after[k + 1].start() if k + 1 < len(after) else len(line)])
        except ValueError:
            return False
        if not reader or not _hd_data_reader(reader):
            return False
    try:
        lex = shlex.shlex(line[start:after[0].start() if after else len(line)], posix=False)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return False
    words, i = [], 0
    while i < len(toks):  # redirections (the heredoc operator, `2>&1`) are not ssh's words
        m = _HD_REDIRECT.match(toks[i])
        if m:
            i += 2 if m.end() == len(toks[i]) else 1
        else:
            words.append(toks[i])
            i += 1
    fixed = [w if w is not None else "\0" for w in map(_hd_fixed, words)]  # "\0": not a fixed word

    def at(n: int) -> str:
        return fixed[n] if n < len(fixed) else "\0"

    assignment, j = r"[A-Za-z_]\w*=[\w.,:/@%+=-]*", 0
    while True:  # temporary assignments and wrapper programs
        w = at(j)
        if re.fullmatch(assignment, w):
            j += 1
        elif w == "env":
            j += 1
            while re.fullmatch(assignment, at(j)):
                j += 1
        elif w == "nohup":
            j += 1
        elif w == "nice":
            j += 3 if at(j + 1) == "-n" and re.fullmatch(r"-?\d+", at(j + 2)) else 1
        elif w == "timeout":
            j += 1
            while at(j).startswith("-"):
                if at(j) in ("-k", "-s") and at(j + 1) != "\0":
                    j += 2
                elif re.fullmatch(r"--(?:kill-after|signal)=\S+|--foreground|--preserve-status|-v|--verbose", at(j)):
                    j += 1
                else:
                    return False
            if not re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", at(j)):
                return False
            j += 1
        else:
            break
    if at(j) not in ("ssh", "/usr/bin/ssh"):
        return False
    j += 1
    while at(j).startswith("-") and at(j) != "-":
        opt = at(j)
        j += 1
        if opt == "--":
            break
        for k, c in enumerate(opt[1:], 1):
            if c in _HD_SSH_FLAGS:
                continue
            if c not in _HD_SSH_VALUE_OPTS:
                return False
            value = opt[k + 1:]
            if not value:
                value, j = at(j), j + 1
            if value == "\0" or (c == "o" and re.split(r"[=\s]", value.strip(), maxsplit=1)[0].lower()
                                 not in _HD_SSH_CONFIG_KEYS):
                return False
            break
    host = words[j] if j < len(words) else ""
    if not (re.fullmatch(r"[\w.@%:+][\w.@%:+-]*", at(j))
            or re.fullmatch(r"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})|\"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})\"", host)):
        return False
    remote = fixed[j + 1:]
    if "\0" in remote:
        return False
    try:
        argv = shlex.split(" ".join(remote))  # ssh joins its remote words with spaces; the remote shell splits
    except ValueError:
        return False
    return not argv or (argv[0] in _HD_REMOTE_SHELLS and all(
        re.fullmatch(r"-[slexu]+|--login|--noprofile|--norc", a) for a in argv[1:]))


def _hd_subst_data(text: str, openers: tuple) -> bool:
    """True when every command substitution enclosing a heredoc (`openers`: the index of each enclosing `$(`,
    backtick, `<(` or `>(`, outermost first) hands its output to a data consumer (`_hd_data_reader` with
    `consumer`): `git commit -m "$(cat <<'EOF' ...)"` and `x=$(cat <<EOF ...)` are data, while
    `bash -c "$(cat <<'EOF' ...)"`, `eval "$(cat ...)"` or a process substitution may run the body."""
    import shlex

    for k in range(len(openers) - 1, -1, -1):
        pos = openers[k]
        if text[pos] in "<>":
            return False
        lo = 0 if k == 0 else openers[k - 1] + (1 if text[openers[k - 1]] == "`" else 2)
        start = text.rfind("\n", 0, pos) + 1
        while start >= 2 and text[start - 2] == "\\":  # a `\`-continued command line
            start = text.rfind("\n", 0, start - 2) + 1
        seg = text[max(lo, start):pos].replace("\\\n", " ")
        prev = None
        while prev != seg:  # earlier, closed substitutions on the line are one word each
            prev, seg = seg, re.sub(r"\$\([^()]*\)|`[^`]*`", "_", seg)
        seg = _HD_SEPARATOR.split(seg)[-1]
        try:
            words = shlex.split(seg)
        except ValueError:
            words = seg.split()
        if not _hd_data_reader(words, consumer=True):
            return False
    return True


def _hd_written(prefix: str, rest: str) -> list:
    """The files the command holding a heredoc writes its body to: `> P`, `>> P`, `>| P` or `tee P`."""
    import shlex

    seg = _HD_SEPARATOR.split(prefix)[-1] + _HD_SEPARATOR.split(rest)[0]
    try:
        words = shlex.split(seg)
    except ValueError:
        words = seg.split()
    paths, tee = [], False
    for k, w in enumerate(words):
        m = re.match(r"(?:\d|&)?(?:>>|>\||>)(.*)", w)
        if m and not w.startswith((">&", "&>&")):
            target = m.group(1) or (words[k + 1] if k + 1 < len(words) else "")
            if target and not target.startswith("&"):
                paths.append(target)
        elif os.path.basename(w) == "tee":
            tee = True
        elif tee and not w.startswith("-") and not _HD_REDIRECT.match(w) and not (
                k and _HD_REDIRECT.fullmatch(words[k - 1])):
            paths.append(w)
    return paths


def _hd_assigned(text: str, openers: tuple) -> str:
    """The variable a data heredoc is assigned to (`x=$(cat <<EOF ...)`, `export x="$(cat <<EOF ...)"`), else ''.
    Only the innermost enclosing substitution counts: its text must directly follow `NAME=`."""
    if not openers or text[openers[-1]] not in "$`":
        return ""
    k = len(openers) - 1
    lo = 0 if k == 0 else openers[k - 1] + (1 if text[openers[k - 1]] == "`" else 2)
    start = text.rfind("\n", 0, openers[-1]) + 1
    while start >= 2 and text[start - 2] == "\\":
        start = text.rfind("\n", 0, start - 2) + 1
    seg = _HD_SEPARATOR.split(text[max(lo, start):openers[-1]].replace("\\\n", " "))[-1]
    m = re.search(r"(?:^|\s)(?:(?:export|local|declare|typeset|readonly)\s+(?:-\S+\s+)*)?([A-Za-z_]\w*)\+?=\S*\Z", seg)
    return m.group(1) if m else ""


_HD_DQ_WORD = re.compile(r"(?:then|do|else|elif|while|until|if)\b")


def _hd_mask(code: str, keep: tuple = ()) -> str:
    """`code` (same length) with what bash does not expand made inert for pattern matching: the text of '...'
    (unless it is one plain path-like word or one of the `keep` paths), backslash pairs, and in "..." (outside a
    `$(...)`) the command separators `;` `&` `|` `(` `{` newline and keywords (`echo "do $x"` is not a loop), so a
    quoted argument stays one word. `$x` in "..." stays visible (even named like a keyword: `"$if"`, `"${do}"`), `$x` in '...' or after `\\` does not."""
    out, i, n, dq, depth = [], 0, len(code), False, 0
    while i < n:
        c = code[i]
        if c == "\\":
            out.append("  " if code[i + 1:i + 2] == "\n" else "__")
            i += 2
        elif dq:
            if code.startswith("$(", i) and not code.startswith("$((", i):
                depth += 1
                out.append("$(")
                i += 2
                continue
            if depth:
                depth -= c == ")"
                out.append(c)
            elif c == '"':
                dq = False
                out.append(c)
            elif c in ";&|\n({" and not (c == "{" and code[i - 1:i] == "$") and not (c == "(" and code[i - 1:i] == "$"):
                out.append(" ")
            elif (m := _HD_DQ_WORD.match(code, i)) and not code[i - 1:i].isalnum() \
                    and code[i - 1:i] != "$" and code[i - 2:i] != "${":  # `$if`/`${if}` is a variable, not a keyword
                out.append("_" * len(m.group()))
                i += len(m.group())
                continue
            else:
                out.append(c)
            i += 1
        elif c == '"':
            dq = True
            out.append(c)
            i += 1
        elif c == "'" or code.startswith("$'", i):
            d = c == "$"
            j = i + 1 + d
            while j < n and code[j] != "'":
                j += 2 if d and code[j] == "\\" else 1
            seg, inner = code[i:j + 1], code[i + 1 + d:j]
            keepit = not d and (re.fullmatch(r"[\w./~+-]+", inner) or inner in keep)
            out.append(seg if keepit or len(seg) < 2 else "'" + "_" * (len(seg) - 2) + seg[-1:])
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


_HD_SHELL = r"(?<![\w./$-])(?:[\w./-]*/)?(?:ba|z|da|k|mk)?sh(?![\w.-])"
_HD_RUN_WRAP = (r"(?:(?:sudo|doas|env|nohup|command|exec|time)[ \t]+(?:(?:-[ugCDhprtTU]|--user|--group)[ \t]+\S+[ \t]+"
                r"|-\S*[ \t]+|\w+=\S*[ \t]+)*)*")
_HD_RUN_START = (r"(?:^|(?<![=(])\(|[;&|`{]|\b(?:then|do|else|elif|while|until|if)\b)\s*(?:\w+=\S*[ \t]+)*"
                 + _HD_RUN_WRAP)


def _hd_exec_re(src: str, extra: tuple = ()):
    """Regex (on `_hd_mask`ed text) for a command that runs the text `src` matches as code: `src` at command
    position, an `eval`/`source`/`.` argument, the argument of `SHELL -c`, `echo src | SHELL`, `SHELL <<< src`.
    Each form is bounded to one command (`[^;&|\\n]`) and starts at a command position, so `echo bash -c $x` and
    `'$x'` do not match. `extra` are further whole patterns (already starting with `_HD_RUN_START`)."""
    s, sh = _HD_RUN_START, _HD_SHELL
    forms = [
        s + '"?' + src,
        s + r"(?:eval\b|source\b|\.[ \t])[^;&|\n]*?" + src,
        s + sh + r"[ \t][^;&|\n]*?" + src,  # any argument of a shell: `bash "$x"`, `bash -x $x`, `bash -c "$x"`
        s + r"(?:echo|printf|print)\b[^;&|\n]*?" + src + r"[^;&|\n]*\|\s*" + _HD_RUN_WRAP + sh,
        s + sh + r"[^;&|\n]*?<<<\s*\"?" + src,
    ]
    return re.compile("|".join("(?:%s)" % f for f in forms + list(extra)), re.M)


def _hd_file_run_re(path: str):
    """`_hd_exec_re` for a file a heredoc wrote: `bash < P`, `cat P | bash`, `source /dev/stdin < P`,
    `bash <(cat P)`, and `$(cat P)`, `$(< P)`, backticks or `<(cat P)` where code runs (`_hd_exec_re`)."""
    p = r"[\"']?(?:\./)?" + re.escape(path[2:] if path.startswith("./") else path) + r"[\"']?(?![\w/.-])"
    s, sh = _HD_RUN_START, _HD_SHELL
    subst = r"(?:\$\(|<\(|`)\s*(?:cat\s+(?:-\S+\s+)*|<\s*)" + p + r"\s*[)`]"
    return _hd_exec_re(subst, (
        s + sh + r"(?:[ \t]+-\S+)*[ \t]*0?<[ \t]*" + p,
        s + r"0?<[ \t]*" + p + r"[ \t]+" + _HD_RUN_WRAP + sh,
        s + r"cat[ \t]+(?:-\S+[ \t]+)*" + p + r"[ \t]*\|[ \t]*" + _HD_RUN_WRAP + sh,
        s + r"(?:source|\.)[ \t]+/dev/stdin[ \t]*<[ \t]*" + p,
        s + sh + r"[ \t]+(?:-\S+[ \t]+)*<\(\s*cat[ \t]+(?:-\S+[ \t]+)*" + p,
    ))


def _hd_var_run_re(name: str):
    """`_hd_exec_re` for the variable `name` a heredoc body was assigned to: `$name` / `${name...}`."""
    return _hd_exec_re(r"\$(?:" + re.escape(name) + r"(?!\w)|\{" + re.escape(name) + r"[}:\-+=?/%^,\[@])")


def _split_heredocs(text: str, _level: int = 0, remote_heredocs: bool = False) -> tuple:
    """(code, bodies) of shell `text`, by bash rules: the command text a shell parses, and the heredoc bodies.

    `code` is `text` without heredoc bodies, their terminator lines and `#` comments (a `#` that begins a word
    outside quotes, to the end of its line). Text after a terminator stays code. A body is data, so an apostrophe
    in it (`it's done`) can no longer unbalance the quotes of the commands after it. Every `<<WORD`/`<<-WORD` form
    is handled (bare, 'quoted', "quoted", \\escaped), several on one line in order, `<<-` tab stripping, an
    unterminated body to the end. Two kinds of body still reach `code`:
    - a body fed to a shell, or to any reader not known to read it as data (`_hd_feeds_shell`), is code that may
      run: it is split recursively and kept. So is a body read inside a command substitution whose output is not
      used only as data (`bash -c "$(cat <<'EOF' ...)"`, `_hd_subst_data`), and a body written to a file that
      `text` then runs (`cat > s.sh <<EOF ... EOF` then `bash s.sh`, `_hd_written`);
    - each `$(...)`/backtick substitution of an unquoted-delimiter body runs before the command does: its command
      text is appended as its own line (`_hd_substitutions`).
    `bodies` lists every other body as (text, quoted delimiter), for a guard that scans data conservatively.
    With `remote_heredocs` (a guard of this host's files only), a quoted-delimiter body that a shell reads on an ssh
    host (`_hd_remote_shell`) is in neither: it never runs or is read here.
    Quotes that never close leave the rest of `text` as code, unchanged (see `_lexable`)."""
    if "<<" not in text and "#" not in text:
        return text, []
    out, bodies, pending, stack, subs, written, assigned = [], [], [], [], [], [], []
    n, i, line_start = len(text), 0, 0

    def take_bodies(i: int) -> int:
        for delim, strip_tabs, quoted, op_start, nl, openers, at in pending:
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
            before, rest = text[:op_start], text[op_start:nl]
            if remote_heredocs and quoted and _hd_subst_data(text, openers) \
                    and _hd_remote_shell(before, line_start, rest):
                runs = []  # read by a shell on the ssh host: neither local code nor a local data body
            elif _hd_feeds_shell(text[line_start:op_start], rest) or not _hd_subst_data(text, openers):
                runs = [body]
            else:
                bodies.append((body, quoted))
                runs = [] if quoted else _hd_substitutions(body)
                written.extend((path, body, at) for path in _hd_written(text[line_start:op_start], rest))
                name = _hd_assigned(text, openers)
                if name:
                    assigned.append((name, body, at))
            for run in runs:
                sub_code, sub_bodies = _split_heredocs(run, _level + 1, remote_heredocs) if _level < 16 else (run, [])
                out.append(sub_code + "\n")
                bodies.extend(sub_bodies)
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
                subs.append(i)
                out.append("$(")
                i += 2
                continue
            elif c == "`":
                stack.append("`")
                subs.append(i)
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
            subs.pop()
            out.append(c)
            i += 1
        elif c == "`":
            stack.append("`")
            subs.append(i)
            out.append(c)
            i += 1
        elif isinstance(top, int) and c in "()":
            if c == ")" and top == 0:
                stack.pop()
                subs.pop()
            else:
                stack[-1] += 1 if c == "(" else -1
            out.append(c)
            i += 1
        elif text.startswith("$((", i) or (text.startswith("((", i) and _hd_word_start(text, i)):
            j = _hd_arith_end(text, i + (c == "$"))
            out.append(text[i:j])
            i = j
        elif text.startswith("$(", i) or (c in "<>" and text.startswith("(", i + 1)):  # `$(`, `<(`, `>(`
            stack.append(0)
            subs.append(i)
            out.append(text[i:i + 2])
            i += 2
        elif text.startswith("${", i):  # parameter expansion: a `<<` or `#` in it (`${x/<</y}`) is text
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
            if w == k:  # `<<` with no word: not a heredoc (bash reports it)
                out.append("<<")
                i += 2
                continue
            nl = text.find("\n", w)
            pending.append(("".join(word), strip_tabs, quoted, i, n if nl < 0 else nl, tuple(subs),
                            sum(map(len, out))))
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
    code = "".join(out)
    masked = _hd_mask(code, tuple(w[0] for w in written)) if written or assigned else ""
    ran = []
    for name, body, at in assigned:  # a body assigned to a variable that is run after it (`x=$(cat <<EOF ...)`, then `$x`, `eval "$x"`)
        if _hd_var_run_re(name).search(masked, at):
            ran.append(body)
    for path, body, at in written:  # a script written from a body and run later in `text` (`bash s.sh`, `./s.sh`, `bash < s.sh`)
        p = r"[\"']?(?:\./)?" + re.escape(path[2:] if path.startswith("./") else path) + r"[\"']?(?![\w/.-])"
        if re.compile(r"(?<![\w/.-])(?:(?:ba|z|da|k|mk)?sh|source|\.)\s+(?:-\S+\s+)*" + p).search(code, at) \
                or re.compile(r"(?:^|[;&|(`])\s*" + p, re.M).search(code, at) or _hd_file_run_re(path).search(masked, at):
            ran.append(body)
    for body in ran:
        sub_code, sub_bodies = _split_heredocs(body, _level + 1, remote_heredocs) if _level < 16 else (body, [])
        code += "\n" + sub_code + "\n"
        bodies.extend(sub_bodies)
    return code, bodies


def _lexable(text: str, lex, dropped: Optional[list] = None) -> str:
    """`text` when `lex(text)` lexes it; otherwise the part of it that does, never nothing.

    A quote that never closes (`echo don't`) makes a lexer raise ValueError for the whole text, but bash has
    already run every line before it. So keep each run of whole lines that lexes on its own, joining a line with
    the following ones (up to 32) while a multi-line quote may close; a line no run closes is dropped (appended to
    `dropped` when given, for a guard that judges it some other way) and the scan resumes at the next line."""
    try:
        lex(text)
        return text
    except ValueError:
        pass
    lines, keep, i = text.split("\n"), [], 0
    while i < len(lines):
        for j in range(i, min(len(lines), i + 32)):
            chunk = "\n".join(lines[i:j + 1])
            try:
                lex(chunk)
            except ValueError:
                continue
            keep.append(chunk)
            i = j + 1
            break
        else:
            if dropped is not None:
                dropped.append(lines[i])
            i += 1
    return "\n".join(keep)

# ---- end of the shared heredoc block ---------------------------------------------------------------------------


def _lex(cmd: str) -> list[str]:
    cmd = _expose_substitutions(cmd)  # `out="$(rm x)"` runs rm like `out=$(rm x)`
    lexer = shlex.shlex(_mask_quoted_redirects(_drop_fd_prefixes(cmd.replace("\n", " ; "))), posix=True,
                        punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return _unmask_quoted(list(lexer))


def _tokens(cmd: str) -> list[str]:
    """Tokens of the commands in `cmd`. Comments and heredoc bodies are split off first (`_split_heredocs`: an
    apostrophe in them no longer hides the commands after them, and an unquoted body's `$(...)` is a command);
    a line whose quotes never close is dropped, never the whole command (`_lexable`), and the `;` between lines
    is kept (a whitespace split lost it, so no later command was at command position)."""
    code = _split_heredocs(cmd)[0]
    return _lex(_lexable(code, _lex))


def _segments(tokens: list[str], with_following=False) -> Iterable:
    seg: list[str] = []
    for tok in tokens:
        if tok in _SEPARATORS:
            if seg:
                yield (seg, tok) if with_following else seg
            seg = []
        else:
            seg.append(tok)
    if seg:
        yield (seg, "") if with_following else seg


def _strip_wrappers(seg: list[str]) -> list[str]:
    i = 0
    while i < len(seg):
        tok = seg[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):  # VAR=value prefix
            i += 1
        elif tok in _WRAPPERS:
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                takes_arg = tok == "sudo" and seg[i] in ("-u", "-g", "-C", "-D", "-h", "-p", "-U", "-r", "-t")
                i += 2 if takes_arg else 1
        elif tok == "timeout":
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or re.match(r"^\d+[smhd]?$", seg[i])):
                i += 1
        else:
            break
    return seg[i:]


def _without_redirects(args: list[str]) -> list[str]:
    """`args` without redirect operators and their targets: in `cp a ~/.hermes/state.db 2>/dev/null` the
    destination is `~/.hermes/state.db`, not `/dev/null` (`_check_redirects` judges redirect targets)."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a and set(a) <= set("<>&|") and set(a) & set("<>") and not isinstance(a, _Quoted):
            skip = True
        else:
            out.append(a)
    return out


def _operands(args: list[str]) -> list[str]:
    out, end = [], False
    for a in args:
        if a == "--":
            end = True
        elif end or not a.startswith("-"):
            out.append(a)
    return out


def _option_given(args: list[str], shorts: str, longs: tuple) -> bool:
    """True when an option before `--` is one of the short letters (alone or bundled, e.g. `-al`) or an unambiguous
    prefix (3+ chars, GNU getopt) of one of the long names."""
    for a in args:
        if a == "--":
            return False
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if len(name) >= 3 and any(long.startswith(name) for long in longs):
                return True
        elif a.startswith("-") and any(ch in shorts for ch in a[1:]):
            return True
    return False


def _links_live_source(word: str, args: list[str], ops: list[str], in_home) -> Optional[str]:
    """The live DB a link-making command would give a second name, or None.

    `ln` (hard or `-s`), `link`, and `cp -l/--link` or `cp -s/--symbolic-link`. A path check cannot tell the new name
    from a scratch file: a hard link never resolves to the DB, and a symlink made earlier in the same command does not
    exist yet when the guard resolves the later write's path. So the link itself is refused."""
    if word == "link":
        sources = ops[:1]
    elif word == "ln":
        sources = ops if len(ops) == 1 or _option_given(args, "t", ("--target-directory",)) else ops[:-1]
    elif word == "cp" and _option_given(args, "ls", ("--link", "--symbolic-link")):
        sources = ops if _option_given(args, "t", ("--target-directory",)) else ops[:-1]
    else:
        return None
    hit = next((o for o in sources if is_live(o, in_home)), None)
    if hit or word == "link" or not _option_given(args, "s", ("--symbolic", "--symbolic-link")) or len(ops) < 2:
        return hit
    # A relative symlink target is resolved from the link's directory, not from the cwd.
    link_dir = os.path.dirname(ops[-1])
    return next((o for o in sources if not _expand(o).startswith(("/", "~", "$")) and link_dir
                 and is_live(os.path.join(link_dir, o), in_home)), None)


def _check_redirects(seg: list[str], in_home: bool | str | tuple, resolve_local: bool = True) -> Optional[str]:
    for i, tok in enumerate(seg[:-1]):
        if tok in (">", ">>", ">|", "&>") and not isinstance(tok, _Quoted) and is_live(
                seg[i + 1], in_home, resolve_local):
            return f"a `>` redirect would overwrite live database file {seg[i + 1]}"
    return None


# Writes into a live Kanban board (any SQL statement on these tables) map to the verb that makes the change.
_KANBAN_VERBS = (
    (re.compile(r"\binto\s+task_comments\b", re.I), "comment <id> \"<text>\""),
    (re.compile(r"\bstatus\s*=\s*'ready'", re.I), "unblock <id>"),
    (re.compile(r"\bstatus\s*=\s*'blocked'", re.I), "block <id> \"<reason>\""),
    (re.compile(r"\bstatus\s*=\s*'done'", re.I), "complete <id> --summary \"...\""),
    (re.compile(r"\bstatus\s*=\s*'scheduled'", re.I), "schedule <id> ..."),
    (re.compile(r"\bstatus\s*=\s*'archived'", re.I), "archive <id>"),
    (re.compile(r"\binto\s+task_links\b", re.I), "link <parent> <child>"),
    (re.compile(r"\bfrom\s+task_links\b", re.I), "unlink <parent> <child>"),
    (re.compile(r"\b(?:into|from)\s+task_attachments\b", re.I), "attach <id> <file> / attach-rm <id> <att>"),
    (re.compile(r"\bassignee\s*=", re.I), "reassign <id> <profile>"),
    (re.compile(r"\b(?:priority|title|body)\s*=", re.I), "edit <id> --priority/--title/--body ..."),
)


def _board_of(db: str, in_home: bool | str | tuple) -> Optional[str]:
    """``hermes kanban`` prefix for the live Kanban board ``db`` names (``hermes kanban``, ``hermes kanban
    --board <slug>``, ``HERMES_HOME=<dir> hermes kanban`` for a profile's board), or None for other databases."""
    path = db[5:].split("?", 1)[0] if db.startswith("file:") else db
    if path.rsplit("/", 1)[-1] != "kanban.db":
        return None
    if in_home and not path.startswith(("/", "~", "$")):
        path = os.path.join(in_home if isinstance(in_home, str) else _home(), path)
    full = Path(_expand(path))
    home = Path(_home())
    if full == home / "kanban.db":
        return "hermes kanban"
    if full.parent.parent == home / "kanban" / "boards":
        return f"hermes kanban --board {full.parent.name}"
    return "HERMES_HOME=" + str(full.parent).replace(str(Path.home()), "~") + " hermes kanban"


def _kanban_verb(sql: str, prefix: str) -> str:
    for pat, verb in _KANBAN_VERBS:
        if pat.search(sql or ""):
            return f"`{prefix} {verb}` (or the matching kanban_* tool)"
    if re.search(r"\btask_events\b", sql or "", re.I):
        return (f"the `{prefix} <verb>` that makes the change: it writes its own task_events row (an event "
                "row alone moves nothing)")
    return f"the kanban_* tools or the matching `{prefix} <verb>` (`{prefix} --help` lists them)"


# ``<db>.corrupt.<hash>.bak``: the copy Kanban/SQLite recovery kept of a board judged corrupt. It is the evidence
# ``hermes kanban recover`` and a human need; Kanban rotates these itself (kanban_db_connect cap).
_QUARANTINE_NAME = re.compile(r"\.db\.corrupt\.[^/]*\.bak$")


def is_quarantine(path: str, in_home: bool | str | tuple = False, resolve_local: bool = True) -> bool:
    """True when ``path`` (globs included) names a live database's ``.corrupt.*.bak`` quarantine."""
    if isinstance(in_home, tuple):
        return any(is_quarantine(path, context, resolve_local) for context in in_home)
    if not path or path.startswith("-"):
        return False
    base = path.rsplit("/", 1)[-1]
    if not _QUARANTINE_NAME.search(base):
        return False
    live = path[: -len(base)] + base.split(".corrupt.", 1)[0]
    return is_live(live, in_home, resolve_local)


def _sqlite3_argv(args: list[str]) -> tuple:
    """(db, sql statements, fed) of a ``sqlite3`` CLI argv: the first operand is the database; ``fed``: SQL on stdin."""
    sql: list[str] = []
    db = None
    i = 0
    fed = False
    while i < len(args):
        a = args[i]
        if a in ("<", "<<", "<<<"):
            fed = True
            i += 2
            continue
        if a in (">", ">>", ">|"):
            i += 2
            continue
        if a in ("-cmd", "--cmd", "-init", "--init", "-separator", "-newline", "-nullvalue"):
            if a in ("-cmd", "--cmd") and i + 1 < len(args):
                sql.append(args[i + 1])
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if db is None:
            db = a
        else:
            sql.append(a)
        i += 1
    return db, sql, fed


def remote_sqlite3_refusal(word: str, db: str) -> str:
    """Refusal for a ``sqlite3`` CLI that an ssh command runs on another host against a live Hermes database there.
    The remote build cannot be probed from here, so it is assumed affected (fail closed)."""
    return (f"`{word}` on the ssh host runs a SQLite whose version cannot be checked from here; assume it {WAL_RESET_MARK} "
            f"(3.7.0-3.51.2; Ubuntu 24.04's /usr/bin/sqlite3 is 3.45.1): it must not open live database {db}, which "
            f"Hermes holds open with its managed SQLite (3.51.3 or later). On the remote host use "
            f"`{MANAGED_SQLITE_CLI} {db} \"<sql>\"`")


def _check_sqlite3(args: list[str], seg: list[str], in_home: bool | str | tuple, program: Optional[tuple] = None) -> Optional[str]:
    """``program``: (word, kind) of the binary that would open the database, for the WAL-reset check; None skips it."""
    readonly = any(a in ("-readonly", "--readonly", "-safe") for a in args)
    db, sql, fed = _sqlite3_argv(args)
    text = "\n".join(sql)
    for stmt in _statements(text):  # `.backup [schema] FILE` / `.save FILE` write FILE, whatever db is open
        m = re.match(r"\s*\.(?:backup|save)\s+(?:(?!-)\S+\s+)?(?P<t>\S+)\s*$", stmt)
        target = m.group("t").strip("'\"") if m else ""
        if target and is_live(target, in_home):
            return f"`sqlite3 .backup/.save` would overwrite live database file {target}"
    if db is None or not is_live(db, in_home):
        return None
    readonly_open = readonly or re.search(r"[?&](?:mode=ro|immutable=1)", db)
    kind = _sql_kind(text) or ("write" if fed and not text else None)
    board = _board_of(db, in_home)
    if program is not None and not (kind == "write" and board is not None and not readonly_open):
        why = _unsafe_program(program[0], program[1], db)  # a raw board write gets the board's refusal below instead
        if why:
            return why
    if readonly_open:
        return None
    if kind == "maintenance":
        return f"`sqlite3` would run maintenance (REINDEX/VACUUM/checkpoint/journal pragma) on live database {db}"
    if kind == "write":
        if board is not None:
            return (f"`sqlite3` would write to live Kanban board {db}; a raw write skips the board's own "
                    f"transitions, events and locks (hub incident 2026-10-28). Use {_kanban_verb(text, board)}")
        bak = recently_quarantined(_normalized_path(db, in_home))
        if bak:
            return (f"`sqlite3` would write to live database {db}, which was quarantined as corrupt "
                    f"recently ({bak}); writes into a damaged b-tree spread the damage")
    return None


def _dir_like(path: str) -> bool:
    if path.endswith("/"):
        return True
    full = _expand(path).rstrip("/")
    if full == _home().rstrip("/") or _HOME_PREFIX.sub("", path) == "" or re.fullmatch(
            r"(?:~|\$\{?HOME\}?|/home/[^/]+|/Users/[^/]+|/root)/\.hermes/?|\$\{?HERMES_HOME\}?/?", path):
        return True
    if re.search(r"/kanban/boards/[^/]+/?$", path):
        return True
    try:
        return os.path.isdir(full)
    except OSError:
        return False


def _into_directory(args: list[str], ops: list[str], in_home: bool | str | tuple) -> Optional[str]:
    """``mv|cp|rsync|install SRC... DIR`` (or ``-t DIR`` / ``--target-directory=DIR``): the file lands at
    DIR/basename(SRC). Returns that live path, if any."""
    tdir = None
    for i, a in enumerate(args):
        if a in ("-t", "--target-directory") and i + 1 < len(args):
            tdir = args[i + 1]
        elif a.startswith("--target-directory="):
            tdir = a.split("=", 1)[1]
    if tdir is not None:
        srcs = [o for o in ops if o != tdir]
    elif len(ops) >= 2:
        tdir, srcs = ops[-1], ops[:-1]
    else:
        return None
    if not _dir_like(tdir):
        return None
    for src in srcs:
        cand = tdir.rstrip("/") + "/" + src.rstrip("/").rsplit("/", 1)[-1]
        if is_live(cand, in_home):
            return cand
    return None


_SHELL_CONTEXT = None
_MAIN_FLOOR = None


def _main_floor():
    """Byte-identical copy of origin/main's guard (see tests/test_main_floor.py) under a private name."""
    global _MAIN_FLOOR
    if _MAIN_FLOOR is None:
        import importlib.util
        import sys as _hermes_sys
        import threading as _hermes_threading
        with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            if _MAIN_FLOOR is None:
                name = "_sqlite_live_guard_main_floor"
                path = Path(__file__).with_name("main_floor") / "guard.py"
                spec = importlib.util.spec_from_file_location(name, path)
                if spec is None or spec.loader is None:
                    raise ImportError("missing main floor loader")
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = _hermes_sys.modules.get(name)
                _hermes_sys.modules[name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        _hermes_sys.modules.pop(name, None)
                    else:
                        _hermes_sys.modules[name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                _MAIN_FLOOR = module
    return _MAIN_FLOOR


# Exact request-middleware contract. Do not generalize shell syntax or strip twice:
# every other preamble must retain the ordinary fail-closed analysis.
_TERMINAL_NICE_PREFIX = re.compile(
    r'\A(?:# kanban-worker-nice terminal floor\n)?'
    r'if \[ "\$\(nice\)" -lt (?P<n>[1-9]|1[0-9]) \]; then '
    r'renice -n (?P=n) -p "\$\{BASHPID:-\$\$\}" >/dev/null \|\| exit \$\?; fi\n')


def check_shell(cmd: str, cwd: str = "") -> Optional[str]:
    # NICE-1: remove only this inert-to-path-state prefix, before BOTH analyzers.
    match = _TERMINAL_NICE_PREFIX.match(cmd or "")
    if match:
        cmd = cmd[match.end():]
    token = _START_CWD.set(os.path.realpath(_expand(cwd)) if cwd else None)
    try:
        return _check_shell_floored(cmd, cwd)
    finally:
        _START_CWD.reset(token)


def _check_shell_floored(cmd: str, cwd: str) -> Optional[str]:
    # Monotone floor: refuse whenever main's decision logic refuses OR the analysis below refuses,
    # so this module can only add refusals relative to main. Fail closed if the floor cannot load.
    try:
        why = _main_floor().check_shell(cmd, cwd)
    except Exception:
        return "live-database shell safety floor unavailable; refusing unchecked execution"
    if why:
        return why
    return _check_shell_head(cmd, cwd)


def _check_shell_head(cmd: str, cwd: str = "") -> Optional[str]:
    # Preserve the existing policy and refusal text, then analyze execution scopes.
    why = _check_shell_base(cmd, cwd)
    if why:
        return why
    import importlib.util
    from types import SimpleNamespace
    global _SHELL_CONTEXT
    if _SHELL_CONTEXT is None:
        try:
            import sys as _hermes_sys, threading as _hermes_threading
            with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
                if _SHELL_CONTEXT is None:
                    spec = importlib.util.spec_from_file_location("sqlite_shell_context", Path(__file__).with_name("shell_context.py"))
                    if spec is None or spec.loader is None:
                        raise ImportError("missing shell context loader")
                    context = importlib.util.module_from_spec(spec)
                    context._hermes_loading = True
                    _prev_mod = _hermes_sys.modules.get(spec.name)
                    _hermes_sys.modules[spec.name] = context
                    try:
                        spec.loader.exec_module(context)
                    except BaseException:
                        if _prev_mod is None:
                            _hermes_sys.modules.pop(spec.name, None)
                        else:
                            _hermes_sys.modules[spec.name] = _prev_mod
                        raise
                    finally:
                        context.__dict__.pop('_hermes_loading', None)
                    _SHELL_CONTEXT = context  # publish only a fully initialized module
        except (ImportError, OSError, SyntaxError):
            return "live-database shell safety analyzer unavailable; refusing unchecked execution"
    return _SHELL_CONTEXT.check(cmd or "", SimpleNamespace(**globals()), cwd)


def _check_shell_base(cmd: str, cwd: str = "") -> Optional[str]:
    in_home = os.path.realpath(_expand(cwd)) if cwd else False
    failed_cd, succeeded_cd, previous = [], [], ""
    for seg, following in _segments(_tokens(cmd or ""), with_following=True):
        if previous != "||" and succeeded_cd:
            try:
                in_home = merge_directory_contexts(in_home, *succeeded_cd)
            except ValueError:
                return "working directories exceed bounded live-database safety analysis"
            succeeded_cd = []
        if previous != "&&" and failed_cd:
            try:
                in_home = merge_directory_contexts(in_home, *failed_cd)
            except ValueError:
                return "working directories exceed bounded live-database safety analysis"
            failed_cd = []
        previous = following
        why = _check_redirects(seg, in_home)
        if why:
            return why
        seg = [t for t in _strip_wrappers(seg)]
        if not seg:
            continue
        word, args = os.path.basename(seg[0]), seg[1:]
        if word == "cd":
            target = (_operands(args) or ["~"])[0]
            try:
                next_home = directory_context(target, in_home)
                # A `||` RHS gets every possible cwd, like a plain cd: `! cd X || rm`,
                # a shadowing `cd()` function, aliases and eval can all run it after a
                # cd that took effect.
                if following == "&&":
                    failed_cd = [merge_directory_contexts(*failed_cd, in_home)]
                in_home = next_home if following == "&&" else merge_directory_contexts(in_home, next_home)
            except ValueError:
                return "working directories exceed bounded live-database safety analysis"
            continue
        ops = _operands(_without_redirects(args))
        if destructive_directory(word, args):
            directories = move_sources(args, ops) if word == "mv" else ops
            hit = next((o for o in directories if protects_directory(o, in_home)), None)
            if hit:
                return f"`{word}` would remove a directory containing live database files: {hit}"
        if word in ("rm", "unlink", "shred", "truncate", "mv"):
            hit = next((o for o in ops if is_live(o, in_home)), None)
            if hit:
                verb = "move" if word == "mv" else "delete or truncate"
                return f"`{word}` would {verb} live database file {hit}"
            bak = next((o for o in ops if is_quarantine(o, in_home)), None)
            if bak:
                verb = "move" if word == "mv" else "delete or truncate"
                return (f"`{word}` would {verb} the corruption quarantine {bak} of live database "
                        f"{bak.split('.corrupt.', 1)[0]}; it is the evidence a recovery needs, and Kanban rotates "
                        "these copies itself (deleting one also proves nothing about the board's health)")
        elif word in ("cp", "install", "rsync", "ln", "sqlite3_rsync"):
            if ops and is_live(ops[-1], in_home):
                return f"`{word}` would overwrite live database file {ops[-1]}"
        hit = _links_live_source(word, args, ops, in_home)
        if hit:
            return (f"`{word}` would link live database file {hit} under another name; a write through that name "
                    "(even later in the same command) reaches the live database")
        if word in ("mv", "cp", "install", "rsync", "ln"):
            hit = _into_directory(args, ops, in_home)
            if hit:
                return f"`{word}` would put a file over live database file {hit}"
        if word == "tee":
            hit = next((o for o in ops if is_live(o, in_home)), None)
            if hit:
                return f"`tee` would overwrite live database file {hit}"
        elif (re.fullmatch(r"python(?:3(?:\.\d+)?)?", word) or word == "hermes-core-python") and args[:2] == ["-m", "sqlite3"]:
            # Python's sqlite3 CLI: `python -m sqlite3 DB SQL`. Same write/maintenance rules as the sqlite3 binary.
            why = _check_sqlite3([a for a in args[2:] if a != "-v"], seg, in_home, (seg[0], "python"))
            if why:
                return why
        elif re.fullmatch(r"python(?:3(?:\.\d+)?)?", word) and "-c" in args:
            i = args.index("-c")
            code = args[i + 1] if i + 1 < len(args) else ""
            why = check_python(code)
            if why:
                return why
            if "sqlite3" in code:
                live = next((m.group("s") for m in _PY_STR.finditer(code) if is_live(_expand(m.group("s")), in_home)), None)
                why = _unsafe_program(seg[0], "python", live) if live else None
                if why:
                    return why
        elif word == "dd":
            hit = next((a[3:] for a in args if a.startswith("of=") and is_live(a[3:], in_home)), None)
            if hit:
                return f"`dd` would overwrite live database file {hit}"
        elif word in ("sqlite3", "sqlite3.exe"):
            why = _check_sqlite3(args, seg, in_home, (seg[0], "cli"))
            if why:
                return why
        elif word == "find" and "-delete" in args:
            if any(is_live(a, in_home) or protects_directory(a, in_home)
                   or a.endswith((".db-wal", ".db-shm", "*.db*", "kanban.db*")) for a in args):
                return "`find -delete` would delete live database files"
    return None


_Q = r"""["'](?P<p>[^"'\n]{1,400})["']"""
_PY_DESTRUCTIVE = (
    re.compile(r"\bos\.(?:remove|unlink|rename|replace|truncate)\s*\((?P<a>[^)]*)\)"),
    re.compile(r"\bshutil\.move\s*\((?P<a>[^)]*)\)"),
    re.compile(r"\bshutil\.(?:copy|copy2|copyfile)\s*\((?P<dst>[^)]*)\)"),  # only the destination counts
    re.compile(r"\bPath\s*\(\s*" + _Q + r"\s*\)\s*\.(?:unlink|rename|replace|write_bytes|write_text)\s*\("),
    re.compile(r"\bopen\s*\(\s*" + _Q + r"\s*,\s*[\"'][wa+]"),
)
_PY_STR = re.compile(r"""(?P<q>["'])(?P<s>[^"'\n]{1,400})(?P=q)""")
# Board files built from a home-derived path (``home / 'kanban.db'``, ``os.path.join(home, 'kanban.db')``,
# ``kb.kanban_db_path()``) are found with an AST walk, so code that merely prints such text is not a hit.
_BOARD_FILE = re.compile(r"^kanban\.db(?:-wal|-shm|-journal)?$")
_HOME_HINT = re.compile(r"\.hermes\b|HERMES_HOME|hermes_home|get_hermes_home|kanban_home|kanban_db_path")
_TMP_HINT = re.compile(r"tmp|temp|scratch|fixture|cache", re.I)
_PY_MOVE_FUNCS = {("os", "rename"), ("os", "replace"), ("shutil", "move"), ("shutil", "copy"), ("shutil", "copy2"),
                  ("shutil", "copyfile")}
_PY_DELETE_FUNCS = {("os", "remove"), ("os", "unlink"), ("os", "truncate")}


def _py_assignments(tree: ast.AST) -> dict[str, ast.AST]:
    out: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = node.value
    return out


def _py_src(node: ast.AST, names: dict, depth: int = 0) -> str:
    """Source text of an expression with simple variable assignments inlined (to judge home vs tmp)."""
    try:
        text = ast.unparse(node)
    except Exception:
        return ""
    if depth < 3:
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and n.id in names:
                text += " " + _py_src(names[n.id], names, depth + 1)
    return text


def _py_board(node: Optional[ast.AST], names: dict, depth: int = 0) -> Optional[str]:
    """The live board file an expression names, or None."""
    if node is None or depth > 4:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if is_live(_expand(node.value), True) else None
    if isinstance(node, ast.Name) and node.id in names:
        return _py_board(names[node.id], names, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        right = node.right
        if isinstance(right, ast.Constant) and isinstance(right.value, str) and _BOARD_FILE.match(right.value):
            base = _py_src(node.left, names)
            if _HOME_HINT.search(base) and not _TMP_HINT.search(base):
                return right.value
        return None
    if isinstance(node, ast.Call):
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name == "kanban_db_path":
            return "kanban.db"
        if name == "join" and node.args:
            last = node.args[-1]
            if isinstance(last, ast.Constant) and isinstance(last.value, str) and _BOARD_FILE.match(last.value):
                base = " ".join(_py_src(a, names) for a in node.args[:-1])
                if _HOME_HINT.search(base) and not _TMP_HINT.search(base):
                    return last.value
        if name in ("str", "Path", "PurePath", "fspath", "expanduser", "resolve", "absolute") and node.args:
            return _py_board(node.args[0], names, depth + 1)
        if name in ("expanduser", "resolve", "absolute") and isinstance(fn, ast.Attribute):
            return _py_board(fn.value, names, depth + 1)
    return None


class _PythonPathBudgetExceeded(ValueError):
    pass


def _py_directory_literal(node, names, depth=0, budget=None):
    """Resolve a bounded, non-executing subset of common pathlib/home expressions."""
    if budget is None:
        budget = [8192]
    budget[0] -= 1
    if budget[0] < 0:
        raise _PythonPathBudgetExceeded('Python path analysis step budget exhausted')
    if node is None or depth > 4:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return _py_directory_literal(names.get(node.id), names, depth + 1, budget)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left = _py_directory_literal(node.left, names, depth + 1, budget)
        right = _py_directory_literal(node.right, names, depth + 1, budget)
        if left is None or right is None or len(left) + len(right) > 8192:
            return None
        return os.path.join(left, right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Call):
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ''
        if name == 'home' and not node.args and not node.keywords:
            return os.path.expanduser('~')
        if name == 'expanduser' and not node.args and not node.keywords and isinstance(fn, ast.Attribute):
            value = _py_directory_literal(fn.value, names, depth + 1, budget)
            return _expand(value) if value is not None else None
        if name in {'join', 'joinpath'}:
            parts = ([fn.value] if name == 'joinpath' and isinstance(fn, ast.Attribute) else []) + list(node.args)
            values = [_py_directory_literal(p, names, depth + 1, budget) for p in parts]
            if values and all(v is not None for v in values) and sum(map(len, values)) <= 8192:
                return os.path.join(*values)
        if name in {'str', 'Path', 'PurePath', 'fspath', 'expanduser'} and node.args:
            value = _py_directory_literal(node.args[0], names, depth + 1, budget)
            return _expand(value) if value is not None and name == 'expanduser' else value
    return None


def _check_python_ast(code: str) -> Optional[str]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    names = _py_assignments(tree)
    path_budget = [8192]  # shared across every call/alias, not reset per sink
    modules, functions = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                functions[alias.asname or alias.name] = (node.module, alias.name)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute):
            mod = fn.value.id if isinstance(fn.value, ast.Name) else ""
            identity = (modules.get(mod, mod), fn.attr)
        elif isinstance(fn, ast.Name):
            mod = ""
            identity = functions.get(fn.id)
        else:
            continue
        target = None
        if (isinstance(fn, ast.Name) and fn.id == 'open') or identity == ('io', 'open'):
            mode = node.args[1] if len(node.args) > 1 else next(
                (kw.value for kw in node.keywords if kw.arg == 'mode'), None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) & set('wax+'):
                target = node.args[0] if node.args else next(
                    (kw.value for kw in node.keywords if kw.arg == 'file'), None)
        elif identity in _PY_MOVE_FUNCS:
            target = node.args[1] if len(node.args) >= 2 else next(
                (kw.value for kw in node.keywords if kw.arg == "dst"), None)
        elif identity == ("shutil", "rmtree"):
            target = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg == "path"), None)
            value = _py_directory_literal(target, names, budget=path_budget)
            if value is not None and protects_directory(value, True):
                return f"Python recursive removal of directory containing live database files {value}"
        elif identity in _PY_DELETE_FUNCS:
            target = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg == "path"), None)
        elif isinstance(fn, ast.Attribute) and fn.attr in ("replace", "rename") and len(node.args) == 1 and not node.keywords:
            target = node.args[0]  # Path(x).replace(dst); str.replace takes two arguments
        elif isinstance(fn, ast.Attribute) and fn.attr in ("unlink", "write_bytes", "write_text", "touch") and mod not in ("os", "shutil"):
            target = fn.value  # (home / 'kanban.db-wal').unlink()
        literal = _py_directory_literal(target, names, budget=path_budget)
        hit = (literal if literal is not None and is_live(_expand(literal), True) else None) or _py_board(target, names)
        if hit:
            return f"Python file operations on live database file {hit} ({ast.unparse(node)[:160]})"
    return None


def check_python(code: str) -> Optional[str]:
    # Same monotone floor as check_shell: refuse whatever origin/main's guard refuses, plus the head analysis.
    try:
        why = _main_floor().check_python(code)
    except Exception:
        return "live-database python safety floor unavailable; refusing unchecked execution"
    if why:
        return why
    return _check_python_head(code)


def _check_python_head(code: str) -> Optional[str]:
    code = code or ""
    for pat in _PY_DESTRUCTIVE:
        for m in pat.finditer(code):
            groups = m.groupdict()
            if groups.get("p"):
                cands = [groups["p"]]
            elif groups.get("dst") is not None:
                cands = [s.group("s") for s in _PY_STR.finditer(groups["dst"])][-1:]
            else:
                cands = [s.group("s") for s in _PY_STR.finditer(groups.get("a") or "")]
            hit = next((c for c in cands if is_live(_expand(c)) or is_quarantine(_expand(c))), None)
            if hit:
                return f"Python file operations on live database file {hit}"
    try:
        why = _check_python_ast(code)
    except _PythonPathBudgetExceeded:
        return 'Python path analysis exceeds the bounded live-database safety budget'
    if why:
        return why
    for lit in (m.group("s") for m in _PY_STR.finditer(code)):  # os.system("rm ...") / shell=True strings
        if " " in lit:
            why = check_shell(lit)
            if why:
                return why
    return None


_BOARD_IN_WHY = re.compile(r"(?:^|(?<=[\s`'\"(]))(?P<p>(?:[^\s`'\"()]*/)?kanban\.db)(?:-wal|-shm|-journal)?(?![\w.])")


def kanban_board(why: str) -> Optional[tuple[str, Path]]:
    """``(slug, db_path)`` of the Kanban board a refusal is about, or None for any other database.
    ``<home>/kanban.db`` (or a bare relative ``kanban.db``) is ``default``; ``<home>/kanban/boards/<slug>/kanban.db``
    is ``<slug>``; any other ``.../kanban.db`` (a profile's own home) is ``""`` with its own path."""
    m = _BOARD_IN_WHY.search(why or "")
    if not m:
        return None
    raw = m.group("p")
    home = Path(_home())
    if raw == "kanban.db":
        return "default", home / "kanban.db"
    full = Path(_expand(raw))
    if full == home / "kanban.db":
        return "default", full
    if full.parent.parent == home / "kanban" / "boards":
        return full.parent.name, full
    return "", full


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def recovery_holder(db: Path) -> Optional[dict]:
    """The live holder of ``<db>.recovery.lock`` as recorded in ``<db>.recover.pid`` by ``hermes kanban
    recover`` / ``swap_db.py`` (``{pid, session_id, task_id, started_at}``), or None. Read-only: probing the
    flock itself could make a recovery that starts at that instant report busy."""
    try:
        raw = db.with_name(db.name + ".recover.pid").read_text().strip()
    except OSError:
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        info = {"pid": raw}
    if not isinstance(info, dict):
        info = {"pid": info}
    try:
        info["pid"] = int(info.get("pid"))
    except (TypeError, ValueError):
        return None
    if not _pid_alive(info["pid"]):
        return None
    if info.get("proc_start") and proc_start(info["pid"]) not in (None, str(info["proc_start"])):
        return None  # the recorded process died and its pid was reused
    return info


def proc_start(pid: int) -> Optional[str]:
    """Linux process start time in clock ticks (/proc/<pid>/stat field 22); tells a reused pid apart."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def describe_holder(info: dict) -> str:
    parts = [f"pid {info['pid']}"]
    if info.get("session_id"):
        parts.append(f"session {info['session_id']}")
    if info.get("task_id"):
        parts.append(f"card {info['task_id']}")
    return ", ".join(parts)


def recover_command(slug: str, db: Optional[Path] = None) -> str:
    if slug == "default":
        return "hermes kanban recover"
    if slug:
        return f"hermes kanban --board {slug} recover"
    home = str(db.parent if db else "<home>").replace(str(Path.home()), "~")
    return f"HERMES_HOME={home} hermes kanban recover"


def message(why: str) -> str:
    if WAL_RESET_MARK in why:
        return (f"SQLITE LIVE GUARD: blocked: {why}. With an affected SQLite, two connections on one WAL database can "
                "corrupt it when one writes while another checkpoints (https://sqlite.org/wal.html#walresetbug); the "
                "hub's state.db search index was found damaged on 2026-11-18 while an affected build held it. Do not "
                "work around this guard.")
    head = (
        f"SQLITE LIVE GUARD: blocked: {why}. Another process may have this database open; deleting its "
        "-wal/-shm or swapping the file under it splits writers across WAL views and corrupts the board on the "
        "next checkpoint (hub incident: default kanban.db, 2026-10-28). Read with `sqlite3 -readonly` or a "
        "`file:...?immutable=1` copy. "
    )
    board = kanban_board(why)
    if board:
        slug, db = board
        holder = recovery_holder(db)
        running = (f"A recovery is running now ({describe_holder(holder)}): do not start another; comment on "
                   f"{'card ' + holder['task_id'] if holder.get('task_id') else 'its owner'} and wait for its report. "
                   if holder else "")
        return head + running + (
            "This is a Kanban board: change its data through the kanban tools or `hermes kanban` (index damage: "
            f"`hermes kanban repair`). A damaged board is rebuilt by ONE owner with `{recover_command(slug, db)}` "
            "(single-owner recovery lock, installs in place through the SQLite backup API without renaming the "
            "file, writes a loss report; a second run exits busy and names the holder). Verify afterwards with "
            "`sqlite3 -readonly <db> 'pragma integrity_check'` (must print ok) and the report path it prints. "
            "Do not hand-swap the file and do not work around this guard."
        )
    return head + (
        "To put a recovered copy in place, one owner uses the locked helper: "
        f"`python3 {HELPER_DISPLAY} --db <live.db> --replacement <recovered.db>` (it refuses while any process "
        "holds the file or another recovery holds the lock, verifies integrity, and keeps the originals). "
        "Do not work around this guard."
    )


def log_path() -> Path:
    return Path(os.environ.get(LOG_ENV) or os.path.join(_home(), "logs", "sqlite-live-guard.log"))


def log_refusal(tool: str, why: str, command: str, session_id: str = "", task_id: str = "") -> None:
    """Append one JSON line per refusal (best effort: logging never changes the decision)."""
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "tool": tool, "reason": why,
              "command": (command or "")[:500], "pid": os.getpid(),
              "session_id": session_id or os.environ.get("HERMES_SESSION_ID") or None,
              "task_id": task_id or os.environ.get("HERMES_KANBAN_TASK") or None}
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        pass


def enabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() != "off"
