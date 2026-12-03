"""coach agent channel: watch the agent's own tool calls and hand it a short corrective hint.

Invisible to the user. `post_tool_call` feeds `observe()`; `transform_tool_result` calls `take()` and the hint is
attached to the tool result the model is about to read (a `coach_hint` key for JSON results, else an appended
`[coach]` line). `pre_llm_call` (once per user turn) calls `turn_start()`, which resets per-turn counters and
returns any hint that was still pending.

Each rule fires at most once per key per session, so a hint never repeats itself into noise.
The same observer also records the user-channel signals (subagent count, long jobs, Hermes bug signatures)
through the injected `signals` sink (core.SignalStore in production).
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import threading
import uuid
from datetime import datetime, timezone
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


_board_db_files = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "kanban_inventory.py"))["board_db_files"]

_pr_script_spec = importlib.util.spec_from_file_location(
    '_coach_pr_script_reads', Path(__file__).with_name('pr_script_reads.py'))
assert _pr_script_spec and _pr_script_spec.loader
_pr_script_reads = importlib.util.module_from_spec(_pr_script_spec)
_pr_script_spec.loader.exec_module(_pr_script_reads)

REPEAT_FAILS = 3          # same command failing N times -> stop and debug
POLL_WINDOW = 10          # last N tool calls ...
POLL_HITS = 3             # ... with this many sleep/poll calls -> background + notify
CHECKPOINT_TOOLS = 40     # tool calls in one turn without a reply -> summarize
LONG_JOB_S = 600          # a job this long belongs on the board
ASK_CAP = 20000           # chars of the user's request kept for the reply check (a limit can end a long Kanban body)

# Preloaded-skill blocks core puts before the user's own request (agent/skill_commands.py: `hermes -s`, Kanban card
# skills, skills.auto_load, bundles). A Kanban worker with skills gets 20-220 KB of skill text before "# Kanban task",
# so a cap on the raw message keeps only skill text, and skill prose ("read-only probe", "**Plan first**") reads as the
# user's scope limit. Each block ends with its "Load any of these with skill_view(...)" line, or its
# "[Skill directory: ...]" line plus one note line.
_SKILL_PREAMBLE_RE = re.compile(
    r'\A\s*\[IMPORTANT: The (?:user launched this CLI session with the "|"[^"\n]+" skill is auto-loaded)')
_SKILL_BLOCK_END_RE = re.compile(
    r'^(?:Load any of these with skill_view\(name="[^"\n]*"[^\n]*|\[Skill directory: [^\n]*\]\n[^\n]*)$', re.M)


def request_text(message: Any) -> str:
    """The user's own request: `message` minus any preloaded-skill blocks in front of it (unchanged when there are
    none, or when their end can't be found)."""
    msg = message if isinstance(message, str) else ""
    if not _SKILL_PREAMBLE_RE.match(msg):
        return msg
    ends = list(_SKILL_BLOCK_END_RE.finditer(msg))
    rest = msg[ends[-1].end():].strip() if ends else ""
    return rest or msg

HINTS = {
    "repeat_failure": ("The same command has now failed {n} times: `{cmd}`. Stop retrying variations. Reproduce it "
                       "once in isolation, write down one hypothesis for the cause, test that hypothesis, and only "
                       "then change the code (skill: systematic-debugging)."),
    "poll_loop": ("You are polling with sleep/poll calls. Start the job with terminal(background=true, notify=true) "
                  "(or a Kanban card for anything over ~10 min) and end the turn; the completion notice wakes you."),
    "no_checkpoint": ("{n} tool calls this turn and the user has seen no update. Before more tool calls, write a "
                      "short state summary: what is done, what failed, what is next."),
    "live_checkout": ("You just changed the LIVE Hermes checkout ({path}) that running backends execute from. "
                      "Core work goes in a worktree: `~/.hermes/bin/hermes-core-wt new <slug>` -> edit/test/commit "
                      "there -> `hermes-core-wt ship <slug>`. Revert the change in the live tree if you can."),
    "kanban_db_write": ("You just wrote the Kanban board database (kanban.db) by hand with SQL. That skips every "
                        "lifecycle guard (acceptance receipts, run ownership, events). Use the kanban_* tools or "
                        "`hermes kanban` instead. A card whose PR contract can't pass because the repo has no "
                        "required checks completes with kanban_complete metadata.contract_waiver={{\"reason\": "
                        "\"...\"}}; a damaged board is repaired with `hermes kanban recover`."),
    "hub_ssh_heavy": ("You just ran `{what}` on {host} over ssh. Raw ssh skips the hub's CPU admission gate that "
                      "every Kanban claim obeys, so a busy hub gets busier. Suites, reviews and CI waits of a "
                      "published branch go on a pool-worker card (kanban_create with runs_on=[\"pool:worker\"]) or "
                      "`hermes-core-wt test` (it moves to a worker when the hub is over its gate). Keep the hub for "
                      "hub-runtime work: its live board, services or state."),
    "worker_ssh_refused": ("ssh to {host} was refused. That is not \"unreachable\": the hub has no admin SSH to the "
                           "workers by design. Run the command over SSM with `hub-worker-exec <worker-N|all> -- "
                           "<command|script-file>` (add --root for system changes). Don't call a worker unreachable "
                           "or hand the change to a card."),
    "plan_first": ("Plan Before You Build: this is a new build request and the user has not seen a plan yet. Stop "
                   "editing, post the plan (approach, files, how it gets tested) as your reply and end the turn for "
                   "the user's go. Someone else's approval (a reviewer, a cut PR) does not replace it."),
    "empty_wait": ("`{cmd}` exited 0 and printed nothing ({shown}). A wait that printed nothing may have matched "
                   "nothing; check it watched the runs you expect before calling it done. For dispatched GitHub "
                   "runs use github-ci-wait's `wait_for_ci.py --run-id ID --expect ID:JOB=CONCLUSION`, which exits 1 "
                   "on an empty manifest instead of passing."),
    "widget_send": ("{path} is a chat widget that calls hermes.send but {issue}. Widget rules: hermes.send takes at "
                    "most 500 characters and one per second, and returns a Promise of {{ok:true}} or "
                    "{{ok:false,error,retryAfterMs}}: await it, retry after retryAfterMs when throttled, show the "
                    "user any other failure, and send large data in chunks. The frame is sandboxed, so "
                    "localStorage/sessionStorage are unavailable: keep state with yourself (write it into the "
                    "widget's file) and never promise local saving."),
    "cleanup_sweeper": ("You scheduled a recurring cleanup ({what}). That hides a leak. Load five-whys, find the "
                        "producer that failed to clean up (read its session or card if there is no file), fix it "
                        "there and remove this job, unless your reply says why the producer can't be fixed."),
    "metric_split": ("{where} reports {hits} with no split. Name the split and metric with every score (\"1.787 val "
                     "BPB\", \"test acc 91.3%\"), reading it from the source table or README, so the next reader "
                     "doesn't assume one and table a val score beside test baselines. {fix}"),
    "card_claim": ("{where} states {hits} as fact. A fleet-wide claim needs a readback per host, compared with "
                   "GitHub (`git ls-remote`), not a scratch clone's origin. An absence claim needs the trigger read "
                   "first (a workflow's `on:` schedule, a cron's interval): a missing run may be expected. Cite the "
                   "readback in the text or mark the clause unverified. {fix}"),
    "search_cap": ("This GitHub read printed a count of exactly 1000 (`{shown}`). GitHub search (REST search/*, "
                   "GraphQL `search`, `gh search`, `merged:` queries) and Actions run lists stop at 1000 results, and "
                   "`--paginate` ends there without an error, so the list is almost certainly truncated. Before any "
                   "\"none\"/\"all\" claim from it, select `issueCount` (GraphQL) or `total_count` (REST) and split the "
                   "window until each part is under 1000; PRs merged in a window: "
                   "github-ci-wait `scripts/merged_since.py` (exits 3 at the cap)."),
    "gated_dispatch": ("Helper {delegation} is dispatched, not started: its goal makes the work conditional on an "
                       "admission, reservation, slot or pacing hold it has not obtained yet (\"{gate}\"). Until its "
                       "result shows it got one, report it as dispatched and conditional (\"starts only if "
                       "admitted\"), never \"started\" or \"underway\", and say what you will do if it is refused."),
}

# plan_first: a new build ask (a build verb plus a real spec), not a fix/bug report and not already a go.
BUILD_ASK_RE = re.compile(r"\b(build|implement|extend|create|add|make|write|design|develop|set\s+up|scaffold|"
                          r"port|migrate|integrate|new\s+feature)\b", re.I)
FIX_ASK_RE = re.compile(r"\b(fix\w*|bugs?|broken|regression|crash\w*|errors?|exceptions?|traceback|"
                        r"(not|isn'?t|doesn'?t|didn'?t)\s+work\w*|fail\w*|why\s+(is|does|did|was|are))\b", re.I)
GO_ASK_RE = re.compile(r"^\W*(go|go\s+ahead|do\s+it|yes|yep|approved|ship\s+it|lgtm|sounds\s+good|proceed)\b"
                       r"|\b(skip\s+the\s+plan|no\s+plan\s+needed|no\s+need\s+for\s+a\s+plan|just\s+(build|do)\s+it)\b",
                       re.I)
NOT_USER_ASK_RE = re.compile(r"^\s*(\[(System note|IMPORTANT|SYSTEM)|work kanban task\b)", re.I)
OOB_RE = re.compile(r"\[/?OUT-OF-BAND USER MESSAGE[^\]]*\]")
BUILD_ASK_MIN_WORDS = 25
# The rest of ONE simple command after its name, up to the blank before a later word of it: no ; & | or newline
# in between, except a backslash-newline, which continues the command. A bare newline ends the command: the line
# `x=$(git -C ~/.hermes/hermes-agent rev-parse HEAD)` followed by the line `rm -f out.txt` is not `git rm`.
SAME_COMMAND = r"(?:[^;&|\n]|\\\n)*?(?:[ \t]|\\\n)"
GIT_EDIT_RE = re.compile(r"\bgit\b" + SAME_COMMAND + r"(commit|worktree[ \t]+add|apply|am|cherry-pick)(?![-\w])")
INPLACE_RE = re.compile(r"\bsed\s+-i\b|\bperl\s+-pi\b")


def is_build_ask(text: Any) -> bool:
    """True for a user message that asks for a new build with a substantial spec (the Plan Before You Build case)."""
    if not isinstance(text, str):
        return False
    t = OOB_RE.sub(" ", text).strip()
    if not t or NOT_USER_ASK_RE.match(t) or GO_ASK_RE.search(t) or FIX_ASK_RE.search(t):
        return False
    return bool(BUILD_ASK_RE.search(t)) and len(t.split()) >= BUILD_ASK_MIN_WORDS


def _scratch_roots() -> list[str]:
    """Where edits are probes or plan drafts, not implementation. `COACH_SCRATCH_ROOTS` (os.pathsep list) replaces
    the defaults; $TMPDIR always counts."""
    env = os.environ.get("COACH_SCRATCH_ROOTS")
    roots = ([r for r in env.split(os.pathsep) if r] if env is not None else
             ["/tmp", "/private/tmp", "/var/folders", str(Path.home() / ".hermes" / "cache"),
              str(Path.home() / ".hermes" / "plans")])
    if os.environ.get("TMPDIR"):
        roots.append(os.environ["TMPDIR"].rstrip("/"))
    out = []
    for r in roots:
        try:
            out.append(str(Path(r).expanduser().resolve()))
        except Exception:
            out.append(r)
    return out


def _is_scratch(p: str) -> bool:
    return any(_inside(p, r) for r in _scratch_roots())


def _in_git_repo(p: str) -> bool:
    try:
        cur = Path(p).expanduser().resolve()
    except Exception:
        return False
    for d in [cur, *cur.parents]:
        if (d / ".git").exists():
            return True
    return False


_PATH_JOIN = {"os.path.join", "posixpath.join"}
_PATH_CTOR = {"Path", "PurePath", "PosixPath", "pathlib.Path", "pathlib.PurePath", "pathlib.PosixPath",
              "pathlib.PurePosixPath"}
_PATH_SAME = {"str", "os.fspath", "os.path.expanduser", "os.path.abspath", "os.path.normpath", "os.path.realpath"}
_PATH_METHODS = {"expanduser", "resolve", "absolute", "as_posix"}
# Native (non-hermes_tools) writes inside execute_code.
_OPEN_FUNCS = {"open", "io.open", "builtins.open", "codecs.open"}
_PATH_WRITE_METHODS = {"write_text", "write_bytes", "mkdir", "touch"}
_DEST_FUNCS = {"shutil.copy": (1,), "shutil.copy2": (1,), "shutil.copyfile": (1,), "shutil.copytree": (1,),
               "shutil.copymode": (1,), "shutil.copystat": (1,), "shutil.move": (0, 1),
               "os.rename": (0, 1), "os.replace": (0, 1)}


def _execute_file_change(code: str) -> bool:
    """Inspect helper calls without running Python.

    Each path/command argument is evaluated to its statically known value: fully known, or only a known leading
    prefix (the left side of `+`, an f-string head, the first arguments of os.path.join / Path(...) / `/`,
    expanduser of a literal, a loop over string literals). A write_file/patch whose known prefix is outside scratch
    is a project edit even when the tail is dynamic (`write_file(R + k, v)` in a loop); a prefix inside scratch is
    a probe. A path with no static prefix at all (a function's return value, an unknown variable) is not inferred:
    no evidence either way, so it stays quiet rather than guess. Comments, content strings and uncalled
    declarations never count."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    aliases = {name: name for name in ("write_file", "patch", "terminal")}
    modules = {"hermes_tools"}
    imported: dict[str, str] = {}  # local name -> dotted origin (os.path, pathlib.Path, ...)
    env: dict[str, tuple[str, bool]] = {}  # name -> (known text or prefix, complete?)

    def dotted(node) -> Optional[str]:
        if isinstance(node, ast.Name):
            return imported.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = dotted(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    def cat(left, right, sep=""):
        """Concatenate two evaluated parts; stop at the first unknown/partial piece."""
        if left is None:
            return None
        if not left[1]:
            return left
        head = left[0].rstrip("/") + "/" if sep else left[0]
        if right is None:
            return (head, False) if head else None
        if sep and right[0].startswith("/"):
            return right
        return head + right[0], right[1]

    def joined(parts):
        acc = None
        for part in parts:
            v = val(part)
            acc = v if acc is None else cat(acc, v, "/")
            if acc is None or not acc[1]:
                return acc
        return acc

    def val(node) -> Optional[tuple[str, bool]]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, True
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            return cat(val(node.left), val(node.right), "/" if isinstance(node.op, ast.Div) else "")
        if isinstance(node, ast.JoinedStr):
            acc: Optional[tuple[str, bool]] = ("", True)
            for p in node.values:
                part = val(p.value) if isinstance(p, ast.FormattedValue) and not p.format_spec else (
                    val(p) if not isinstance(p, ast.FormattedValue) else None)
                acc = cat(acc, part)
                if acc is None or not acc[1]:
                    break
            return acc if acc and acc[0] else None
        if isinstance(node, ast.Call):
            fn = dotted(node.func)
            if fn in _PATH_JOIN or fn in _PATH_CTOR:
                return joined(node.args) if node.args else None
            if fn in _PATH_SAME and node.args:
                v = val(node.args[0])
                return (os.path.expanduser(v[0]), v[1]) if v else None
            if fn in ("Path.home", "pathlib.Path.home"):
                return str(Path.home()), True
            if fn in ("tempfile.gettempdir",):
                import tempfile
                return tempfile.gettempdir(), True
            if fn in ("os.getenv", "os.environ.get") and node.args:
                key = val(node.args[0])
                return (os.environ[key[0]], True) if key and key[1] and os.environ.get(key[0]) else None
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in _PATH_METHODS:
                    v = val(node.func.value)
                    return (os.path.expanduser(v[0]), v[1]) if v else None
                if node.func.attr == "joinpath":
                    return joined([node.func.value, *node.args])
        if (isinstance(node, ast.Subscript) and dotted(node.value) == "os.environ"):
            key = val(node.slice)
            return (os.environ[key[0]], True) if key and key[1] and os.environ.get(key[0]) else None
        return None

    def names(target) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            return [n for t in target.elts for n in names(t)]
        return []

    def bind(target, value):
        for n in names(target):
            env.pop(n, None)
        if isinstance(target, ast.Name) and value is not None:
            env[target.id] = value

    def loop_value(it):
        """A loop over string literals binds its variable to their common prefix."""
        if isinstance(it, (ast.List, ast.Tuple, ast.Set)):
            vals = [val(e) for e in it.elts]
            if vals and all(v is not None and v[1] for v in vals):
                texts = [v[0] for v in vals]
                if len(set(texts)) == 1:
                    return texts[0], True
                pre = os.path.commonprefix(texts)
                return (pre, False) if pre else None
        return None

    class Calls(ast.NodeVisitor):
        changed = False

        def visit_ImportFrom(self, node):
            for name in node.names:
                local = name.asname or name.name
                if node.module == "hermes_tools":
                    aliases[local] = name.name
                elif node.module:
                    imported[local] = f"{node.module}.{name.name}"

        def visit_Import(self, node):
            for name in node.names:
                if name.name == "hermes_tools":
                    modules.add(name.asname or name.name)
                elif name.asname:
                    imported[name.asname] = name.name

        def visit_Assign(self, node):
            self.visit(node.value)
            value = val(node.value)
            for target in node.targets:
                bind(target, value)

        def visit_AnnAssign(self, node):
            if node.value is not None:
                self.visit(node.value)
                bind(node.target, val(node.value))

        def visit_For(self, node):
            self.visit(node.iter)
            bind(node.target, loop_value(node.iter))
            for stmt in node.body + node.orelse:
                self.visit(stmt)

        def visit_Call(self, node):
            name = aliases.get(node.func.id) if isinstance(node.func, ast.Name) else None
            if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in modules):
                name = node.func.attr
            if name in ("write_file", "patch", "terminal"):
                key = "command" if name == "terminal" else "path"
                values = {kw.arg: val(kw.value) for kw in node.keywords if kw.arg}
                if key not in values and node.args:
                    values[key] = val(node.args[0])
                got = values.get(key)
                args = {k: v[0] for k, v in values.items() if v is not None and v[1]}
                if got is not None and got[0]:
                    # A partial path is classified by its known prefix; a partial command by its known head.
                    args[key] = got[0]
                    if is_file_change(name, args):
                        self.changed = True
            if self.native_write(node):
                self.changed = True
            self.generic_visit(node)

        def native_write(self, node) -> bool:
            """open(path, w/a/x/+), Path(...).write_text/write_bytes/mkdir/touch/open(mode), shutil.copy*/move and
            os.rename/replace. Same known-prefix evaluation and scratch policy as write_file; reads stay quiet."""
            def outside_scratch(expr) -> bool:
                v = val(expr)
                return bool(v and v[0]) and not _is_scratch(os.path.expanduser(v[0]))

            def writes(mode_node) -> bool:
                m = val(mode_node) if mode_node is not None else None
                return bool(m and m[1] and set(m[0]) & set("wax+"))

            def kwarg(name):
                return next((kw.value for kw in node.keywords if kw.arg == name), None)

            fn = dotted(node.func)
            if fn in _OPEN_FUNCS and node.args:
                mode = node.args[1] if len(node.args) > 1 else kwarg("mode")
                return writes(mode) and outside_scratch(node.args[0])
            if fn in _DEST_FUNCS:
                idx = _DEST_FUNCS[fn]
                args = [node.args[i] for i in idx if i < len(node.args)]
                return any(outside_scratch(a) for a in args)
            if isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in _PATH_WRITE_METHODS:
                    return outside_scratch(node.func.value)
                if attr == "open":
                    mode = node.args[0] if node.args else kwarg("mode")
                    return writes(mode) and outside_scratch(node.func.value)
            return False

        # A declaration alone doesn't run its body. Dynamic helper/function dispatch is not inferred.
        def visit_FunctionDef(self, node: ast.AST):
            pass

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef
        visit_Lambda = visit_FunctionDef

    visitor = Calls()
    visitor.visit(tree)
    return visitor.changed


def is_file_change(tool: str, args: Any) -> bool:
    """A call that changes project files: write_file/patch outside scratch, or a terminal git commit / worktree add /
    in-place edit / output redirect into a git repo, including helper calls inside execute_code.
    Reads, tests and scratch probes don't count."""
    a = args if isinstance(args, dict) else {}
    if tool == "execute_code":
        return _execute_file_change(str(a.get("code") or ""))
    if tool in ("write_file", "patch"):
        p = str(a.get("path") or "")
        return bool(p) and not _is_scratch(p)
    if tool != "terminal":
        return False
    cmd = shell_code(str(a.get("command") or ""))
    wd = str(a.get("workdir") or "")
    for m in list(GIT_EDIT_RE.finditer(cmd)) + list(INPLACE_RE.finditer(cmd)):
        g = GIT_C_RE.match(_segment(cmd, m.start()))
        d = _target_dir(cmd, m.start(), g.group(1) if g else "", wd)
        if d is None or not _is_scratch(d):
            return True
    for m in REDIRECT_RE.finditer(cmd):
        target = m.group(1).strip("\"'")
        if not target or target.startswith(("&", "$")) or target.startswith("/dev/"):
            continue
        t = os.path.expanduser(target)
        if not os.path.isabs(t):
            base = _target_dir(cmd, m.start(), "", wd)
            if not base:
                continue
            t = os.path.join(base, t)
        if not _is_scratch(t) and _in_git_repo(os.path.dirname(t) or t):
            return True
    return False

SLEEP_RE = re.compile(r"\bsleep\s+(\d+(?:\.\d+)?)")
LOOP_SLEEP_RE = re.compile(r"\b(while|until|for)\b[^\n]*?(;|\n|\bdo\b)[\s\S]*?\bsleep\s+\d", re.I)
WATCH_RE = re.compile(r"(^|[;&|]\s*)watch\s+-n")
# The mutating word must start after whitespace: glued to a revision, path or option value it is an argument
# (`cat-file -e "$sha^{commit}"`, `show HEAD:docs/checkout.md`, `--grep=merge`), not a subcommand.
GIT_MUTATE_RE = re.compile(r"\bgit\b" + SAME_COMMAND +
                           r"(commit|pull|reset|checkout|switch|merge|rebase|stash|am|apply|cherry-pick)\b(?!-)")
FILE_MUTATE_RE = re.compile(r"(\bsed\s+-i\b|\bperl\s+-pi\b|\bnpm\s+run\s+(pack|build)\b|\bhermes\s+desktop\b.*--build)")
# Output redirects: `>`, `>>`, `>|`, `N>`, `&>`. The target group is either an fd dup (`&1`, `&2`, `&-`) or a path.
REDIRECT_RE = re.compile(r"""(?<![-=<>])(?:&|\d*)>>?\|?\s*(&[\d-]*|"[^"]*"|'[^']*'|[^\s;&|()<>]+)""")
CD_RE = re.compile(r"""(?:^|[;&|(\n'"]\s*)cd\s+("[^"]*"|'[^']*'|[^\s;&|()'"]+)""")
GIT_C_RE = re.compile(r"""^git\s+-C\s+("[^"]*"|'[^']*'|\S+)""")
HERMES_INFRA_TOOLS = {
    "cross_session", "delegate_task", "session_search", "memory", "skill_manage", "skill_view", "cronjob",
    "process_manage", "send_message", "todo", "clarify", "tool_search", "tool_describe", "tool_call",
} | {f"kanban_{v}" for v in ("create", "show", "complete", "block", "comment", "heartbeat", "link",
                              "request_review", "request_changes", "attach", "attach_url", "attachments")}
TRACE_HERMES_RE = re.compile(r'File "[^"]*(hermes-agent|hermes_cli|tui_gateway|/agent/|/tools/|/gateway/)[^"]*\.py"')
EXC_NAME_RE = re.compile(r"^[A-Z][A-Za-z]+(Error|Exception)$")


def default_live_checkout() -> Optional[Path]:
    env = os.environ.get("COACH_LIVE_CHECKOUT")
    if env:
        return Path(env).expanduser().resolve()
    try:
        import hermes_cli  # type: ignore
        root = Path(hermes_cli.__file__).resolve().parents[1]
        return root if (root / ".git").exists() else None
    except Exception:
        return None


def _norm_cmd(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _as_dict(result: Any) -> Optional[dict]:
    if isinstance(result, dict):
        return result
    if isinstance(result, str) and result.lstrip().startswith("{"):
        try:
            d = json.loads(result)
            return d if isinstance(d, dict) else None
        except Exception:
            return None
    return None


# A Kanban call refused because the board couldn't be read (core's "corrupt" refusal, PR #125's unreliable view).
KANBAN_DB_DOWN = re.compile(r"Refusing to open corrupt kanban DB|attached to a deleted WAL/SHM generation"
                            r"|integrity probe disagrees with an independent process|KanbanDbUnreliableViewError")


def is_kanban_call(tool: str, args: Any) -> bool:
    name = (tool or "").rsplit("__", 1)[-1]
    if name == "tool_call":  # deferred kanban tools go through the tool_call bridge
        return "kanban_" in json.dumps(args, default=str)
    return name.startswith("kanban_")


# agent-1f57a3258a: a sleeping MacBook made cross_task fail 3x with `"retryable": true` and "the gateway was
# unavailable ... Retry in a few minutes", and self_heal's repeat-failure rule filed it as an agent defect. The turn log
# keeps 120 chars of a result, which cuts both the flag and the cause, so the error line carries this mark (decided on
# the whole result) and self_heal.repeated_tool_error skips marked lines. Keep the text in step with self_heal.py.
GATEWAY_DOWN_MARK = "(retryable: gateway unavailable)"
GATEWAY_DOWN_RE = re.compile(r"RemoteBackendDownError|is down \(connect failed|the gateway was unavailable")


def gateway_down_result(result: Any) -> bool:
    """A tool result that says it is retryable because a remote gateway is temporarily unreachable."""
    d = _as_dict(result)
    if not d or d.get("retryable") is not True:
        return False
    return bool(GATEWAY_DOWN_RE.search(" ".join(str(d.get(k) or "") for k in ("error", "message", "detail"))))


def failed(tool: str, result: Any, status: Optional[str]) -> bool:
    if status in ("error", "timeout"):
        return True
    d = _as_dict(result)
    if not d:
        return False
    if tool == "terminal":
        code = d.get("exit_code")
        return code not in (None, 0)
    if tool == "execute_code":
        return bool(d.get("error")) or d.get("status") == "error"
    return d.get("success") is False or bool(d.get("error"))


def command_key(tool: str, args: dict) -> str:
    if tool == "terminal":
        return "terminal:" + _norm_cmd(str(args.get("command") or ""))[:400]
    if tool == "execute_code":
        return "execute_code:" + hashlib.sha1(str(args.get("code") or "").encode()).hexdigest()[:12]
    try:
        blob = json.dumps(args, sort_keys=True, default=str)[:400]
    except Exception:
        blob = str(args)[:400]
    return f"{tool}:{blob}"


EMPTY_WAIT_CMD = re.compile(r"wait", re.I)
EMPTY_OUTPUTS = {"", "{}", "[]", "None", "null"}


def empty_wait(tool: str, args: dict, result: Any) -> Optional[tuple[str, str, str]]:
    """(key, command, shown output) when a finished wait job exited 0 with empty output, else None.

    A hand-written CI waiter that matched zero runs exited 0 at once printing `{}` (process_manage wait result,
    agent-829ab754ac); exit 0 read as acceptance. Only commands containing "wait" count, so ordinary quiet
    commands (`ls`, `make`) stay silent. terminal: the call's own command; process_manage: the job's command."""
    d = _as_dict(result)
    if not d or d.get("exit_code") != 0:
        return None
    if tool == "terminal":
        cmd = str(args.get("command") or "")
        if args.get("background"):  # the start notice, not the job's end
            return None
        key = "terminal:" + _norm_cmd(cmd)[:200]
    elif tool == "process_manage":
        if d.get("status") not in ("exited", "completed", "done", None) or "command" not in d:
            return None
        cmd = str(d.get("command") or "")
        key = "proc:" + str(args.get("session_id") or d.get("session_id") or cmd[:200])
    else:
        return None
    if not EMPTY_WAIT_CMD.search(cmd):
        return None
    out = str(d.get("output") if d.get("output") is not None else "").strip()
    if out not in EMPTY_OUTPUTS:
        return None
    return key, cmd, (f"output `{out}`" if out else "empty output")


def is_poll(tool: str, args: dict) -> bool:
    if tool == "terminal":
        cmd = str(args.get("command") or "")
        m = SLEEP_RE.search(cmd)
        return bool((m and float(m.group(1)) >= 2) or WATCH_RE.search(cmd))
    if tool == "process_manage":
        return str(args.get("action") or "") in ("poll", "log", "status")
    return False


def is_poll_loop(tool: str, args: dict) -> bool:
    return tool == "terminal" and bool(LOOP_SLEEP_RE.search(str(args.get("command") or "")))


def _inside(p: str, root: str) -> bool:
    try:
        rp = str(Path(p).expanduser().resolve())
    except Exception:
        rp = p
    return rp == root or rp.startswith(root + os.sep)


HEREDOC_RE = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_][\w-]*)\1""")
SHELL_RUNNER_RE = re.compile(r"""(?:^|[\s;&|(])(?:(?:ba|z|da)?sh|eval)(?:\s+-\w*c\w*)?\s*$""")
# Runner word plus one -*c* flag. The pattern is end-anchored, so searching the
# whole prefix on every quote is quadratic in command length.
_SHELL_RUNNER_TAIL = 64
_SHELL_WS = re.compile(r"\s")
_SHELL_RUNNER_SEP = re.compile(r"[\s;&|(]")
HOME_VAR_RE = re.compile(r"\$\{HOME\}|\$HOME\b")


def _prefix_is_shell_runner(cmd: str, start: int) -> bool:
    """True when SHELL_RUNNER_RE matches cmd[:start], inspecting only the suffix.

    The pattern is end-anchored, so the whole prefix does not need to be scanned.
    Trailing whitespace is skipped first (it is the pattern's trailing space), then
    only a bounded tail is tested. A match that begins on a sliced boundary is
    kept when that boundary is a separator, or when the character just before
    the slice is a separator. Otherwise the slice cut a longer word.
    """
    i = start
    while i > 0 and _SHELL_WS.match(cmd[i - 1]):
        i -= 1
    lo = max(0, i - _SHELL_RUNNER_TAIL)
    match = SHELL_RUNNER_RE.search(cmd[lo:i])
    if match is None:
        return False
    if lo == 0 or match.start() > 0:
        return True
    # The match starts on the sliced boundary. A separator there is real. A
    # start-anchor match is real only when the character just before the slice
    # is a separator; otherwise the slice cut a longer word (notbash -> bash).
    if _SHELL_RUNNER_SEP.match(cmd[lo]):
        return True
    return _SHELL_RUNNER_SEP.match(cmd[lo - 1]) is not None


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


def _mask_quoted(cmd: str) -> str:
    """Mask shell data without shifting offsets, retaining nested command substitutions.

    Single-token paths and scripts passed to shell runners retain their existing treatment.
    Quotes inside $(...) / backticks start fresh contexts, even in double-quoted strings.
    Arithmetic operators are data; nested command substitutions still execute. Incomplete
    quotes/substitutions and excessively deep nesting are masked through the end.
    """
    out = list(cmd)
    limit = len(cmd)

    def mask(start: int, end: int) -> None:
        out[start:end] = "_" * (end - start)

    def substitution(start: int, level: int) -> int:
        # Arithmetic operators are data, but nested command substitutions still execute.
        arithmetic = cmd.startswith("$((", start)
        body = start + (3 if arithmetic else 2)
        if arithmetic:
            mask(start, body)
        end = code(body, ")", depth=1 if arithmetic else 0, data=arithmetic, level=level + 1)
        if end == limit and (not cmd or cmd[end - 1] != ")"):
            mask(start, end)  # Incomplete substitutions must not leak apparent code.
        return end

    def quoted(start: int, level: int, ansi: bool = False) -> int:
        quote = cmd[start]
        i = start + 1
        while i < limit:
            ch = cmd[i]
            if ch == quote:
                end = i + 1
                body = cmd[start + 1:i]
                # Preserve the existing single-token path and shell-script exceptions.
                if _prefix_is_shell_runner(cmd, start):
                    # Scan the script independently: its outer quotes are transport syntax.
                    out[start + 1:i] = _mask_quoted(body)
                elif not re.search(r"[\s><;&|()`\\]", body):
                    out[start + 1:i] = body
                return end
            if (quote == '"' or ansi) and ch == "\\":
                mask(i, min(i + 2, limit))
                i += 2
            elif quote == '"' and cmd.startswith("$(", i):
                i = substitution(i, level)
            elif quote == '"' and ch == "`":
                i = code(i + 1, "`", level=level + 1)
            else:
                mask(i, i + 1)
                i += 1
        mask(start, limit)
        return limit

    def code(start: int, stop: str = "", depth: int = 0, data: bool = False, level: int = 0) -> int:
        if level >= 64:
            mask(start, limit)
            return limit
        i = start
        while i < limit:
            ch = cmd[i]
            if ch == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|()"):
                end = cmd.find("\n", i)
                end = end if end >= 0 else limit
                mask(i, end)
                i = end
            elif ch == "\\":
                if data:
                    mask(i, min(i + 2, limit))
                i += 2
            elif cmd.startswith("$(", i):
                i = substitution(i, level)
            elif cmd.startswith("$'", i):
                i = quoted(i + 1, level + 1, ansi=True)
            elif ch in "\"'":
                i = quoted(i, level + 1)
            elif ch == stop and depth == 0:
                if data:
                    mask(i, i + 1)
                return i + 1
            elif ch == "`":
                i = code(i + 1, "`", level=level + 1)
            else:
                if data:
                    mask(i, i + 1)
                if stop == ")":
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                i += 1
        return limit

    try:
        code(0)
    except RecursionError:
        # Shell-runner strings recurse through _mask_quoted too; malformed input is data.
        mask(0, limit)
    return "".join(out)


def shell_code(cmd: str) -> str:
    """The parts of a terminal command the shell executes: $HOME expanded, heredoc bodies and quoted data blanked."""
    cmd = HOME_VAR_RE.sub(lambda _: str(Path.home()), cmd or "")
    cmd = re.sub(r"(?m)^[ \t]*#.*$", "", cmd)  # whole-line comments are notes, not commands
    return _mask_quoted(_split_heredocs(cmd)[0])


def redirect_writes_into(cmd: str, workdir: str, root: str) -> bool:
    """True when a shell output redirect in `cmd` writes a file inside `root`.

    fd dups (`2>&1`, `>&2`) never count; path targets count only when they resolve into the tree.
    Relative targets resolve against the last `cd` before the redirect, else `workdir`; with neither
    the cwd is unknown, so they don't count.
    """
    for m in REDIRECT_RE.finditer(cmd):
        target = m.group(1).strip("\"'")
        if not target or target.startswith("&") or target.startswith("$"):
            continue  # fd dup, or an unexpanded variable like $TMPDIR/x (never the live tree; $HOME is pre-expanded)
        t = os.path.expanduser(target)
        if not os.path.isabs(t):
            cds = [c.group(1).strip("\"'") for c in CD_RE.finditer(cmd[:m.start()])]
            base = os.path.expanduser(cds[-1]) if cds else (os.path.expanduser(workdir) if workdir else "")
            if base and not os.path.isabs(base) and workdir:
                base = os.path.join(os.path.expanduser(workdir), base)
            if not base or not os.path.isabs(base):
                continue
            t = os.path.join(base, t)
        if _inside(t, root):
            return True
    return False


KANBAN_DB_RE = re.compile(r"kanban[\w./-]*\.db\b|\bkanban\.db\b", re.I)
KANBAN_SQL_WRITE_RE = re.compile(r"\b(UPDATE\s+(tasks|task_runs|task_events)\b|INSERT\s+(OR\s+\w+\s+)?INTO\s+"
                                 r"(tasks|task_runs|task_events)\b|DELETE\s+FROM\s+(tasks|task_runs|task_events)\b)",
                                 re.I)


_WIDGET_FILE_RE = re.compile(r"\.(?:html?|xhtml)$", re.I)
_WIDGET_SEND_RE = re.compile(r"\bhermes\.send\s*\(")
_WIDGET_STORAGE_RE = re.compile(r"\b(?:localStorage|sessionStorage)\b")


def widget_send_issue(tool: str, args: dict) -> Optional[tuple[str, str]]:
    """(path, issue) when a write_file/patch to an .html file calls hermes.send( and either never reads a call's
    result (no `await`/`return` just before it and no `.then(` soon after) or uses localStorage/sessionStorage;
    else None (desktop-13785ebc41). data-hermes-send attributes alone never count: they are fire-and-forget by
    design, and the frame now shows their refusals itself."""
    if tool == "write_file":
        text = str(args.get("content") or "")
    elif tool == "patch":
        text = str(args.get("new_string") or "")
    else:
        return None
    path = str(args.get("path") or "")
    if not _WIDGET_FILE_RE.search(path) or not _WIDGET_SEND_RE.search(text):
        return None
    for m in _WIDGET_SEND_RE.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        before = re.sub(r"window\.$", "", before.rstrip())
        if re.search(r"\b(?:await|return)\s*$", before) or ".then(" in text[m.end():m.end() + 400]:
            continue
        return Path(path).name, "never reads its {ok} result, so a refused send fails silently"
    if _WIDGET_STORAGE_RE.search(text):
        return Path(path).name, "relies on localStorage/sessionStorage, which the sandboxed frame blocks"
    return None


def writes_kanban_db(tool: str, args: dict) -> bool:
    """True when a terminal command or execute_code script runs a write against kanban.db's task tables
    (UPDATE/INSERT/DELETE on tasks, task_runs, task_events). Reads (SELECT) never count."""
    if tool == "terminal":
        text = str(args.get("command") or "")
    elif tool == "execute_code":
        text = str(args.get("code") or "")
    else:
        return False
    return bool(KANBAN_DB_RE.search(text) and KANBAN_SQL_WRITE_RE.search(text))


# ---- cleanup_sweeper (self-heal agent-a5ac5f1cac) --------------------------------------------------------------------
# Asked about 6 stray "Latency probe check" chats, an agent added `*/5 * * * * hermes sessions archive --title
# "Latency probe"` to the hub crontab and called it fixed; the real cause was a test harness that never deleted its
# chats. A successful call that schedules a RECURRING job (crontab write, cron.d file, cronjob_manage create/update,
# systemd timer or `systemd-run --on-*`, launchd plist with an interval) whose command archives/deletes/kills gets a
# once-per-session hint to fix the producer instead. One-off cleanups, `crontab -l`, crontab removals (no cron line in
# the call), one-shot cronjobs and failed calls stay quiet.
CLEANUP_VERB_RE = re.compile(r"(?<![\w.])-?(?:archive|delete|remove|rm|rmdir|unlink|prune|pkill|kill|killall|"
                             r"clean(?:up)?|purge|sweep)(?!\w)", re.I)
CRONTAB_WRITE_RE = re.compile(r"(?<![\w/.-])crontab\b(?![ \t]+-[lre]\b)|/etc/cron\.(?:d|hourly|daily|weekly|monthly)/")
CRON_LINE_RE = re.compile(r"(?:@(?:reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)|"
                          r"(?:[\d*/,-]+[ \t]+){4}[\d*/,A-Za-z-]+)[ \t]+([^\n'\"]+)")
SYSTEMD_RUN_TIMER_RE = re.compile(r"\bsystemd-run\b[^\n;&|]*?--on-(?:calendar|active|boot|startup|unit-active|"
                                  r"unit-inactive)\b([^\n;&|]*)")
TIMER_ENABLE_RE = re.compile(r"\bsystemctl\b[^\n;&|]*?\b(?:enable|start|restart|reenable)\b[^\n;&|]*")
TIMER_NAME_RE = re.compile(r"([\w@.-]+)\.timer\b")
SERVICE_EXEC_RE = re.compile(r"([\w@.-]+)\.service\b|^\s*ExecStart(?:Pre|Post)?=([^\n]*)", re.M)
PLIST_PROGRAM_RE = re.compile(r"<key>\s*Program(?:Arguments)?\s*</key>\s*(<array>.*?</array>|<string>.*?</string>)",
                              re.S)
PLIST_INTERVAL_RE = re.compile(r"<key>\s*Start(?:Calendar)?Interval\s*</key>")
CRONJOB_TOOLS = {"cronjob", "cronjob_manage"}
ONE_SHOT_SCHEDULE_RE = re.compile(r"^\s*(?:in\s|\d{4}-\d\d-\d\d)", re.I)


def _cleanup_units(text: str, path: str = "") -> set:
    """Service units whose ExecStart cleans up, written in this text (a heredoc, or a write_file of path)."""
    units, current = set(), None
    if path.endswith(".service"):
        current = os.path.basename(path)[:-len(".service")]
    for m in SERVICE_EXEC_RE.finditer(text):
        if m.group(1):
            current = m.group(1)
        elif current and CLEANUP_VERB_RE.search(m.group(2) or ""):
            units.add(current)
    return units


def _plist_cleanup(text: str) -> bool:
    if not PLIST_INTERVAL_RE.search(text):
        return False
    return any(CLEANUP_VERB_RE.search(re.sub(r"<[^>]+>", " ", m.group(1))) for m in PLIST_PROGRAM_RE.finditer(text))


def _one_cleanup_sweeper(name: str, a: dict, units: set) -> Optional[str]:
    if name in CRONJOB_TOOLS:
        if str(a.get("action") or "").lower() not in ("create", "update", "edit"):
            return None
        sched = str(a.get("schedule") or "")
        if (sched and ONE_SHOT_SCHEDULE_RE.search(sched)) or a.get("repeat") == 1:
            return None
        body = " ".join(str(a.get(k) or "") for k in ("prompt", "script"))
        return f"{name} {a.get('action')}" if CLEANUP_VERB_RE.search(body) else None
    if name in ("write_file", "patch"):
        path = str(a.get("path") or "")
        text = str(a.get("content") or a.get("new_string") or "")
        if path.endswith(".plist") and _plist_cleanup(text):
            return f"launchd {os.path.basename(path)}"
        units.update(_cleanup_units(text, path))
        return None
    if name != "terminal":
        return None
    cmd = str(a.get("command") or "")
    units.update(_cleanup_units(cmd))
    if CRONTAB_WRITE_RE.search(cmd):
        for m in CRON_LINE_RE.finditer(cmd):
            if CLEANUP_VERB_RE.search(m.group(1)):
                return "cron: " + m.group(0).strip()[:80]
    for m in SYSTEMD_RUN_TIMER_RE.finditer(cmd):
        if CLEANUP_VERB_RE.search(m.group(1)):
            return "systemd-run timer"
    for m in TIMER_ENABLE_RE.finditer(cmd):
        for t in TIMER_NAME_RE.findall(m.group(0)):
            if t in units:
                return f"systemd {t}.timer"
    if ".plist" in cmd and _plist_cleanup(cmd):
        return "launchd plist"
    return None


def cleanup_sweeper(tool: str, args: Any, result: Any = None, status: Optional[str] = None,
                    units: Optional[set] = None) -> Optional[str]:
    """What recurring cleanup job this successful call scheduled, or None. `units` collects cleanup service units
    written so far in the session, so a timer enabled in a later call still counts."""
    base = (tool or "").rsplit("__", 1)[-1]
    if failed(base, result, status):
        return None
    units = set() if units is None else units
    a = args if isinstance(args, dict) else {}
    if base == "tool_call":
        calls = [c for c in (a.get("calls") or []) if isinstance(c, dict)]
        pairs = [(str(c.get("name") or "").rsplit("__", 1)[-1], c.get("arguments") or c.get("args") or {})
                 for c in calls]
    else:
        pairs = [(base, a)]
    for name, ca in pairs:
        hit = _one_cleanup_sweeper(name, ca if isinstance(ca, dict) else {}, units)
        if hit:
            return hit
    return None


# ---- metric_split (agent-05bb25439d) --------------------------------------------------------------------------------
# A handoff ("reaches 1.787±0.009 BPB") with no split let the reader assume test and table a val score beside test
# baselines. A metric number (BPB, perplexity, accuracy, loss) whose clause names no split gets a hint, never a refusal.
# a score is a decimal or a percentage ("0 rows", "3 seeds", "$2.572" are not)
_MS_NUM = r"(?<![\w$€£.])(?:\d+\.\d+%?|\d+%)(?:\s*(?:±|\+/-|\+-)\s*\d+(?:\.\d+)?%?)?(?![\w.]*\d)"
_MS_METRIC = r"(?:bpb|bits[- ]per[- ]byte|perplexity|ppl|accuracy|acc|loss)"
METRIC_AFTER_RE = re.compile(rf"({_MS_NUM})\s*{_MS_METRIC}\b", re.I)
METRIC_BEFORE_RE = re.compile(rf"\b{_MS_METRIC}\s*(?:=|:|of|is|at|\s)\s*({_MS_NUM})", re.I)
METRIC_SPLIT_RE = re.compile(r"\b(?:val|valid|validation|dev|test|testing|train|training|held[- ]?out|eval)\b", re.I)
# a clause ends at a sentence stop (not a decimal point), a semicolon, a newline or a table cell
METRIC_CLAUSE_RE = re.compile(r"(?<!\d)\.(?!\d)|[;!?\n|]")
METRIC_SPLIT_TOOLS = {"kanban_complete": ("summary", "result"), "kanban_comment": ("body",),
                      "kanban_create": ("title", "body")}


# Rules whose hint asks the agent to correct an earlier message ("correct it in your next message", "post a corrected
# comment"). The correction it then writes reads as a self-admission to self-heal's turn-end audit, which filed one
# as a new defect (agent-9c2de0075e): delivered requests are shown to that audit (self_heal.COACHED_SECTION).
CORRECTION_RULES = frozenset({"metric_split", "card_claim"})


def bare_metrics(text: Any) -> list[str]:
    """Metric numbers in `text` whose clause names no split (val/test/train...), as written ("1.787±0.009 BPB")."""
    if not isinstance(text, str) or not text:
        return []
    out: list[str] = []
    for clause in METRIC_CLAUSE_RE.split(text):
        if METRIC_SPLIT_RE.search(clause):
            continue
        for rx in (METRIC_AFTER_RE, METRIC_BEFORE_RE):
            for m in rx.finditer(clause):
                shown = " ".join(m.group(0).split())
                if shown not in out:
                    out.append(shown)
    return out


def metric_split_texts(tool: str, args: Any) -> list[str]:
    """The human-readable handoff text of a kanban_complete/comment/create call (direct or via tool_call)."""
    calls = [((tool or "").rsplit("__", 1)[-1], args)]
    if calls[0][0] == "tool_call" and isinstance(args, dict):
        calls = [(str(c.get("name") or "").rsplit("__", 1)[-1], c.get("arguments"))
                 for c in args.get("calls") or [] if isinstance(c, dict)]
    out = []
    for name, a in calls:
        if isinstance(a, dict):
            out += [a[k] for k in METRIC_SPLIT_TOOLS.get(name, ()) if isinstance(a.get(k), str)]
    return out


# ---- card_claim (agent-2bdd943d68) ----------------------------------------------------------------------------------
# A chat wrote on cards that a lane had "stopped reporting" (the workflow was cron/dispatch-only) and that "every host
# had" the new PRs (compared against a scratch clone's lagging origin). A card text stating a fleet-wide state or an
# absence as fact gets a hint naming the readback it needs, never a refusal. Plans, conditions and targets
# (once/until/if/when/should/must/will/verify/next) and clauses marked unverified/hypothesis stay quiet.
_CC_FLEET_NOUN = r"(?:hosts?|machines?|workers?|gateways?|boxes|nodes|macs|runners?)"
CARD_FLEET_RE = re.compile(
    rf"\b(?:every|each|all(?:\s+\d+)?(?:\s+of\s+the)?(?:\s+\d+)?)\s+(?:\w+\s+)?{_CC_FLEET_NOUN}\s+"
    r"(?:has|have|had|is|are|was|were|runs|ran|shows?|showed|carr(?:y|ies|ied)|now\s+\w+)\b(?:\s+\w+){0,3}", re.I)
CARD_ABSENCE_RE = re.compile(
    r"\b(?:stopped\s+(?:reporting|running|firing|posting|publishing|syncing|sending)"
    r"|went\s+(?:silent|quiet|dark)"
    r"|(?:has|have)(?:n't|\s+not)\s+(?:reported|fired|posted|synced)\s+(?:since|in|for))\b", re.I)
CARD_CLAIM_SKIP_RE = re.compile(
    r"\b(?:once|until|if|when|whenever|should|must|will|would|could|might|verify|confirm|check|ensure|next|"
    r"by\s+design|unverified|unconfirmed|hypothesis|not\s+verified|to\s+be)\b", re.I)


def card_claims(text: Any) -> list[str]:
    """Fleet-wide state or absence claims stated as fact in `text`, as written ("every host has the newer PRs")."""
    if not isinstance(text, str) or not text:
        return []
    out: list[str] = []
    for clause in METRIC_CLAUSE_RE.split(text):
        if CARD_CLAIM_SKIP_RE.search(clause):
            continue
        for rx in (CARD_FLEET_RE, CARD_ABSENCE_RE):
            for m in rx.finditer(clause):
                shown = " ".join(m.group(0).split())
                if shown not in out:
                    out.append(shown)
    return out


# ---- hub_ssh_heavy (agent-24dac018a6) --------------------------------------------------------------------------------
# A non-hub session running a test suite or CI wait on the hub over raw ssh (or hub-admin): that skips the hub's CPU
# admission gate. Hub names: hermes-hub, hub, plus COACH_HUB_HOSTS (space/comma separated); a bare IP counts when one
# of those names resolves to it (resolved lazily, once per process, only for ssh targets that look like an IPv4).
HUB_HEAVY_RE = re.compile(r"(?<![\w.-])(?:py\.?test|run_tests\.sh|wait_for_ci\.py|vitest|test-all|unittest|"
                          r"npm\s+(?:run\s+)?test|hermes-core-wt\s+test)(?![\w-])")
_SSH_ARG_OPTS = set("bcDEeFIiJLlmOoPpQRSWw")
_SHELL_OPS = {"&&", "||", ";", "|", "&", ";;", "(", ")"}
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_HUB_ADDRS: set = set()


def _self_host() -> str:
    import socket
    return socket.gethostname().split(".")[0].lower()


def _resolve_host(name: str) -> Optional[str]:
    import socket
    try:
        return socket.gethostbyname(name)
    except OSError:
        return None


def _hub_names() -> set:
    extra = re.split(r"[\s,]+", os.environ.get("COACH_HUB_HOSTS", ""))
    return {"hermes-hub", "hub"} | {h.strip().lower() for h in extra if h.strip()}


def _is_hub_host(host: str) -> bool:
    h = host.rsplit("@", 1)[-1].lower()
    names = _hub_names()
    if h in names or h.split(".")[0] in names:
        return True
    if _IPV4_RE.match(h):
        if not _HUB_ADDRS:
            _HUB_ADDRS.update(a for a in (_resolve_host(n) for n in sorted(names)) if a)
            _HUB_ADDRS.add("")  # resolved (possibly to nothing): don't retry every call
        return h in _HUB_ADDRS
    return False


def _shell_words(text: str) -> list:
    import shlex
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return text.split()


def hub_ssh_heavy(tool: str, args: dict) -> Optional[tuple]:
    """(host, matched command word) when a terminal command runs a suite or CI wait on the hub over ssh/hub-admin
    from a session that is not on the hub; None otherwise. Only the remote command of that one ssh counts."""
    if tool != "terminal":
        return None
    cmd = str(args.get("command") or "")
    if not re.search(r"\b(?:ssh|hub-admin)\b", cmd) or not HUB_HEAVY_RE.search(cmd):
        return None
    if _self_host() in _hub_names():
        return None
    words = _shell_words(cmd)
    for i, w in enumerate(words):
        base = w.rsplit("/", 1)[-1]
        if base == "hub-admin":
            host, j = "hub-admin", i + 1
        elif base == "ssh":
            j = i + 1
            while j < len(words) and words[j].startswith("-") and words[j] not in _SHELL_OPS:
                opt = words[j]
                j += 2 if len(opt) == 2 and opt[1] in _SSH_ARG_OPTS else 1
            if j >= len(words) or words[j] in _SHELL_OPS:
                continue
            host, j = words[j], j + 1
            if not _is_hub_host(host):
                continue
        else:
            continue
        remote = []
        while j < len(words) and words[j] not in _SHELL_OPS:
            remote.append(words[j]); j += 1
        what = _heavy_run(" ".join(remote))  # ssh/hub-admin hand the joined words to the remote shell
        if what:
            return host, what
    return None


# worker_ssh_refused (agent-9a9552bdc6): ssh's own refusal lines. Output only: the same text in the command (a grep of
# auth.log) is not a refused connection.
WORKER_SSH_REFUSED_RE = re.compile(r"Permission denied \(publickey|Host key verification failed|No ED25519 host key "
                                   r"is known|REMOTE HOST IDENTIFICATION HAS CHANGED")


def _worker_ledger_path() -> Path:
    """The hub's worker reach-keys ledger (hosts/hermes-workers/reach-keys.py in the private state repo): worker names
    and tailnet IPs, so this public repo carries none."""
    return Path.home() / ".ssh" / "hermes-workers.json"


def _worker_targets() -> tuple:
    """(names, ips) of the hub's workers from the ledger; empty when it is missing or unreadable."""
    try:
        records = json.loads(_worker_ledger_path().read_text())
    except (OSError, ValueError):
        return set(), set()
    names, ips = set(), set()
    if isinstance(records, dict):
        for rid, rec in records.items():
            name = str(rid).split("#", 1)[0].strip().lower()
            if name:
                names.update({name, name if name.startswith("hermes-") else "hermes-" + name})
            if isinstance(rec, dict):
                ips.update(str(ip) for ip in rec.get("ips") or [] if ip)
    return names, ips


def _is_worker_host(host: str, names: set, ips: set) -> bool:
    h = host.rsplit("@", 1)[-1].strip("[]").lower()
    if h in ips or h in names or h.split(".")[0] in names:
        return True
    if "$" in h:  # `ssh hermes-worker-$n` in a loop: any worker the template can name
        pat = re.compile("^" + ".+".join(re.escape(p) for p in re.split(r"\$\{?\w+\}?", h.split(".")[0])) + "$")
        return any(pat.match(n) for n in names)
    return False


def _ssh_hosts(cmd: str) -> list:
    """Destination words of every `ssh` in a shell command (options and their arguments skipped)."""
    words, hosts = _shell_words(cmd), []
    for i, w in enumerate(words):
        if w.rsplit("/", 1)[-1] != "ssh":
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-") and words[j] not in _SHELL_OPS:
            opt = words[j]
            j += 2 if len(opt) == 2 and opt[1] in _SSH_ARG_OPTS else 1
        if j < len(words) and words[j] not in _SHELL_OPS:
            hosts.append(words[j])
    return hosts


def worker_ssh_refused(tool: str, args: dict, result: Any) -> Optional[str]:
    """The worker host a terminal ssh on the hub was refused by (auth or host-key failure), else None."""
    if tool != "terminal":
        return None
    cmd = str(args.get("command") or "")
    if not re.search(r"\bssh\b", cmd) or _self_host() not in _hub_names():
        return None
    d = _as_dict(result)
    out = str(d.get("output") or "") + "\n" + str(d.get("error") or "") if d else str(result or "")
    if not WORKER_SSH_REFUSED_RE.search(out):
        return None
    names, ips = _worker_targets()
    if not names and not ips:
        return None
    for h in _ssh_hosts(cmd):
        bare = h.rsplit("@", 1)[-1]
        if re.fullmatch(r"\$\{?\w+\}?", bare):  # `for h in <list>; do ssh $h`: a worker named in that list
            listed = next((t for t in sorted(names | ips) if re.search(r"(?<![\w.-])" + re.escape(t) + r"(?![\w-])",
                                                                       cmd, re.I)), None)
            if listed:
                return listed
        elif _is_worker_host(h, names, ips):
            return bare
    return None


# search_cap (agent-321e1c0705): GitHub search and Actions run lists stop at 1000 results and `--paginate` ends there
# quietly. A GitHub read (gh, a github-scoped token-broker run, GraphQL, api.github.com) whose successful output prints
# a COUNT of exactly 1000 (`n=1000`, `total: 1000`, `runs 1000`, a bare `1000` line from wc -l / jq length) gets one hint.
# Numbers inside other numbers (431000, 1000.5) and prose about the cap ("is 1000 results") are not counts.
SEARCH_CAP_GH_RE = re.compile(r"(?<![\w.-])gh(?![\w.-])|github|graphql", re.I)
_CAP_N = r"1,?000(?![\d.,]\d|\d)"
SEARCH_CAP_COUNT_RE = re.compile(
    r"(?:[=:]\s*" + _CAP_N + r")"                                                   # n=1000, total: 1000
    r"|(?:^[ \t]*" + _CAP_N + r"[ \t]*$)"                                           # a bare `1000` line
    r"|(?:\b(?:total|count|length|len|n|merged|results?|prs?|runs?|items?|nodes?|issues?|rows?)[ \t]+"
    + _CAP_N + r")", re.I | re.M)


def search_cap(tool: str, args: dict, result: Any) -> Optional[str]:
    """The line of a successful GitHub read's output that shows a count of exactly 1000, else None."""
    if tool not in ("terminal", "execute_code"):
        return None
    text = str(args.get("command") or "") if tool == "terminal" else str(args.get("code") or "")
    if not SEARCH_CAP_GH_RE.search(text):
        return None
    d = _as_dict(result)
    if d is not None:
        if d.get("exit_code") not in (None, 0) or d.get("status") not in (None, "success"):
            return None
        out = str(d.get("output") or "")
    else:
        out = str(result or "")
    m = SEARCH_CAP_COUNT_RE.search(out)
    if not m:
        return None
    start = out.rfind("\n", 0, m.start()) + 1
    end = out.find("\n", m.end())
    line = out[start:end if end >= 0 else len(out)].strip()
    return line[:120] or "1000"


# gated_dispatch (agent-376c3d93de): a background delegate_task whose goal makes the work conditional on admission
# ("Obtain supported sole-writer reservation before editing; if pacing expressly bars execution report exact wall
# instead") came back `dispatched`, and the agent told the user "The correction is started". The helper got no
# reservation and changed nothing. The dispatch result now carries one hint per delegation saying it is not a start.
_GATE_NOUN = r"(?:reservation|admission|admitted|slot|lease|pacing|quota|capacity|dispatcher|execution\s+grant)"
GATED_GOAL_RE = re.compile(
    # obtain/acquire ... <gate noun> ... before <editing|any edit|changing|starting>
    r"\b(?:obtain|get|acquire|secure|hold|wait\s+for)\w*\b[^.;\n]{0,60}?\b" + _GATE_NOUN + r"\b[^.;\n]{0,40}?"
    r"\bbefore\s+(?:any\s+|making\s+|starting\s+)?(?:edit|chang|writ|fix|implement|start|work)\w*"
    # if <gate noun> ... bars/refuses/denies/blocks/holds ...
    r"|\bif\b[^.;\n]{0,40}?\b" + _GATE_NOUN + r"\b[^.;\n]{0,40}?\b(?:bar|refuse|den(?:y|ie)|block|hold|forbid)s?\b"
    # only if/once/after ... admitted / a reservation / a slot
    r"|\b(?:only|once)\s+(?:if|when|after|once)\b[^.;\n]{0,30}?\b" + _GATE_NOUN + r"\b",
    re.I)


def _dispatch_goals(a: dict, d: dict) -> list:
    """The goal texts of a delegate_task spawn: its args' tasks (or single goal) and the result's `goals` echo."""
    raw = a.get("tasks")
    tasks: list = raw if isinstance(raw, list) else [{"goal": a.get("goal")}]
    goals = [str(t.get("goal") or "") for t in tasks if isinstance(t, dict)]
    echo = d.get("goals")
    return goals + [g for g in (echo if isinstance(echo, list) else []) if isinstance(g, str)]


def gated_dispatch(tool: str, args: Any, result: Any) -> Optional[str]:
    """The delegation id (or "helper") of a background delegate_task spawn whose result says `dispatched` and whose
    goal is gated on admission/reservation/pacing, else None."""
    if (tool or "").rsplit("__", 1)[-1] != "delegate_task":
        return None
    a = args if isinstance(args, dict) else {}
    if str(a.get("action") or "spawn") != "spawn":
        return None
    d = _as_dict(result)
    if d is None or str(d.get("status") or "") != "dispatched":
        return None
    if not any(GATED_GOAL_RE.search(g) for g in _dispatch_goals(a, d)):
        return None
    return str(d.get("delegation_id") or "helper")


def gated_phrase(args: Any, result: Any) -> str:
    """The gate clause gated_dispatch matched, for the hint."""
    for g in _dispatch_goals(args if isinstance(args, dict) else {}, _as_dict(result) or {}):
        m = GATED_GOAL_RE.search(g)
        if m:
            return " ".join(m.group(0).split())[:120].replace("{", "(").replace("}", ")").replace('"', "'")
    return ""


_HEAVY_EXEC = {"pytest", "py.test", "run_tests.sh", "test-all", "vitest", "wait_for_ci.py"}
# A command whose program only reads or edits text: `sed -n 1,90p scripts/run_tests.sh`, `rg -n "pytest"`.
_READERS = {"sed", "cat", "rg", "grep", "egrep", "head", "tail", "less", "wc", "git", "ls", "echo", "printf", "cmp",
            "diff", "find", "stat", "file", "awk", "jq", "sqlite3", "tee", "touch", "rm", "cp", "mv", "chmod", "test",
            "["}
_SHELLS = {"bash", "sh", "zsh", "dash"}


def _heavy_run(text: str, depth: int = 0) -> Optional[str]:
    """The suite/CI-wait program `text` runs as a command (not as a mere argument of a reader), or None."""
    words = _shell_words(text)
    cmds, cur = [], []
    for w in words:
        if w in _SHELL_OPS:
            cmds.append(cur); cur = []
        else:
            cur.append(w)
    cmds.append(cur)
    for cmd in cmds:
        k = 0
        while k < len(cmd) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", cmd[k]):
            k += 1
        if k >= len(cmd) or cmd[k].rsplit("/", 1)[-1] in _READERS:
            continue
        for i in range(k, len(cmd)):
            b = cmd[i].rsplit("/", 1)[-1]
            nxt = cmd[i + 1] if i + 1 < len(cmd) else ""
            if b in _HEAVY_EXEC:
                return b
            if cmd[i] == "-m" and nxt in ("pytest", "unittest"):
                return f"python -m {nxt}"
            if b in ("npm", "pnpm", "yarn") and (nxt == "test" or (nxt == "run" and i + 2 < len(cmd)
                                                                     and cmd[i + 2].startswith("test"))):
                return f"{b} test"
            if b == "npx" and nxt == "vitest":
                return "npx vitest"
            if b == "hermes-core-wt" and nxt == "test":
                return "hermes-core-wt test"
            if depth < 2 and b in _SHELLS and nxt in ("-c", "-lc", "-ic") and i + 2 < len(cmd):
                inner = _heavy_run(cmd[i + 2], depth + 1)
                if inner:
                    return inner
    return None


def touches_live_checkout(tool: str, args: dict, checkout: Optional[Path]) -> Optional[str]:
    if not checkout:
        return None
    root = str(checkout)
    home_form = root.replace(str(Path.home()), "~", 1)
    if tool in ("write_file", "patch"):
        p = str(args.get("path") or "")
        if not p:
            return None
        try:
            rp = str(Path(p).expanduser().resolve())
        except Exception:
            rp = p
        return rp if rp == root or rp.startswith(root + os.sep) else None
    if tool == "terminal":
        cmd = shell_code(str(args.get("command") or ""))
        wd = str(args.get("workdir") or "")
        if mutation_in_tree(cmd, wd, root, home_form) or redirect_writes_into(cmd, wd, root):
            return root
    return None


def _segment(cmd: str, start: int) -> str:
    """The simple command starting at `start` (up to the next ; & | or newline)."""
    m = re.compile(r"[;&|\n]").search(cmd, start)
    return cmd[start:m.start() if m else len(cmd)]


def mutation_in_tree(cmd: str, workdir: str, root: str, home_form: str) -> bool:
    """True when a git mutation / in-place edit / build in `cmd` runs on the live tree.

    Each mutation is attributed to its own directory (`git -C X`, else the last `cd` before it, else
    `workdir`) or to a live-tree path inside its own simple command. A live path elsewhere in the command
    (e.g. a later `grep` of a file in the tree) doesn't count: that made `cd other-repo && git pull; grep x
    ~/.hermes/hermes-agent/f.py` look like a live-tree change."""
    def mentions(seg: str) -> bool:
        return root in seg or home_form in seg

    for m in GIT_MUTATE_RE.finditer(cmd):
        seg = _segment(cmd, m.start())
        c = GIT_C_RE.match(seg)
        d = _target_dir(cmd, m.start(), c.group(1) if c else "", workdir)
        if c and d is None and mentions(c.group(1)):
            return True
        if d and _inside(d, root):
            return True
        if d is None and not c and mentions(seg):
            return True
    for m in FILE_MUTATE_RE.finditer(cmd):
        seg = _segment(cmd, m.start())
        if mentions(seg):
            return True
        d = _target_dir(cmd, m.start(), "", workdir)
        if d and _inside(d, root):
            return True
    return False


GIT_HEAD_RE = re.compile(r"\bgit\b((?:\s+-C\s+(?:\"[^\"]*\"|'[^']*'|\S+))?)" + SAME_COMMAND +
                         r"(commit|pull|reset|checkout|switch|merge|rebase|am|cherry-pick|revert)(?![-\w])")
PACK_RE = re.compile(r"(\bnpm\s+run\s+pack\b|\bhermes\s+desktop\b[^;&|\n]*--build)")
UPDATE_RE = re.compile(r"(?:^|[;&|(]\s*|\s)hermes\s+update\b")
ALLOW_LIVE_RE = re.compile(r"\bCOACH_ALLOW_LIVE=1\b")


def _target_dir(cmd: str, pos: int, explicit: str, workdir: str) -> Optional[str]:
    """Directory a command at `pos` runs in: `git -C X`, else the last `cd` before it, else workdir.
    None when it can't be known (a `cd $VAR` we can't expand)."""
    def norm(d: str, base: str) -> Optional[str]:
        d = d.strip("\"'")
        if "$" in d or "`" in d:
            return None
        d = os.path.expanduser(d)
        if not os.path.isabs(d):
            if not base:
                return None
            d = os.path.join(base, d)
        return os.path.normpath(d)
    base = os.path.expanduser(workdir) if workdir else ""
    for c in CD_RE.finditer(cmd[:pos]):
        nb = norm(c.group(1), base)
        base = nb if nb else ""
    if explicit:
        return norm(explicit, base)
    return base or None


def blocks_live_checkout(tool: str, args: dict, checkout: Optional[Path]) -> Optional[str]:
    """The live-checkout change that must be refused BEFORE it runs: anything that moves HEAD (every running
    backend then reports code skew and the Desktop restarts, killing in-flight turns in every chat), repacks
    the running Hermes.app, or writes a source file in the tree (backends lazily import from it, so even a
    transient edit can load live, and `hermes update` stamps the version `.dirty`). Writes to gitignored
    paths (logs, venv, build output) stay allowed, except `<live>[/<dir>]/node_modules` (cp/rsync/copytree into it,
    or npm/pnpm/yarn/bun install run there): it is the live dependency install. `COACH_ALLOW_LIVE=1` in the command (or the
    process env, for write_file/patch/execute_code) is the escape hatch for a change the user explicitly asked
    to make in the live tree."""
    if not checkout:
        return None
    root = str(checkout)
    if tool in ("write_file", "patch", "execute_code"):
        if os.environ.get("COACH_ALLOW_LIVE") == "1":
            return None
        if tool == "execute_code":
            code = str(args.get("code") or "")
            if ALLOW_LIVE_RE.search(code):
                return None
            return _execute_code_live_write(code, root)
        for path in _edit_tool_paths(tool, args):
            hit = _live_write_target(path, "", root)
            if hit:
                return f"{tool} of `{hit}`"
        return None
    if tool != "terminal":
        return None
    raw = str(args.get("command") or "")
    if ALLOW_LIVE_RE.search(raw):
        return None
    cmd = shell_code(raw)
    wd = str(args.get("workdir") or "")
    if any(not re.match(r"[^;&|\n]*--help", cmd[m.end():]) for m in UPDATE_RE.finditer(cmd)):
        return "`hermes update`"
    for m in GIT_HEAD_RE.finditer(cmd):
        if m.group(2) == "checkout" and re.match(r"[^;&|\n]*\s--(\s|$)", cmd[m.end():]):
            continue  # `git checkout -- <file>` discards live edits (what the post-hoc hint asks for); HEAD stays
        explicit = re.sub(r"^\s*-C\s+", "", m.group(1) or "")
        d = _target_dir(cmd, m.start(), explicit, wd)
        if d and _inside(d, root):
            return f"`git {m.group(2)}`"
    for m in PACK_RE.finditer(cmd):
        d = _target_dir(cmd, m.start(), "", wd)
        if d and _inside(d, root):
            return f"`{m.group(1).strip()}`"
    return _terminal_live_write(raw, cmd, wd, root)


# ── live-tree file writes (refused in pre_tool_call) ──
PY_RUNNER_RE = re.compile(r"(?:^|[\s;&|(/])(?:python[\d.]*|pypy[\d.]*)(?=\s|$)")
PY_DASH_C_RE = re.compile(r"""(?:^|[\s;&|(/])(?:python[\d.]*|pypy[\d.]*)\s+(?:-\w+\s+)*-c\s+("(?:[^"\\]|\\.)*"|'[^']*')""")
PY_WRITE_RE = re.compile(r"(?<!stdout)(?<!stderr)\.write\(|\.write_text\(|\.write_bytes\(|\.writelines\(|\bopen\([^)\n]*?['\"][rb]*[wax]\+?[bt]?['\"]"
                         r"|\bmode\s*=\s*['\"][rb]*[wax]|\bshutil\.(?:copy\w*|move)\(|\bos\.(?:replace|rename|remove|unlink)\("
                         r"|\.unlink\(|\.rename\(|\.touch\(")
PY_CHDIR_RE = re.compile(r"""\bos\.chdir\(\s*(?:os\.path\.expanduser\(\s*)?(['"])([^'"\n]+)\1""")
PY_LITERAL_RE = re.compile(r"""(['"])((?:(?!\1)[^\\\n]|\\.)*)\1""")
INPLACE_EDIT_RE = re.compile(r"(\bsed\s+(?:-\w+\s+)*-i\b|\bperl\s+-\w*i\w*\b)")
FILE_CMD_RE = re.compile(r"(?:^|(?<=[;&|(\n]))\s*(?:sudo\s+)?(cp|mv|install|rsync|ln|tee|rm|truncate|touch|patch)(?=\s)")
PKG_INSTALL_RE = re.compile(r"(?:^|(?<=[;&|(\n]))\s*(?:sudo\s+)?(?:[A-Z_][A-Z0-9_]*=\S*\s+)*(npm|pnpm|yarn|bun)\b"
                            + SAME_COMMAND + r"(install|i|ci|add|update|up|upgrade|uninstall|remove|rm|un|link|ln|dedupe|"
                            r"prune|rebuild)(?![-\w])")
GIT_FILE_WRITE_RE = re.compile(r"\bgit\b((?:\s+-C\s+(?:\"[^\"]*\"|'[^']*'|\S+))?)" + SAME_COMMAND +
                               r"(stash|apply|rm|mv)(?![-\w])")


def _rel(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def _ignored(path: str, root: str) -> bool:
    """True when git ignores `path` in the live tree (logs, venv, node_modules, build output). Tracked files are
    never ignored. Unknown (not a repo, git missing, timeout) counts as NOT ignored, so the write is refused."""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", root, "check-ignore", "-q", "--", _rel(path, root)],
                           capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


def _in_node_modules(rel: str) -> bool:
    """`<live>/node_modules/...` or `<live>/<dir>/node_modules/...`: gitignored, but it is the dependency install the
    running backends and the `hermes update` completion tail resolve from. A hand-copied package there that is not
    in package-lock.json shadows the lock's tree (2026-10-29: an extraneous hoisted @rolldown/plugin-babel broke the
    web typecheck and the update tail failed 6x), so writes into it are refused like source writes."""
    parts = Path(rel).parts
    return bool(parts) and (parts[0] == "node_modules" or (len(parts) > 1 and parts[1] == "node_modules"))


def _writable_ignored(path: str, root: str) -> bool:
    """Gitignored and safe to write (logs, venv, build output): node_modules is ignored but not writable."""
    return _ignored(path, root) and not _in_node_modules(_rel(path, root))


def _live_write_target(target: str, base: str, root: str) -> Optional[str]:
    """`target` (resolved against `base`) as a root-relative path, when it is a non-ignored path inside the tree
    (node_modules counts as not ignored)."""
    t = (target or "").strip().strip("\"'")
    if not t or t.startswith("&") or "$" in t or "`" in t or "\n" in t or set(t) <= {"_"}:
        return None
    t = os.path.expanduser(t)
    if not os.path.isabs(t):
        if not base or not os.path.isabs(base):
            return None
        t = os.path.join(base, t)
    t = os.path.normpath(t)
    if not _inside(t, root):
        return None
    try:
        rp = str(Path(t).resolve())
    except Exception:
        rp = t
    if rp == root or _writable_ignored(rp, root):
        return None
    return _rel(rp, root)


def _edit_tool_paths(tool: str, args: dict) -> list:
    out = [str(args.get("path") or "")]
    if tool == "patch":  # V4A multi-file patches name their files in the body
        body = str(args.get("patch") or "")
        out += re.findall(r"(?m)^\*\*\* (?:Update|Add|Delete) File:\s*(.+?)\s*$", body)
        out += re.findall(r"(?m)^\*\*\* Move to:\s*(.+?)\s*$", body)
    return [p for p in out if p]


def _py_literals(src: str) -> list:
    try:
        return [n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    except Exception:
        return [m.group(2) for m in PY_LITERAL_RE.finditer(src)]


def _python_live_write(src: str, cwd: str, root: str) -> Optional[str]:
    """A tree path Python `src` probably writes: it has a write call and names a non-ignored tree path
    (absolute, `~`-relative, or relative to its cwd / an `os.chdir` literal)."""
    if not PY_WRITE_RE.search(src):
        return None
    m = PY_CHDIR_RE.search(src)
    if m:
        cwd = os.path.expanduser(m.group(2))
    for lit in _py_literals(src):
        if not lit or len(lit) > 400 or "\n" in lit or " " in lit.strip():
            continue
        if not ("/" in lit or re.search(r"\.\w{1,5}$", lit)):
            continue
        hit = _live_write_target(lit, cwd, root)
        if hit:
            return hit
    return None


def _execute_code_live_write(code: str, root: str) -> Optional[str]:
    hit = _python_live_write(code, "", root)
    if hit:
        return f"an execute_code write to `{hit}`"
    for lit in _py_literals(code):  # shell commands handed to terminal(...) from inside the script
        if len(lit) < 6 or " " not in lit or ALLOW_LIVE_RE.search(lit):
            continue
        what = _terminal_live_write(lit, shell_code(lit), "", root)
        if what:
            return f"{what} (from execute_code)"
    return None


def _heredoc_python_bodies(raw: str):
    """(body, text before the opener) for every heredoc fed to a Python interpreter."""
    pos = 0
    while True:
        m = HEREDOC_RE.search(raw, pos)
        if not m:
            return
        nl = raw.find("\n", m.end())
        if nl < 0:
            return
        line_start = raw.rfind("\n", 0, m.start()) + 1
        end = re.compile(r"^\t*" + re.escape(m.group(2)) + r"[ \t]*$", re.M).search(raw, nl + 1)
        if PY_RUNNER_RE.search(raw[line_start:m.start()]):
            yield raw[nl + 1:end.start() if end else len(raw)], raw[:m.start()]
        pos = end.end() if end else len(raw)


_FD_PREFIX_RE = re.compile(r"\d+(?=[<>])")


def _drop_fd_prefixes(seg: str) -> str:
    """`seg` without the file-descriptor number of each unquoted redirect (`2>x`, `2>>x`, `2>&1`, `1>|x`, `0<x`).
    Only a digit run that starts a word and directly touches `<`/`>` is an fd: a spaced `2 > x` keeps `2` as an
    operand, as in bash."""
    out, quote, i, n = [], "", 0, len(seg)
    while i < n:
        c = seg[i]
        if quote:
            out.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(seg[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(seg[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            quote = c
        elif c.isdigit() and (i == 0 or seg[i - 1].isspace() or seg[i - 1] in ";&|()"):
            m = _FD_PREFIX_RE.match(seg, i)
            if m:
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _seg_words(seg: str) -> list:
    """Shell words of one simple command. Subshell parens are shell syntax, not arguments: `( cd X; rm -f a )`
    and `(cd X && rm -f a)` must yield `a`, never `)` or `a)` (the closing paren resolved inside a cd'd live
    tree read as an rm/tee/sed -i target). Redirects are not arguments either: `rm -r "$X" 2>/dev/null` must not
    yield `2>/dev/null` or `2`; an operator and its target are dropped here (REDIRECT_RE checks the targets).
    Every word-scanning loop in `_terminal_live_write` reads through here."""
    import shlex
    seg = _drop_fd_prefixes(seg)
    try:
        lex = shlex.shlex(seg, posix=True, punctuation_chars="()<>&|")
        lex.whitespace_split = True
        toks = list(lex)
    except Exception:
        toks = re.sub(r"[()]", " ", seg).split()
    words, skip = [], False
    for w in toks:
        if skip:
            skip = False
            continue
        if w and set(w) <= set("()<>&|"):
            # `>`, `>>`, `>&`, `&>`, `>|`, `<`, `<<`, `<<<`: the next word is the target / fd / heredoc tag
            skip = bool(set(w) & set("<>")) and not set(w) & set("()")
            continue
        if w.strip("()"):
            words.append(w)
    return words


def _sed_edit_files(args: list) -> list:
    """File operands of `sed ARGS`: drops options, each `-e`/`-f`/`-l` argument, and the script word (the first
    operand when no `-e`/`-f` gave one). GNU sed permutes, so options may follow operands until `--`."""
    operands, scripted, i, opts = [], False, 0, True
    while i < len(args):
        w = args[i]
        i += 1
        if not opts or w == "-" or not w.startswith("-"):
            operands.append(w)
        elif w == "--":
            opts = False
        elif w.startswith("--"):
            name = w[2:].split("=", 1)[0]
            if name in ("expression", "file", "line-length"):
                scripted = scripted or name != "line-length"
                if "=" not in w:
                    i += 1
        else:
            for k, c in enumerate(w[1:], 1):
                if c == "i":  # -i[SUFFIX]: the rest of the cluster is the backup suffix
                    break
                if c in "efl":
                    scripted = scripted or c != "l"
                    if k == len(w) - 1:
                        i += 1
                    break
    return operands if scripted else operands[1:]


def _perl_edit_files(args: list) -> list:
    """File operands of `perl ARGS`: drops switches, each `-e`/`-E` program (and `-I` dir), and the program file
    when no `-e`/`-E` was given. Switch parsing stops at the first operand or `--`, as in perl."""
    scripted, i = False, 0
    while i < len(args):
        w = args[i]
        if w == "--":
            i += 1
            break
        if not w.startswith("-") or w == "-":
            break
        i += 1
        k = 1
        while k < len(w):
            c = w[k]
            if c in "eEI":
                scripted = scripted or c != "I"
                if k == len(w) - 1:
                    i += 1
                break
            if c in "iMmxCdDF":  # the rest of the cluster is this switch's argument
                break
            k += 1
            if c in "0l":  # -0[octal] / -0xHEX / -l[octal]
                if c == "0" and w[k:k + 1] in ("x", "X"):
                    k += 1
                    while k < len(w) and w[k] in "0123456789abcdefABCDEF":
                        k += 1
                while k < len(w) and w[k].isdigit():
                    k += 1
    rest = args[i:]
    return rest if scripted else rest[1:]


def _inplace_edit_files(words: list) -> list:
    """The file operands a `sed -i` / `perl -pi` segment rewrites: the script is data, not a write target."""
    for n, w in enumerate(words):
        prog = os.path.basename(w)
        if prog == "sed":
            return _sed_edit_files(words[n + 1:])
        if prog == "perl":
            return _perl_edit_files(words[n + 1:])
    return [w for w in words[1:] if not w.startswith("-")]


def _terminal_live_write(raw: str, cmd: str, wd: str, root: str) -> Optional[str]:
    """A file write into the live tree by a terminal command: an output redirect, `sed -i`/`perl -pi`,
    cp/mv/tee/rm-style file commands, `git stash/apply/rm/mv`, or a Python heredoc / `-c` script that writes a
    tree path. `raw` is the command as sent; `cmd` is `shell_code(raw)` (quoted data and heredoc bodies masked)."""
    home_form = root.replace(str(Path.home()), "~", 1)
    for m in REDIRECT_RE.finditer(cmd):
        hit = _live_write_target(m.group(1), _target_dir(cmd, m.start(), "", wd) or "", root)
        if hit:
            return f"a write to `{hit}`"
    for m in INPLACE_EDIT_RE.finditer(cmd):
        seg = _segment(cmd, m.start())
        d = _target_dir(cmd, m.start(), "", wd) or ""
        for w in _inplace_edit_files(_seg_words(seg)):
            hit = _live_write_target(w, d, root)
            if hit:
                return f"`{m.group(1).strip()}` of `{hit}`"
    for m in FILE_CMD_RE.finditer(cmd):
        name = m.group(1)
        seg = _segment(cmd, m.start(1))
        d = _target_dir(cmd, m.start(1), "", wd) or ""
        words = [w for w in _seg_words(seg)[1:] if not w.startswith("-")]
        if name == "patch":
            if d and _inside(d, root) and not _writable_ignored(d, root):
                return "`patch`"
            continue
        if name in ("cp", "install", "rsync", "ln"):
            words = words[-1:]
        for w in words:
            hit = _live_write_target(w, d, root)
            if hit:
                return f"`{name}` of `{hit}`"
    for m in PKG_INSTALL_RE.finditer(cmd):
        words = _seg_words(_segment(cmd, m.start(1)))
        if any(w in ("-g", "--global", "--location=global") for w in words):
            continue
        explicit = ""
        for i, w in enumerate(words):
            if w in ("--prefix", "-C", "--dir", "--cwd") and i + 1 < len(words):
                explicit = words[i + 1]
            elif w.startswith(("--prefix=", "--dir=", "--cwd=")):
                explicit = w.split("=", 1)[1]
        d = _target_dir(cmd, m.start(1), explicit, wd)
        if d and _inside(d, root):
            sub = _rel(os.path.normpath(d), root)
            nm = "node_modules" if sub in (".", "") else f"{sub}/node_modules"
            return f"`{m.group(1)} {m.group(2)}` into `{nm}`"
    for m in GIT_FILE_WRITE_RE.finditer(cmd):
        rest = cmd[m.end():]
        if m.group(2) == "stash" and re.match(r"\s+(list|show)\b", rest):
            continue
        if m.group(2) == "apply" and re.match(r"[^;&|\n]*\s--(check|stat|numstat|summary)\b", rest):
            continue
        explicit = re.sub(r"^\s*-C\s+", "", m.group(1) or "")
        d = _target_dir(cmd, m.start(), explicit, wd)
        if (d and _inside(d, root)) or (d is None and (root in explicit or home_form in explicit)):
            return f"`git {m.group(2)}`"
    for body, prefix in _heredoc_python_bodies(raw):
        pre = shell_code(prefix)
        hit = _python_live_write(body, _target_dir(pre, len(pre), "", wd) or "", root)
        if hit:
            return f"a Python heredoc write to `{hit}`"
    for m in PY_DASH_C_RE.finditer(raw):
        src = m.group(1)[1:-1]
        if m.group(1).startswith('"'):
            src = re.sub(r'\\(["\\$`])', r"\1", src)
        pre = shell_code(raw[:m.start()])
        hit = _python_live_write(src, _target_dir(pre, len(pre), "", wd) or "", root)
        if hit:
            return f"a `python -c` write to `{hit}`"
    return None


WRITE_BLOCK_PREFIXES = ("a ", "write_file", "patch", "`sed", "`perl", "`cp", "`mv", "`install", "`rsync", "`ln",
                        "`tee", "`rm", "`truncate", "`touch", "`patch", "`git stash", "`git apply", "`git rm", "`git mv")


def block_message(what: str, checkout: Path) -> str:
    path = str(checkout).replace(str(Path.home()), "~", 1)
    if "node_modules" in what:
        return (f"COACH LIVE-CHECKOUT GUARD: blocked {what} in {path}, the checkout every running Hermes backend "
                "executes. Its node_modules is the dependency install the backends and the `hermes update` completion "
                "tail resolve from: a package hand-installed or copied there that is not in package-lock.json shadows "
                "the lock's tree (2026-10-29: an extra hoisted @rolldown/plugin-babel broke the web typecheck and the "
                "update tail failed 6x). To get a test or build working, use a worktree with its own node_modules: "
                "`~/.hermes/bin/hermes-core-wt new <slug>` (no hermes-core-wt on this host: `git -C "
                f"{path} worktree add -b fix/<slug> ~/code/_wt/<slug> origin/main`), then `npm ci` and test there. "
                "Only if the user explicitly asked for this exact change in the live tree, rerun with "
                "`COACH_ALLOW_LIVE=1` at the start of the command.")
    if what.startswith(WRITE_BLOCK_PREFIXES):
        return (f"COACH LIVE-CHECKOUT GUARD: blocked {what} in {path}, the checkout every running Hermes backend "
                "executes. Backends lazily import from this tree, so even a transient edit can be loaded live, and "
                "`hermes update` then stamps the version `.dirty`. Reading is fine (read_file, grep, cat, git diff); "
                "write in a worktree: `~/.hermes/bin/hermes-core-wt new <slug>` -> edit/test/commit there -> "
                f"`hermes-core-wt ship <slug>` (no hermes-core-wt on this host: `git -C {path} worktree add -b "
                "fix/<slug> ~/code/_wt/<slug> origin/main`). Probe scripts go in $TMPDIR, not the tree. Only if the "
                "user explicitly asked for this exact change in the live tree, rerun with `COACH_ALLOW_LIVE=1` at "
                "the start of the command.")
    return (f"COACH LIVE-CHECKOUT GUARD: blocked {what} in {path}, the checkout every running Hermes backend executes. "
            "Moving its HEAD or repacking the app makes Desktop restart and kills in-flight turns in every chat "
            "(measured: ~10 Desktop quits on 2026-10-13, mostly from live-tree commits). Do core work in a worktree: "
            "`~/.hermes/bin/hermes-core-wt new <slug>` -> edit/test/commit there -> `hermes-core-wt ship <slug>`; "
            "hermes-sync deploys it when Desktop is idle. Only if the user explicitly asked for this exact change in "
            "the live tree, rerun with `COACH_ALLOW_LIVE=1` at the start of the command.")


def bug_signature(tool: str, result: Any, status: Optional[str], error_type: Optional[str],
                  error_message: Optional[str]) -> Optional[str]:
    """A normalized signature when this failure looks like a Hermes bug (not the agent's own mistake)."""
    text = str(error_message or "")
    d = _as_dict(result) or _leading_dict(result)
    # Decode the envelope first: JSON escaping hides both frame quotes and newlines.
    payloads = [v for k in ("error", "output", "stderr") if isinstance(v := d.get(k), str)]
    if not d and isinstance(result, str):
        payloads.append(result)
    payloads.append(text)
    if tool == "execute_code" and d.get("status") == "success" and not d.get("error"):
        return None  # A successful cell may be reading someone else's traceback.
    if (tool == "terminal" and d.get("exit_code") == 0
            and not (d.get("error") or d.get("hint") or text or error_type)):
        return None  # Reading logs/source successfully is not a terminal failure.
    cell_failure = False
    for payload in payloads:
        cells = list(re.finditer(r'^\s*File "<cell>",', payload, re.M))
        if tool == "execute_code" and cells:
            cell_failure = True
            # The executor above the cell is infrastructure, not the failing code.
            payload = payload[cells[-1].start():]
        frames = [m for m in TRACE_HERMES_RE.finditer(payload)
                  if not re.search(r'/tools/python-[^/]+/(?:lib|Lib)/', m.group())]
        # Bundled Python lives under .hermes/tools, but stdlib is not Hermes code.
        if frames:
            last = re.findall(
                r"^((?:[\w]+\.)*[A-Z][\w]*(?:Error|Exception):[^\n]{0,120})", payload, re.M)
            if tool == "terminal" and not last:
                # Prefixed log excerpts, source fixtures and truncated frames do not
                # identify a defect. Never merge unrelated output into "traceback".
                continue
            head = last[-1] if last else "traceback"
            return _normalize_sig(f"{tool}: {head}")
    if cell_failure:
        return None  # An exception type alone cannot reclassify a caller failure.
    if status == "error" and error_type and (EXC_NAME_RE.match(error_type) or error_type == "thread_missing_result"):
        return _normalize_sig(f"{tool}: {error_type}: {text}")
    if status == "error" and tool in HERMES_INFRA_TOOLS:
        d = _as_dict(result) or _leading_dict(result)
        if _guided_refusal(tool, d):
            return None
        return _normalize_sig(f"{tool}: {text or d.get('error') or 'failed'}")
    return None


def _leading_dict(result: Any) -> dict:
    """The JSON object a result starts with, when Hermes appended guidance text after it (repeat-failure hints)."""
    if isinstance(result, str) and result.lstrip().startswith("{"):
        try:
            d, _ = json.JSONDecoder().raw_decode(result.lstrip())
            return d if isinstance(d, dict) else {}
        except ValueError:
            pass
    return {}


def _guided_refusal(tool: str, d: dict) -> bool:
    """A designed validation refusal that tells the agent how to retry (the agent's mistake, not a Hermes bug).

    The memory tool refuses over-budget adds/patches/batches, zero-match or ambiguous old_text, empty content and
    scan hits on purpose, with the fix in the message, and the agent's next call recovers. Filing those as
    "Hermes bug" cards spent a fix-worker card on working-as-designed guards. Hermes-side memory failures still count:
    an unreadable file (read_failed), external drift (drift_backup) and the terminal per-turn retry cap
    (done=True: the guidance failed to get the agent through).
    """
    # Keep this narrow: invalid_args alone can also wrap unexpected failures.
    # Core's shared wake guard intentionally rejects long parks without a probe.
    # Exception/traceback detection in bug_signature runs before this exemption.
    if tool == "kanban_create":
        if d.get("code") == "assignee_capability_mismatch":
            assignee, missing = d.get("assignee"), d.get("missing")
            # Only the plain policy denial is expected. The same code wraps
            # unreadable policy/remote admission failures with a reason suffix;
            # keep those visible, as well as malformed or future schemas.
            return (isinstance(assignee, str) and bool(assignee)
                    and isinstance(missing, list) and bool(missing)
                    and all(isinstance(c, str) and c in
                            {"terminal", "file", "git", "host_repo", "kanban"} for c in missing)
                    and d.get("error") ==
                    f"Assignee {assignee!r} lacks required capabilities: {', '.join(missing)}")
        if d.get("rejection") == "machine_held":
            machine = d.get("machine")
            # Operator holds are deliberate. Preserve the refusal and retry
            # guidance without filing a bug; do not hide registry outages or
            # mismatched provenance. Exceptions are classified before this.
            return (d.get("code") == "placement_unavailable" and d.get("created") is False
                    and isinstance(machine, str) and bool(machine)
                    and str(d.get("error") or "").startswith(
                        f"The pin names machine:{machine}, but that machine is on hold in the Board registry "
                        "(hold=true: it copies and leases no new cards), so no worker would claim the card "
                        "until an operator releases the hold. Nothing was written. "))
        pin = d.get("placement")
        # A stale/unknown explicit pin must be refused, not silently rerouted.
        # Do not exempt other placement_unavailable causes (transport, storage,
        # capabilities), or messages whose structured provenance does not match.
        return (d.get("code") == "placement_unavailable" and d.get("created") is False
                and isinstance(pin, str) and bool(pin)
                and str(d.get("error") or "").startswith(
                    f"placement={pin!r} was not honoured and no card was created: "
                    f"no gateway is named {pin!r}:"))
    if tool == "kanban_block":
        return d.get("rejection") == "invalid_args" and bool(re.match(
            rf"^{re.escape(tool)} refused: this park wakes in \d+\.\d+h "
            r"and has no wake_check, so a condition that comes true early "
            r"would sit unnoticed until then\.", str(d.get("error") or "")))
    if tool != "memory" or d.get("success") is not False or d.get("done") or "drift_backup" in d:
        return False
    return "could not be read right now" not in str(d.get("error") or "")


def _normalize_sig(s: str) -> str:
    s = re.sub(r"(/[\w.@-]+)+", "<path>", s)
    s = re.sub(r"\b[0-9a-f]{6,}\b|\b\d+\b", "<n>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:200]


def attach_hint(result: Any, hint: str) -> Any:
    """Put the hint where the model reads it without breaking JSON results for other consumers."""
    if isinstance(result, str):
        d = _as_dict(result)
        if d is not None:
            d["coach_hint"] = hint
            return json.dumps(d, ensure_ascii=False)
        return f"{result}\n\n[coach] {hint}"
    return result



# VERIFY t_01a1d31ce47229ff (self-heal agent-36ec41dc12): on the hub every chat terminal command reaches post_tool_call
# behind kanban-worker-nice's niceness prefix (its terminal_request middleware, `_MARKER` + one `renice` line, ~115
# chars), so the 140-char `->` line kept ~25 chars of the real command: no PR read was ever visible, pr_state_claim
# nudged turns that had read the PR and logged resolved=false for agents that re-read it after the nudge. observe()
# logs the command as the agent wrote it. tests/test_pr_read_outcome.py pins the marker to kanban-worker-nice's.
INJECTED_PREAMBLE_RE = re.compile(r"\A(?:# kanban-worker-nice terminal floor\n[^\n]*\n)+")
# A PR-state read past the `->` line's cut (n_ead1437cf4504565: `gh pr view` at char ~190 of a long command) gets its
# own `   <- PR read: ...` line, from the uncut command. Same pattern as reply_check._PSC_READ_RE (a test keeps them
# equal), which includes reply_check._MF_CHECK_RE, so pr_state_claim and merge_forecast both read the line.
PR_READ_RE = re.compile(
    r"\bgh\s+pr\s+(?:view|checks|status)\b|\bgh\s+api\b[^\n]*(?:/pulls\b|check-runs|check-suites|/status\b|pullRequest)"
    r"|\bpr-blocker-check\b|\bhermes-core-wt\s+(?:check|status)\b|github\.com/[^\s\"']+/pull/\d+"
    r"|\bgh\s+pr\s+(?:list|merge|create|ready)\b|\bhermes-core-wt\s+(?:ship|land|lane)\b",
    re.I)
PR_READ_HELP_RE = re.compile(r"(?:^|\s)(?:--help|-h)(?:\s|\)|$)")
TURN_LOG_ARG_CAP = 140
PR_READ_LINES_MAX = 3
# agent-56a1fd1512: a deployment read (`merge-base --is-ancestor <sha> HEAD` per host) usually sits behind a `cd ~;
# date; C=$(readlink -f ...)` preamble, past the 140-char `->` cut, so reply_check.deploy_claim would not see it. Each
# such read past the cut gets its own `   <- DEPLOY read: ...` line. Same pattern as reply_check._DC_READ_RE (a test
# keeps them equal).
DEPLOY_READ_RE = re.compile(
    r"\bmerge-base\s+--is-ancestor\b|\b(?:branch|tag)\s+(?:-[\w-]+\s+)*--contains\b|\bhermes\s+(?:--)?version\b"
    r"|\bgit\b[^\n;|&]*?\b(?:rev-parse|describe)\b|\bgit\b[^\n;|&]*?\blog\s+(?:--\S+\s+)*(?:-1|-n\s*1)\b"
    r"|hermes-sync\.log\b|\bcmp\s+\S|\bsha256sum\b|<- DEPLOY read:", re.I)


def deploy_read_lines(arg: str, cap: int = TURN_LOG_ARG_CAP) -> list[str]:
    """`   <- DEPLOY read: <the read>` for each deployment read in `arg` that ends past the `->` line's `cap` chars."""
    out: list[str] = []
    if not isinstance(arg, str) or len(arg) <= cap:
        return out
    for m in DEPLOY_READ_RE.finditer(arg):
        if m.end() <= cap:
            continue
        line = f"   <- DEPLOY read: {arg[m.start():m.start() + 160].split(chr(10), 1)[0]}"
        if line not in out:
            out.append(line)
        if len(out) >= PR_READ_LINES_MAX:
            break
    return out


# agent-efa717f56e: a per-host config read (`hub-worker-exec all -- 'hermes config get <key>'`) also sits past the cut,
# so reply_check.setting_claim gets `   <- SETTING read: ...` lines. Same pattern as reply_check._SC_READ_RE (a test
# keeps them equal).
SETTING_READ_RE = re.compile(
    r"\bhermes\s+config\s+(?:get|show|list|set|check)\b|\bconfig\.ya?ml\b|\bshared-config\.json\b|<- SETTING read:",
    re.I)


def setting_read_lines(arg: str, cap: int = TURN_LOG_ARG_CAP) -> list[str]:
    """`   <- SETTING read: <the read>` for each config read in `arg` that ends past the `->` line's `cap` chars."""
    out: list[str] = []
    if not isinstance(arg, str) or len(arg) <= cap:
        return out
    for m in SETTING_READ_RE.finditer(arg):
        if m.end() <= cap:
            continue
        line = f"   <- SETTING read: {arg[m.start():m.start() + 160].split(chr(10), 1)[0]}"
        if line not in out:
            out.append(line)
        if len(out) >= PR_READ_LINES_MAX:
            break
    return out


# agent-f547b2a420: a quota read (`hermes-pool-llm check`, `hermes auth list`, provider_walls.json) also sits behind a
# `date; sqlite3 ...` preamble past the cut, so reply_check.quota_claim gets `   <- QUOTA read: ...` lines. Same pattern
# as reply_check._QC_READ_RE (a test keeps them equal).
QUOTA_READ_RE = re.compile(
    r"provider_walls|hermes-pool-llm|\bpool_llm\b|\bhermes\s+auth\s+(?:list|status)\b|\bllm_paced\b|kanban\s+pacing"
    r"|\bdispatch_skipped\b|account[-_]usage|anthropic-pool-status|oauth/usage|\bauth\.json\b|<- QUOTA read:", re.I)


def quota_read_lines(arg: str, cap: int = TURN_LOG_ARG_CAP) -> list[str]:
    """`   <- QUOTA read: <the read>` for each quota read in `arg` that ends past the `->` line's `cap` chars."""
    out: list[str] = []
    if not isinstance(arg, str) or len(arg) <= cap:
        return out
    for m in QUOTA_READ_RE.finditer(arg):
        if m.end() <= cap:
            continue
        line = f"   <- QUOTA read: {arg[m.start():m.start() + 160].split(chr(10), 1)[0]}"
        if line not in out:
            out.append(line)
        if len(out) >= PR_READ_LINES_MAX:
            break
    return out


# agent-823488ec97: a read whose command names no quota source can still return the quota state: a card's task_events
# (`select ... from task_events where task_id=...`) or kanban_show carry the dispatcher's llm_paced rows with each
# account's 5h/7d percentage. Only the data shapes count (an llm_paced row with its providers payload, or a
# `<window> <pct>% +<rate>%/min` account reading), never a bare word, so a grep of code or docs naming llm_paced is not
# a read. Successful calls only.
QUOTA_RESULT_RE = re.compile(
    r"\bllm_paced\b[^\n]{0,80}?\bproviders\b|\b(?:5h|7d)\s+\d{1,3}(?:\.\d+)?%\s*[+-]\d+(?:\.\d+)?%/min\b")
QUOTA_RESULT_TOOLS = ("terminal", "execute_code", "kanban_show")


def quota_result_lines(tool: str, result: Any) -> list[str]:
    """One `   <- QUOTA read: result <excerpt>` line when a successful call's output shows provider pacing state."""
    if tool not in QUOTA_RESULT_TOOLS or result is None:
        return []
    text = (result if isinstance(result, str) else json.dumps(result, default=str)).replace('\\"', '"')
    m = QUOTA_RESULT_RE.search(text)  # (unescaped: terminal output arrives JSON-escaped)
    if not m:
        return []
    excerpt = " ".join(text[m.start():m.start() + 140].split())
    return [f"   <- QUOTA read: result {excerpt}"]

# agent-521fd3b5d4: core resumes a turn the backend cut (planned update pause, crash) with a user-role note, so the
# coach starts a new turn and, in a gateway that booted after the cut, has none of its calls in memory. turn_start then
# rebuilds the cut turn's log from state.db (AgentCoach._rehydrate_resumed_turn). Same prefix and wrapper handling as
# self_heal.RESUME_NOTE_PREFIX / is_resume_note (a test pins the match).
RESUME_NOTE_PREFIX = "[System note: Your previous turn was interrupted mid-run"
_RESUME_OOB_RE = re.compile(r"^\s*\[OUT-OF-BAND USER MESSAGE[^\]]*\]\s*(.*?)\s*\[/OUT-OF-BAND USER MESSAGE\]", re.S)
REHYDRATE_MAX_LINES = 60   # same as the live turn_log deque
REHYDRATE_MAX_ROWS = 400   # state.db rows read back (newest first) to find the cut turn's start


def _note_text(message: Any) -> str:
    if isinstance(message, list):
        message = " ".join(str(p.get("text")) for p in message if isinstance(p, dict) and p.get("text"))
    t = str(message or "")
    m = _RESUME_OOB_RE.match(t)
    return (m.group(1) if m else t).strip()


def is_resume_note(message: Any) -> bool:
    """Core's resume note (crash recovery or update pause): a machine-written turn continuing a cut one."""
    return _note_text(message).startswith(RESUME_NOTE_PREFIX)


def resumed_turn_calls(db_path: Path, sid: str) -> list[tuple[str, dict, Any]]:
    """(tool, args, result) of the assistant tool calls since `sid`'s last real user message, oldest first, read-only
    from state.db. Resume-note user rows are skipped (a turn resumed twice is one turn); any other user row ends the
    span. [] when the db, table or session is missing."""
    import sqlite3
    p = Path(db_path)
    if not p.exists():
        return []
    uri = p.resolve().as_uri()
    try:
        con = sqlite3.connect(uri + "?mode=ro", uri=True, timeout=1)
        con.execute("select 1 from sqlite_master limit 1")
    except sqlite3.OperationalError:
        # mode=ro fails on a WAL db whose -wal/-shm were deleted: rw + query_only never writes
        con = sqlite3.connect(uri + "?mode=rw", uri=True, timeout=1)
        con.execute("PRAGMA query_only=ON")
    try:
        cols = {r[1] for r in con.execute("pragma table_info(messages)")}
        active = " and active=1" if "active" in cols else ""
        rows = con.execute(f"select role, content, tool_call_id, tool_calls from messages where session_id=?{active} "
                           f"order by id desc limit {REHYDRATE_MAX_ROWS}", (sid,)).fetchall()
    finally:
        con.close()
    span = []
    for role, content, _tcid, _tcs in rows:
        if role == "user":
            if is_resume_note(content):
                continue
            break
        span.append((role, content, _tcid, _tcs))
    span.reverse()
    results = {tcid: content for role, content, tcid, _ in span if role == "tool" and tcid}
    out: list[tuple[str, dict, Any]] = []
    for role, _content, _tcid, tcs in span:
        if role != "assistant" or not tcs:
            continue
        try:
            calls = json.loads(tcs)
        except (TypeError, ValueError):
            continue
        for c in calls if isinstance(calls, list) else []:
            fn = (c or {}).get("function") or {} if isinstance(c, dict) else {}
            name = str(fn.get("name") or (c.get("name") if isinstance(c, dict) else "") or "")
            if not name:
                continue
            raw = fn.get("arguments")
            try:
                args = json.loads(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
            except ValueError:
                args = {}
            out.append((name, args if isinstance(args, dict) else {}, results.get(c.get("id"))))
    return out


def strip_injected_preamble(command: str) -> str:
    """The command as the agent wrote it: host middleware's injected prefix (kanban-worker-nice) removed."""
    return INJECTED_PREAMBLE_RE.sub("", command) if isinstance(command, str) else command


# agent-017050f699: the read ran as `G pr view $n` through `G() { timeout 60 $TB exec --scope user/github ... -- gh
# "$@" | grep -v <secrets>; }` (a token-broker wrapper), so no `gh pr view` text existed and pr_state_claim flagged a
# reply whose claim the turn had just read. A PR read is keyed on the gh invocation, not its spelling: gh wrappers
# defined in the same command (a function forwarding "$@"/$* to gh, an alias for gh, a variable whose value ends in
# gh) have their calls rewritten to `gh ...` before PR_READ_RE runs, and every such read gets its own line (the `->`
# line shows the wrapper's name, which no rule reads).
_GH_FUNC_RE = re.compile(r"(?:\bfunction\s+)?(?<![\w$-])([A-Za-z_][\w-]*)\s*\(\)\s*\{([^{}]*)\}")
_GH_FORWARD_RE = re.compile(r"(?<![\w-])gh\s+[\"']?\$(?:@|\*|\{@\}|\{\*\})")
_GH_ALIAS_RE = re.compile(r"\balias\s+([A-Za-z_][\w-]*)=([\"']?)([^\"'\n;]*?(?<![\w-])gh)\2(?=[\s;&|)]|$)")
_GH_VAR_RE = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=([\"'])([^\"'\n]*?(?<![\w-])gh)\2")
_GH_SUBCMD = r"(pr|api)\b"


def expand_gh_wrappers(command: str) -> str:
    """`command` with calls of gh wrappers it defines (`G pr view 1`, `g api ...`, `$GH pr checks 1`) spelled as
    `gh ...`; unchanged when it defines none."""
    if not isinstance(command, str) or "gh" not in command:
        return command
    names = {m.group(1) for m in _GH_FUNC_RE.finditer(command) if _GH_FORWARD_RE.search(m.group(2))}
    names |= {m.group(1) for m in _GH_ALIAS_RE.finditer(command)}
    names.discard("gh")
    variables = {m.group(1) for m in _GH_VAR_RE.finditer(command)}
    out = command
    for n in sorted(names, key=len, reverse=True):
        out = re.sub(r"(?<![\w$/.-])" + re.escape(n) + r"\s+" + _GH_SUBCMD, r"gh \1", out)
    for v in sorted(variables, key=len, reverse=True):
        out = re.sub(r"\"?\$(?:\{" + re.escape(v) + r"\}|" + re.escape(v) + r"(?!\w))\"?\s+" + _GH_SUBCMD,
                     r"gh \1", out)
    return out


def pr_read_lines(arg: str, cap: int = TURN_LOG_ARG_CAP) -> list[str]:
    """`   <- PR read: <the read>` for each PR-state read that starts past the `->` line's `cap` chars (none
    otherwise: the `->` line shows it), and for every read made through a gh wrapper the command defines
    (expand_gh_wrappers). `--help` calls are not reads."""
    out: list[str] = []
    if not isinstance(arg, str):
        return out
    expanded = expand_gh_wrappers(arg)
    if expanded != arg:
        arg, cap = expanded, 0
    if len(arg) <= cap:
        return out
    for m in PR_READ_RE.finditer(arg):
        if m.start() < cap and m.end() <= cap:
            continue
        frag = arg[m.start():m.start() + 160].split("\n", 1)[0]
        if PR_READ_HELP_RE.search(frag):
            continue
        line = f"   <- PR read: {frag}"
        if line not in out:
            out.append(line)
        if len(out) >= PR_READ_LINES_MAX:
            break
    return out


# agent-b9a5074a0c (round 2): a close-out's owner read named "PRs 2220 and 1934" in its first 140 chars, but the two
# card ids and the kanban.db / sync-shadow/default.db paths came after TURN_LOG_ARG_CAP, and a call's result is never
# logged, so the PR-owner lookup (reply_check.pr_owner_card_ids) saw no card ids at all. A terminal / execute_code call
# whose full argument reads a board db or names card ids gets one `   <- CARDS read: <ids> [(<dbs>)]` line with the ids
# in the full argument and, when the call succeeded, in its result (at most CARD_READ_MAX). It is not an `<- OK` status
# line: the judges' owner state still comes from an owner read or the coach's own board read.
CARD_READ_PREFIX = "<- CARDS read:"
CARD_READ_MAX = 8
_CARD_READ_ID_RE = re.compile(r"\bt_[0-9a-f]{8,}\b")
_CARD_READ_DB_RE = re.compile(r"kanban\.db\b|sync-shadow/")
_CARD_READ_RESULT_SCAN = 20000
# agent-93c5dbebae (round 2): the owner read was a heredoc python script spelling the db `'kan' + 'ban.db'`, so no
# `kanban.db` appeared anywhere and the read counted as none. A board read is also recognised by the db's tail
# (`ban.db`), a board table name in the argument, or a result printing a card's row (`t_… ('scheduled', 700, None)`);
# its CARDS line then ends `(board read)` (reply_check._BOARD_READ_RE).
BOARD_READ_MARK = "board read"
_CARD_READ_BOARD_ARG_RE = re.compile(r"ban\.db\b|\btask_(?:events|links|runs|comments)\b")
_CARD_READ_BOARD_ROW_RE = re.compile(
    r"\bt_[0-9a-f]{8,}\b['\"]?[\s,:|=]{0,3}[(\[]?\s*['\"]?(?:triage|todo|ready|running|scheduled|blocked|review|"
    r"done|archived)['\"]?\s*[,)\]]")


def card_read_line(arg: str, result: Any = None, ok: bool = True, cap: int = TURN_LOG_ARG_CAP) -> Optional[str]:
    """The `   <- CARDS read: ...` line for a call whose full `arg` reads a board db or names card ids (or whose result
    prints a card's board row), when the `->` line's first `cap` chars do not already show every id and db it names;
    None otherwise."""
    if not isinstance(arg, str):
        return None
    dbs = list(dict.fromkeys(m.group(0) for m in _CARD_READ_DB_RE.finditer(arg)))
    ids = list(dict.fromkeys(_CARD_READ_ID_RE.findall(arg)))
    text = ""
    if ok and result is not None:
        try:
            text = result if isinstance(result, str) else json.dumps(result, default=str)
        except Exception:
            text = str(result)
        text = text[:_CARD_READ_RESULT_SCAN]
    if not dbs and (_CARD_READ_BOARD_ARG_RE.search(arg) or _CARD_READ_BOARD_ROW_RE.search(text)):
        dbs.append(BOARD_READ_MARK)
    if not dbs and not ids:
        return None
    if text:
        ids += [c for c in dict.fromkeys(_CARD_READ_ID_RE.findall(text)) if c not in ids]
    shown = arg[:cap]
    if not ids or (all(c in shown for c in ids) and all(d in shown for d in dbs)):
        return None
    line = f"   {CARD_READ_PREFIX} {' '.join(ids[:CARD_READ_MAX])}"
    return line + (f" ({', '.join(dbs)})" if dbs else "")


def rich_tool_line(tool: str, args: dict, arg: str = "") -> str:
    """One tool-log line with the arguments that show what the agent started or handed off."""
    try:
        a = args if isinstance(args, dict) else {}
        if tool == "kanban_create":
            return (f"-> kanban_create(title={str(a.get('title'))[:200]!r}, assignee={a.get('assignee')}, "
                    f"body={str(a.get('body'))[:500]!r})")
        if tool == "delegate_task" and str(a.get("action") or "spawn") != "spawn":
            # agent-19504d5444: list/steer/stop carry no goal; show what was checked or sent to which subagent
            parts = [f"action={a.get('action')}"]
            if a.get("subagent_id"):
                parts.append(f"subagent_id={a.get('subagent_id')}")
            if a.get("message"):
                parts.append(f"message={str(a.get('message'))[:300]!r}")
            return "-> delegate_task(" + ", ".join(parts) + ")"
        if tool == "delegate_task":
            ts = a.get("tasks") or [{"goal": a.get("goal")}]
            return "-> delegate_task(" + " | ".join(str((t or {}).get("goal"))[:300] for t in ts[:3]) + ")"
        if tool in ("patch", "write_file", "read_file"):
            return f"-> {tool}(path={a.get('path')}, {str(a.get('new_string') or a.get('content') or '')[:120]!r})"
        if tool in ("kanban_comment", "kanban_complete", "kanban_block", "cross_session"):
            return f"-> {tool}({json.dumps(a, default=str)[:400]})"
        if tool == "terminal":
            return f"-> terminal({str(a.get('command'))[:300]})"
    except Exception:
        pass
    return f"-> {tool}({arg[:140]})"

# agent-9516de5af8: observe logged only FAILED results (`<- ERROR`), so the report_only judges saw a failed owner lookup
# and nothing from the one that found the card running, and held a true "the fix card is running" reply. After a
# successful owner read (kanban_show, cross_task, `hermes kanban show`; direct or via tool_call) one `<- OK` line says
# what it found. `<- ERROR` readers in reply_check look only for that prefix, so they ignore it.
OWNER_READ_TOOLS = ("kanban_show", "cross_task", "kanban_list")
# agent-5f2ca3a822: a board list read (kanban_list, `hermes kanban [--board b] list`) is how agents check a whole
# delivery chain; it got no OK line, so the judges held a true "M4 is running" reply. List reads get their own short
# form (`<- OK list: <id>=<status>(<age> ago) ... +N done`), see list_result_line.
LIST_READ_TOOLS = ("kanban_list",)
_OWNER_READ_CLI = re.compile(r"\bhermes\s+kanban\b[^\n]*\bshow\b")
_LIST_READ_CLI = re.compile(r"\bhermes\s+kanban\b(?![^\n]*\bboards\s+(?:list|ls)\b)[^\n]*\b(?:list|ls)\b")
OK_LINE_MAX = 200
OK_LIST_LINE_MAX = 300
_CLOSED = ("done", "archived")


def _call_names(tool: str, args: Any) -> list:
    name = (tool or "").rsplit("__", 1)[-1]
    if name != "tool_call":
        return [name]
    a = args if isinstance(args, dict) else {}
    return [str((c or {}).get("name") or "").rsplit("__", 1)[-1] for c in (a.get("calls") or []) if isinstance(c, dict)]


def list_read_call(tool: str, args: Any) -> bool:
    """True for a Kanban board list read (kanban_list direct or via tool_call, or `hermes kanban ... list`) that is
    not also a single-card read (those keep the task= form)."""
    names = _call_names(tool, args)
    if names == ["terminal"]:
        cmd = str((args if isinstance(args, dict) else {}).get("command") or "")
        return bool(_LIST_READ_CLI.search(cmd)) and not _OWNER_READ_CLI.search(cmd)
    return any(n in LIST_READ_TOOLS for n in names) and not any(
        n in OWNER_READ_TOOLS and n not in LIST_READ_TOOLS for n in names)

# agent-25f447092d: the third false hold in this class came from an owner read in neither tool form: a
# `sqlite3 -readonly …/kanban.db` query of the card plus `ps -p <worker_pid>`. A shell or execute_code read is an
# owner read when it names a card (`t_…`) or a board db AND reads it in one of these forms, and writes nothing to the
# board. Each form has a real-format fixture in tests/test_report_only_owner_verified.py (detection guard).
OWNER_READ_SHELL_FORMS = {
    "kanban_cli": re.compile(r"\bhermes\s+kanban\b[^\n;|&]*\b(?:show|list|ls|tail|log|runs)\b"),
    "board_sql": re.compile(r"\bsqlite3\b[^\n]*kanban[\w./-]*\.db|kanban[\w./-]*\.db[^\n]*\bsqlite3\b", re.I),
    "worker_ps": re.compile(r"\bps\b[^\n|;]*\s-[\w]*p\b|\bpgrep\b|/proc/\$?\{?\w+\}?/(?:stat|status|cmdline)\b"),
    # agent-a8184f8541: another gateway's cards, read on the hub (its replica of every board) or through the
    # dispatcher's own probe. Read-only by construction (neither command writes a card).
    "hub_tasks": re.compile(r"\bhermes-hub\s+tasks\b|\bhermes\s+kanban\s+wait-check\s+task\b"),
}
# A `hermes-hub tasks ... > <file>` read names no card; a later call that filters <file> by card id completes it.
_SAVED_READ_RE = re.compile(r"\bhermes-hub\s+tasks\b[^\n;|&]*?>\s*['\"]?([\w./~-]+)")
_WAIT_CHECK_RE = re.compile(r"\bhermes\s+kanban\s+wait-check\s+task\s+(t_[0-9a-f]{6,})\b")
_CARD_ID_RE = re.compile(r"\bt_[0-9a-f]{6,}\b")
_ANY_SQL_WRITE_RE = re.compile(r"\b(?:UPDATE\s+\w+\s+SET|INSERT\s+(?:OR\s+\w+\s+)?INTO|DELETE\s+FROM|REPLACE\s+INTO|"
                               r"DROP\s+TABLE|ALTER\s+TABLE|VACUUM)\b", re.I)
_KANBAN_CLI_WRITE_RE = re.compile(r"\bhermes\s+kanban\b[^\n;|&]*\b(?:complete|block|unblock|archive|create|move|"
                                  r"comment|link|unlink|recover|assign|reclaim)\b")


def _shell_text(name: str, a: dict) -> str:
    return str(a.get("command") or "") if name == "terminal" else str(a.get("code") or "")


# agent-182d2d699c: a reply said "I moved it to the pool" about a card no call moved, and the real move later was
# refused ("is running: its worker moves it") inside a command that still exited 0, so no `<- ERROR` line marked it.
# After a board write (a `hermes kanban move|archive|unblock|edit|...` command, or a kanban_* write tool, direct or via
# tool_call) one `   <- MUT ok=<ids> refused=<ids>` line records which named cards it changed, from the whole call
# (the `->` line keeps only 140 chars of a bulk command). reply_check.claimed_mutation reads it.
MUTATION_CLI_RE = re.compile(r"\bhermes(?:-hub)?['\",\s]+(?:-p['\",\s]+\S+['\",\s]+)?kanban\b[^\n;|&]*?\b(?:move|archive|"
                             r"unblock|edit|reassign|assign|promote|reclaim|unarchive|retry|create)\b")
# a create (tool or CLI): the new id is only in its result
MUTATION_CREATE_RE = re.compile(r"\bhermes(?:-hub)?['\",\s]+(?:-p['\",\s]+\S+['\",\s]+)?kanban['\",\s]+create\b")
# a line that speaks for the whole call even without naming a card ("kanban move: ...", "Error: ...", "usage: ...")
MUTATION_GENERIC_RE = re.compile(r"^\s*(?:kanban \w+:|hermes(?: kanban)?:|error\b|usage:|traceback\b)", re.I)
MUTATION_READ_TOOLS = ("kanban_show", "kanban_list", "kanban_attachments", "kanban_comment", "kanban_heartbeat")
MUTATION_REFUSAL_RE = re.compile(
    r"\brefus\w*|\bcannot\b|\bcan['\u2019]t\b|\bcould ?n['\u2019]?o?t\b|\bnot allowed\b|\bforbidden\b|\bdenied\b"
    r"|\bunknown id\b|\bno such\b|\bnot found\b|\bits worker moves it\b|\bfailed\b|\berror\b|\bforeign_card\b",
    re.I)
MUTATION_DONE_RE = re.compile(r"^\s*(?:Moved|Archived|Unblocked|Edited|Reassigned|Assigned|Promoted|Reclaimed|"
                              r"Unarchived|Retried|Re-?placed)\b", re.I)
MUT_IDS_MAX = 30


def mutation_result_line(tool: str, args: Any, result: Any, status: Optional[str] = None) -> Optional[str]:
    """`   <- MUT ok=<ids> refused=<ids>` for a Kanban board write naming cards, else None. Per card: refused when a
    result line naming it (or, for a one-card call, any line) reads as a refusal; else changed when the call did not
    fail or a result line says it was (`Moved t_…`)."""
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    creates = False
    if name in ("terminal", "execute_code"):
        text = _shell_text(name, a)
        if not MUTATION_CLI_RE.search(text):
            return None
        creates = not _CARD_ID_RE.search(text) and bool(MUTATION_CREATE_RE.search(text))
    elif name == "tool_call":
        calls = [c for c in (a.get("calls") or []) if isinstance(c, dict)]
        writes = [c for c in calls if str(c.get("name") or "").rsplit("__", 1)[-1].startswith("kanban_")
                  and str(c.get("name") or "").rsplit("__", 1)[-1] not in MUTATION_READ_TOOLS]
        if not writes:
            return None
        creates = any(str(c.get("name") or "").rsplit("__", 1)[-1] == "kanban_create" for c in writes)
        # a create's parents/body ids are not changed by it; the other writes' ids are
        text = json.dumps([c for c in writes if str(c.get("name") or "").rsplit("__", 1)[-1] != "kanban_create"],
                          default=str)
    elif name.startswith("kanban_") and name not in MUTATION_READ_TOOLS:
        creates = name == "kanban_create"
        text = "" if creates else json.dumps(a, default=str)
    else:
        return None
    ids = list(dict.fromkeys(_CARD_ID_RE.findall(text)))
    d = _as_dict(result)
    if d is not None and name in ("terminal", "execute_code"):
        out = str(d.get("output") or "")
    else:  # a tool's JSON result: drop empty error fields so `"error": null` is not read as a refusal
        out = re.sub(r"[\"'](?:error|failed|refused)[\"']\s*:\s*(?:null|None|false|False|0|\"\"|''|\[\])", "",
                     str(result or ""))
    bad_call = failed(name, result, status)
    # a create names its new card only in the result ("I archived it and opened t_NEW")
    arg_ids = set(_CARD_ID_RE.findall(json.dumps(a, default=str)))
    created = ([c for c in dict.fromkeys(_CARD_ID_RE.findall(out)) if c not in ids and c not in arg_ids]
               if creates and not bad_call else [])
    if not ids:
        return f"   <- MUT ok={','.join(created[:MUT_IDS_MAX])}" if created else None
    lines = out.splitlines()
    ok, refused = [], []
    for cid in ids:
        # lines naming the card; for a one-card call also a generic line ("kanban move: ...", "Error: ..."), never
        # an unrelated read's output ("queue: ... this machine cannot lease it")
        mine = [l for l in lines if cid in l] or (
            [l for l in lines if MUTATION_GENERIC_RE.match(l)] if len(ids) == 1 else [])
        if any(MUTATION_DONE_RE.search(l) for l in mine if cid in l):
            ok.append(cid)
        elif any(MUTATION_REFUSAL_RE.search(l) for l in mine) or bad_call:
            refused.append(cid)
        else:
            ok.append(cid)
    ok += [c for c in created if c not in ok]
    return (f"   <- MUT ok={','.join(ok[:MUT_IDS_MAX])}"
            + (f" refused={','.join(refused[:MUT_IDS_MAX])}" if refused else ""))


def saved_read_files(tool: str, args: Any) -> list:
    """File names a `hermes-hub tasks ... > <file>` call saved its card list to (agent-a8184f8541)."""
    name = (tool or "").rsplit("__", 1)[-1]
    if name != "terminal":
        return []
    return [Path(m.group(1)).name for m in _SAVED_READ_RE.finditer(_shell_text(name, args or {}))]


def wait_check_not_yet(tool: str, args: Any, result: Any) -> bool:
    """`hermes kanban wait-check task <id>` exits 1 for "not yet" and prints `<id> <status>`: a read, not a failure."""
    name = (tool or "").rsplit("__", 1)[-1]
    m = _WAIT_CHECK_RE.search(_shell_text(name, args or {})) if name == "terminal" else None
    d = _as_dict(result) if m else None
    return bool(m and d and d.get("exit_code") == 1 and re.match(
        re.escape(m.group(1)) + r"\s+[a-z_-]+\s*$", str(d.get("output") or "").strip()))


def owner_read_forms(tool: str, args: Any, saved: Any = ()) -> list:
    """Names of OWNER_READ_SHELL_FORMS a terminal/execute_code call uses to read a card's state ([] when it is not a
    read-only look at a named card or board). `saved`: files an earlier hub_tasks read saved this session; a call
    that names a card and reads one of them is a hub_tasks read too (agent-a8184f8541)."""
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    if name not in ("terminal", "execute_code"):
        return []
    text = _shell_text(name, a)
    if not (_CARD_ID_RE.search(text) or KANBAN_DB_RE.search(text)):
        return []
    if writes_kanban_db(name, a) or (KANBAN_DB_RE.search(text) and _ANY_SQL_WRITE_RE.search(text)) \
            or _KANBAN_CLI_WRITE_RE.search(text):
        return []
    forms = [k for k, rx in OWNER_READ_SHELL_FORMS.items() if rx.search(text)]
    if name == "execute_code" and not forms and KANBAN_DB_RE.search(text) and re.search(r"\bsqlite3\b", text):
        forms = ["board_sql"]
    if not forms and _CARD_ID_RE.search(text) and any(
            f and re.search(r"(?<![\w.-])" + re.escape(f) + r"(?![\w-])", text) for f in saved or ()):
        forms = ["hub_tasks"]
    return forms


def owner_read_call(tool: str, args: Any, saved: Any = ()) -> bool:
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    if name in OWNER_READ_TOOLS:
        return True
    if name == "tool_call":
        return any(n in OWNER_READ_TOOLS for n in _call_names(tool, args))
    if name == "terminal" and (_OWNER_READ_CLI.search(str(a.get("command") or ""))
                               or _LIST_READ_CLI.search(str(a.get("command") or ""))):
        return True
    return bool(owner_read_forms(name, a, saved))


_BOARD_STATUS_RE = re.compile(r"(?<![\w-])(running|ready|todo|blocked|done|archived|triage|scheduled|review)(?![\w-])")
_SQL_TIME_RE = re.compile(r"\b(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)(?:\.\d+)?Z?\b")
_PS_ROW_RE = re.compile(r"^\s*(\d{2,})\s+((?:\d+-)?(?:\d+:)?\d+:\d\d)\s+([A-Za-z][\w<+]*)\s*$")


def _raw_owner_body(text: str, cards: list, now: float) -> str:
    """OK-line body for a plain-text owner read (sqlite rows, ps): the cards it named, the board status and the newest
    timestamp it printed (sqlite `datetime()` is UTC) with its age, a live worker pid, then the short state rows."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    short = [l for l in lines if len(l) <= 120]
    parts = [f"task={','.join(cards[:2])}"] if cards else []
    status = next((m.group(1) for l in short for m in [_BOARD_STATUS_RE.search(l)] if m), None)
    if status:
        parts.append(f"status={status}")
    times = [t for l in short for m in _SQL_TIME_RE.finditer(l) for t in [_ts(m.group(1))] if t and t <= now + 120]
    if times:
        at = max(times)
        parts.append(f"last=@ {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(at))} ({_ago(now - at)} ago)")
    ps = next((m for l in short for m in [_PS_ROW_RE.match(l)] if m), None)
    if ps:
        parts.append(f"pid={ps.group(1)} alive etime={ps.group(2)} stat={ps.group(3)}")
    rows = [l for l in short if "|" in l or _BOARD_STATUS_RE.search(l) or _PS_ROW_RE.match(l)]
    parts.append("rows: " + " ; ".join(rows or [" ".join(text.split())])[:160])
    return " ".join(parts)


def _task_list(obj: Any, depth: int = 0) -> Optional[tuple]:
    """(tasks, truncated) for the first list of Kanban task dicts in a list-read result (kanban_list's `tasks`, the
    CLI's `--json` array, or either inside a terminal/tool_call wrapper; JSON strings inside fields are parsed).
    tool_call's results wrapper puts the list 6 levels down (str>dict>list>dict>str>dict>list)."""
    if depth > 8:
        return None
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] in "{[":
            try:
                return _task_list(json.loads(s), depth + 1)
            except Exception:
                return None
        return None
    if isinstance(obj, list):
        tasks = [x for x in obj if isinstance(x, dict) and str(x.get("id") or "").startswith("t_") and x.get("status")]
        if tasks:
            return tasks, False
        return next((r for x in obj[:10] for r in [_task_list(x, depth + 1)] if r), None)
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("tasks"), list):
        found = _task_list(obj["tasks"], depth + 1)
        if found or not obj["tasks"]:
            return (found[0] if found else []), bool(obj.get("truncated"))
    return next((r for v in obj.values() if isinstance(v, (dict, list, str)) for r in [_task_list(v, depth + 1)] if r),
                None)


# `hermes kanban list` table row: `<glyph> t_<id>  <status>  <assignee>  <title>`
_LIST_ROW_RE = re.compile(r"^\s*\S?\s*(t_[0-9a-zA-Z]+)\s+([a-z_]+)\b", re.M)


def list_result_line(result: Any, now: Optional[float] = None) -> Optional[str]:
    """`   <- OK list: <id>=<status>(<age> ago) ... +N done` for a successful list read: every open card (not done or
    archived), oldest first, age from its newest started/completed/created time; None when nothing parses."""
    now = time.time() if now is None else now
    found = _task_list(result if isinstance(result, (dict, list)) else str(result or ""))
    if found is not None:
        tasks, truncated = found
        rows = []
        for t in sorted(tasks, key=lambda t: _ts(t.get("created_at")) or 0):
            at = max((x for x in (_ts(t.get(k)) for k in ("started_at", "completed_at", "created_at")) if x),
                     default=None)
            rows.append((str(t.get("id")), str(t.get("status")), f"({_ago(now - at)} ago)" if at else ""))
    else:
        d = _as_dict(result)
        text = str((d or {}).get("output") or (d or {}).get("result") or result or "")
        rows = [(m.group(1), m.group(2), "") for m in _LIST_ROW_RE.finditer(text)]
        truncated = False
        if not rows:
            return None
    closed = sum(1 for _, st, _ in rows if st in _CLOSED)
    tail = (f" +{closed} done" if closed else "") + (" (list truncated)" if truncated else "")
    out = "   <- OK list:"
    open_rows = [r for r in rows if r[1] not in _CLOSED]
    for i, (cid, st, age) in enumerate(open_rows):
        part, more = f" {cid}={st}{age}", f" +{len(open_rows) - i} more open"
        if len(out) + len(part) + len(more) + len(tail) > OK_LIST_LINE_MAX:
            out += more
            break
        out += part
    if not open_rows:
        out += " no open cards"
    return (out + tail)[:OK_LIST_LINE_MAX]


def _tasks_in(obj: Any, depth: int = 0) -> list:
    """(task, runs, events) for each Kanban task found in a tool result (JSON strings inside fields are parsed)."""
    if depth > 5:
        return []
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] not in "{[":  # a short text head before the JSON (agent-a8184f8541: a filter printing `list`)
            m = re.search(r"^[\[{]", s[:200], re.M)
            s = s[m.start():] if m else ""
        if s[:1] in "{[":
            try:
                return _tasks_in(json.loads(s), depth + 1)
            except Exception:
                return []
        return []
    if isinstance(obj, list):
        return [t for x in obj[:10] for t in _tasks_in(x, depth + 1)]
    if not isinstance(obj, dict):
        return []
    # Result formats differ (agent-773e2f779b): kanban_show puts runs/events beside `task`, cross_task nests them
    # inside it. Take the task's own lists when it has them, else the wrapper's.
    t = obj.get("task")
    if isinstance(t, dict) and t.get("status"):
        return [(t, _own_or(t, obj, "runs"), _own_or(t, obj, "events"))]
    if str(obj.get("id") or "").startswith("t_") and obj.get("status"):
        return [(obj, obj.get("runs") or [], obj.get("events") or [])]
    return [x for v in obj.values() if isinstance(v, (dict, list, str)) for x in _tasks_in(v, depth + 1)]


def _own_or(task: dict, outer: dict, key: str) -> list:
    own = task.get(key)
    return own if isinstance(own, list) and own else (outer.get(key) or [])


def _ago(secs: float) -> str:
    secs = max(0, int(secs))
    for unit, size, limit in (("s", 1, 90), ("m", 60, 90 * 60), ("h", 3600, 48 * 3600)):
        if secs < limit:
            return f"{secs // size}{unit}"
    return f"{secs // 86400}d"


def _ts(v: Any) -> Optional[float]:
    """Epoch seconds from epoch s/ms (number or numeric string) or an ISO-8601 string (`...Z` or with offset)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        s = str(v).strip()
        if not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", s):
            return None
        try:
            d = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s)
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return f / 1000 if f > 1e12 else f


# Field names per format: kanban_show runs carry `status` + epoch `started_at`, cross_task runs carry `outcome` and
# no time; kanban_show events carry epoch `created_at`, cross_task events an ISO `at`.
_RUN_STATE = ("status", "outcome")
_RUN_TIME = ("started_at", "ended_at")
_EVENT_TIME = ("created_at", "at")


def _first(d: dict, keys: tuple) -> Any:
    return next((d[k] for k in keys if d.get(k) not in (None, "")), None)


def _first_ts(d: dict, keys: tuple) -> Optional[float]:
    return next((t for t in (_ts(d.get(k)) for k in keys) if t), None)


def _task_summary(task: dict, runs: list, events: list, now: float) -> str:
    parts = [f"task={task.get('id')}" if task.get("id") else "", f"status={task.get('status')}"]
    # `hermes-hub tasks` records carry one `run` dict, no runs/events list (agent-a8184f8541)
    runs = [r for r in runs if isinstance(r, dict)] or ([task["run"]] if isinstance(task.get("run"), dict) else [])
    state = None
    if runs:
        # newest by time when runs carry one, else by id (cross_task lists them oldest first, untimed)
        last = max(enumerate(runs), key=lambda ir: (_first_ts(ir[1], _RUN_TIME) or 0, ir[1].get("id") or 0, ir[0]))[1]
        state = _first(last, _RUN_STATE)
        if state:
            parts.append(f"run={state}")
    if not state and task.get("latest_summary"):
        parts.append("summary=" + " ".join(str(task["latest_summary"]).split())[:60])
    evs = [(t, i, e) for i, e in enumerate(events) if isinstance(e, dict) for t in [_first_ts(e, _EVENT_TIME)] if t]
    if evs:
        at, _, e = max(evs, key=lambda tie: tie[:2])  # same-second events: the later-listed one is newer
        parts.append(f"last={e.get('kind')} @ {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(at))} ({_ago(now - at)} ago)")
    elif task.get("_gw") or task.get("gw"):  # a `hermes-hub tasks` record: its newest lifecycle stamp
        stamps = [(t, k) for k in ("created", "started", "completed") for t in [_ts(task.get(f"{k}_at"))]
                  if t and t <= now + 120]
        if stamps:
            at, kind = max(stamps)
            parts.append(f"last={kind} @ {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(at))} ({_ago(now - at)} ago)")
        parts.append(f"gw={task.get('_gw') or task.get('gw')}")
    if str(task.get("status")) in QUEUED_STATUSES and evs:  # agent-a0262d55e5: queue age, comments ignored
        since, notes = queue_facts_from_events([(str(e.get("kind")), t) for t, _, e in evs], now)
        qt = queue_text({"status": str(task.get("status")), "ready_since": since, "stall_notes": notes}, now)
        if qt:
            parts.append(qt)
    if str(task.get("status")) == "scheduled" and task.get("id"):
        parts.append(_card_probe_text(str(task["id"]), now))  # agent-61b50f34ae: is its wake probe still running?
    return " ".join(p for p in parts if p)


# agent-19504d5444: an orchestrator's own in-session subagent is an owner too. A `delegate_task(action=list)` that
# found it running got no OK line, so the judges held a true "I verified its recovery subagent is running" reply.
# A successful list gets `<- OK subagents: <id>=<status>(<running for>) goal=<head> ...` (or `none live`).
SUBAGENT_GOAL_HEAD = 120


def subagent_list_call(tool: str, args: Any) -> bool:
    a = args if isinstance(args, dict) else {}
    return (tool or "").rsplit("__", 1)[-1] == "delegate_task" and str(a.get("action") or "") == "list"


def subagent_list_line(result: Any) -> Optional[str]:
    d = result if isinstance(result, dict) else _as_dict(result)
    if not isinstance(d, dict) or not isinstance(d.get("subagents"), list):
        return None
    segs = []
    for e in d["subagents"]:
        if not isinstance(e, dict):
            continue
        secs = e.get("running_seconds")
        age = f"({_ago(float(secs))})" if isinstance(secs, (int, float)) else ""
        goal = " ".join(str(e.get("goal") or "").split())[:SUBAGENT_GOAL_HEAD]
        segs.append(f"{e.get('subagent_id')}={e.get('status')}{age}" + (f" goal={goal}" if goal else ""))
    for e in d.get("finished_awaiting_batch") or []:
        if isinstance(e, dict):
            segs.append(f"{e.get('subagent_id')}={e.get('status') or 'finished'}(awaiting batch)")
    return ("   <- OK subagents: " + (" | ".join(segs) if segs else "none live"))[:OK_LIST_LINE_MAX]


# agent-9382d717aa: a subagent spawned one turn earlier is the started fix of a follow-up turn's "X is underway", but
# the judges saw only this turn's log (prev_turn_section drops the previous turn after 2+ calls) and held the reply as
# report_only. Before judging, the coach reads core's live registry and writes one `<- OK subagents: ... [live
# registry]` line for this session's subagents still running and started under LIVE_SUBAGENT_MAX_AGE_S ago.
LIVE_SUBAGENT_MAX_AGE_S = 3600
LIVE_REGISTRY_TAG = "[live registry]"


def registry_subagents() -> list:
    """core's running-subagent records (tools.delegate_tool_registry), [] when core or the registry is unavailable."""
    try:
        from tools.delegate_tool_registry import list_active_subagents
        recs = list_active_subagents()
        return [r for r in recs if isinstance(r, dict)] if isinstance(recs, list) else []
    except Exception:
        return []


def live_subagents_line(sid: str, records: list, now: Optional[float] = None) -> Optional[str]:
    """`   <- OK subagents: <id>=running(<age>) goal=<head> ... [live registry]` for `sid`'s fresh running subagents."""
    if not sid:
        return None
    now = time.time() if now is None else now
    segs = []
    for r in records or []:
        started = r.get("started_at") if isinstance(r, dict) else None
        if (str(r.get("owner_agent_session_id") or "") != sid or str(r.get("status") or "") != "running"
                or not isinstance(started, (int, float)) or not 0 <= now - started <= LIVE_SUBAGENT_MAX_AGE_S):
            continue
        goal = " ".join(str(r.get("goal") or "").split())[:SUBAGENT_GOAL_HEAD]
        segs.append(f"{r.get('subagent_id')}=running({_ago(now - started)})" + (f" goal={goal}" if goal else ""))
    if not segs:
        return None
    tail = " " + LIVE_REGISTRY_TAG
    return ("   <- OK subagents: " + " | ".join(segs))[:OK_LIST_LINE_MAX - len(tail)] + tail


# agent-ef1e146131 (dup of agent-f4adc31e67): a steer-only turn showed the judges `-> delegate_task(action=steer, ...)`
# and nothing else, both for a live subagent and for one that had already finished (core answers the latter with a
# non-error `already_finished`/`finishing` payload, tools/delegate_tool_registry._finished_payload). Core returns
# `queued` only for a live record that accepts steering, so a queued steer is itself a liveness read of that subagent.
def subagent_steer_call(tool: str, args: Any) -> bool:
    a = args if isinstance(args, dict) else {}
    return (tool or "").rsplit("__", 1)[-1] == "delegate_task" and str(a.get("action") or "") == "steer"


def subagent_steer_line(args: Any, result: Any) -> Optional[str]:
    d = result if isinstance(result, dict) else _as_dict(result)
    if not isinstance(d, dict) or d.get("error"):
        return None
    sid = d.get("subagent_id") or (args if isinstance(args, dict) else {}).get("subagent_id")
    status = str(d.get("status") or "")
    if not sid or not status:
        return None
    if status == "queued":
        return f"   <- OK steer queued: {sid} (live, accepting steer)"
    return f"   <- OK steer NOT delivered: {sid}={status} (not running)"


# agent-9ac78980e2 / agent-61f2644a68: owner credit came only from what the agent's own read printed. A true "that
# card is running now" with no read this turn failed, and a status-only sqlite read of a todo card behind a running
# parent showed no age. The coach runs on the host that holds the board, so it reads the card itself: read-only,
# one indexed query per table, 2 s busy timeout, every error fail-open (None).
BOARD_TIMEOUT_S = 2.0
BOARD_MAX_PARENTS = 2
_OPEN_PARENT_ORDER = ("running", "claimed", "review", "ready", "todo", "scheduled", "triage", "blocked")
_FAILED_RUN_RE = re.compile(r"crash|fail|timed_out|timeout|error|gave_up|spawn_failed", re.I)


def board_dbs() -> list:
    """This host's Kanban board dbs: COACH_BOARD_DBS (os.pathsep list, set by tests and replays) when set, else
    core's board list, else HERMES_KANBAN_DB / <home>/kanban.db plus <home>/kanban/boards/*/kanban.db."""
    env = os.environ.get("COACH_BOARD_DBS")
    if env is not None:
        return [p for p in env.split(os.pathsep) if p and Path(p).is_file()]
    try:
        from hermes_cli import kanban_session_activity as ksa  # type: ignore
        return [str(p) for p in ksa._board_db_paths()]
    except Exception:
        pass
    root = Path(os.environ.get("HERMES_KANBAN_HOME") or os.environ.get("HERMES_HOME")
                or Path.home() / ".hermes")
    paths = [Path(os.environ["HERMES_KANBAN_DB"])] if os.environ.get("HERMES_KANBAN_DB") else [root / "kanban.db"]
    paths += _board_db_files(root / "kanban" / "boards")
    return [str(p) for p in paths if p.is_file()]


def shadow_dbs() -> list:
    """This host's replicas of other gateways' boards (agent-a8184f8541): the hub keeps one per board under
    <kanban home>/kanban/sync-shadow/<board>.db (created_on names the card's home gateway). COACH_SHADOW_DBS
    (os.pathsep list) overrides; a COACH_BOARD_DBS override without it reads none, so tests and replays never see
    this host's real replicas."""
    env = os.environ.get("COACH_SHADOW_DBS")
    if env is not None:
        return [p for p in env.split(os.pathsep) if p and Path(p).is_file()]
    if os.environ.get("COACH_BOARD_DBS") is not None:
        return []
    root = None
    if os.environ.get("HERMES_KANBAN_HOME"):
        root = Path(os.environ["HERMES_KANBAN_HOME"])
    else:
        try:
            from hermes_cli import kanban_db  # type: ignore
            root = Path(kanban_db.kanban_home())
        except Exception:
            root = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    try:
        return [str(p) for p in sorted((root / "kanban" / "sync-shadow").glob("*.db")) if p.is_file()]
    except OSError:
        return []


def _board_connect(path: str):
    import sqlite3
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=BOARD_TIMEOUT_S)
        c.execute("select 1 from sqlite_master limit 1")
        return c
    except sqlite3.OperationalError:  # a WAL db with its -wal/-shm gone: rw + query_only reads the same rows
        c = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=BOARD_TIMEOUT_S)
        c.execute("PRAGMA query_only=ON")
        return c


# agent-a0262d55e5: `last=` counts comments, so a chat's own stall comments made a card ready and unclaimed for 83
# min look fresh, and nothing showed how often it had been nudged. For a ready or todo card the facts carry
# `ready_since` (its newest queue-entry event: created, promoted, released, requeued after a crash or lost worker,
# a claim that didn't stick; comments and other notes ignored) and `stall_notes` (comments since then).
QUEUE_ENTRY_KINDS = ("created", "promoted", "promoted_manual", "released", "unblocked", "reclaimed", "reopened",
                     "owner_wake_requeue", "changes_requested", "condition_met", "continuation_woken", "crashed",
                     "timed_out", "worker_lost", "owner_restart_lost", "self_heal_requeue", "claimed", "spawned",
                     "moved", "restart_resume", "gave_up", "oom_killed")
QUEUED_STATUSES = ("ready", "todo")
STALL_NOTE_KIND = "commented"


def queue_facts_from_events(events: list, now: float) -> tuple:
    """(ready_since, stall_notes) from a card's (kind, epoch) events up to `now`; (None, 0) with no entry event."""
    evs = [(k, t) for k, t in events if t is not None and t <= now + 1]
    since = max((t for k, t in evs if k in QUEUE_ENTRY_KINDS), default=None)
    if since is None:
        return None, 0
    return since, sum(1 for k, t in evs if k == STALL_NOTE_KIND and t >= since)


def queue_text(facts: dict, now: float) -> str:
    """`ready_for=<age> stall_notes=<n>` for a ready/todo card with a known queue entry, else ""."""
    if not isinstance(facts, dict) or facts.get("status") not in QUEUED_STATUSES or not facts.get("ready_since"):
        return ""
    return f"ready_for={_ago(now - facts['ready_since'])} stall_notes={int(facts.get('stall_notes') or 0)}"


# agent-8381864e1e: a ready card at priority 0 behind ~55 other ready cards sat 7 h while three replies called it the
# started fix; a priority bump started it in 26 s. A ready card's facts carry `queue` = {prio, ahead, running, max}:
# `ahead` counts ready, unclaimed cards on the same board the dispatcher picks first (priority DESC, created_at ASC),
# `running` the board's running cards, `max` the host's kanban.max_in_progress (None when unknown).
def max_in_progress_slots() -> Optional[int]:
    """COACH_KANBAN_MAX_IN_PROGRESS (tests/replays; 0 = unknown), else core's resolved kanban.max_in_progress."""
    raw = os.environ.get("COACH_KANBAN_MAX_IN_PROGRESS")
    if raw is not None:
        try:
            return int(raw) if int(raw) > 0 else None
        except ValueError:
            return None
    try:
        from hermes_cli.kanban_db_dispatch import configured_max_in_progress, resolve_max_in_progress  # type: ignore
        v = resolve_max_in_progress(configured_max_in_progress())
        return int(v) if v and int(v) > 0 else None
    except Exception:
        return None


def _queue_position(conn, card_id: str) -> Optional[dict]:
    """{prio, ahead, running, max} for a ready card, read-only; None on any read failure (fail-open)."""
    try:
        row = conn.execute("select coalesce(priority, 0), created_at from tasks where id=?", (card_id,)).fetchone()
        if not row:
            return None
        prio, created = int(row[0] or 0), row[1]
        ahead = conn.execute(
            "select count(*) from tasks where status='ready' and id<>? and coalesce(claim_lock,'')='' and "
            "(coalesce(priority,0)>? or (coalesce(priority,0)=? and created_at<?))",
            (card_id, prio, prio, created)).fetchone()[0]
        running = conn.execute("select count(*) from tasks where status='running'").fetchone()[0]
    except Exception:
        return None
    return {"prio": prio, "ahead": int(ahead), "running": int(running), "max": max_in_progress_slots()}


def queue_position_text(facts: dict) -> str:
    """`prio=<p> ahead=<n> slots=<running>/<max|?>` for a ready card whose position was read, else ""."""
    q = facts.get("queue") if isinstance(facts, dict) else None
    if not q:
        return ""
    return f"prio={q['prio']} ahead={q['ahead']} slots={q['running']}/{q['max'] or '?'}"


def deep_in_queue(facts: dict) -> bool:
    """A ready card with at least max_in_progress cards ahead of it: the dispatcher won't reach it soon. False when
    the position or the slot count is unknown (fail-open)."""
    q = facts.get("queue") if isinstance(facts, dict) else None
    return bool(q and q.get("max") and q["ahead"] >= q["max"])


def board_card_facts(card_id: str, now: Optional[float] = None, dbs: Optional[list] = None) -> Optional[dict]:
    """A card's state on this host's boards as of `now` (events after `now` are ignored, for replays):
    {id, status, created_at, claimed_at, last_kind, last_at, run, run_failed, waits_on: [(id, status, age_s)],
    ready_since, stall_notes, replica, home}. With `dbs` None, a card on no local board is looked up in this
    host's replicas of other gateways' boards (shadow_dbs; replica=True, home=<created_on>). None when no
    board has the card or every read fails."""
    now = time.time() if now is None else now
    if dbs is not None:
        return _card_facts_in(card_id, now, dbs, replica=False)
    facts = _card_facts_in(card_id, now, board_dbs(), replica=False)
    if facts is None:
        try:
            facts = _card_facts_in(card_id, now, shadow_dbs(), replica=True)
        except Exception:
            facts = None
    return facts


def _card_facts_in(card_id: str, now: float, paths: list, replica: bool) -> Optional[dict]:
    for path in paths:
        try:
            conn = _board_connect(path)
        except Exception:
            continue
        try:
            row = conn.execute("select status, created_at from tasks where id=?", (card_id,)).fetchone()
            if not row:
                continue
            ev = conn.execute("select kind, created_at from task_events where task_id=? and created_at<=? "
                              "order by created_at desc, id desc limit 1", (card_id, now)).fetchone()
            cl = conn.execute("select max(created_at) from task_events where task_id=? and kind='claimed' "
                              "and created_at<=?", (card_id, now)).fetchone()
            try:
                run = conn.execute("select coalesce(outcome, status) from task_runs where task_id=? and "
                                   "started_at<=? order by started_at desc, id desc limit 1",
                                   (card_id, now)).fetchone()
            except Exception:
                run = None
            waits = []
            try:
                for pid, st in conn.execute(
                        "select t.id, t.status from task_links l join tasks t on t.id=l.parent_id "
                        "where l.child_id=? and t.status not in ('done','archived')", (card_id,)).fetchall():
                    pe = conn.execute("select max(created_at) from task_events where task_id=? and created_at<=?",
                                      (pid, now)).fetchone()
                    age = (now - pe[0]) if pe and pe[0] else None
                    waits.append((str(pid), str(st), age))
            except Exception:
                waits = []
            rank = {s: i for i, s in enumerate(_OPEN_PARENT_ORDER)}
            waits.sort(key=lambda w: (rank.get(w[1], len(rank)), w[2] if w[2] is not None else 1e18))
            run_state = str(run[0]) if run and run[0] else None
            probe = _wake_probe(conn, card_id, now) if str(row[0]) == "scheduled" else None
            wake = _timed_wake(conn, card_id, now) if str(row[0]) == "scheduled" else None
            home = None
            if replica:
                try:
                    h = conn.execute("select created_on from tasks where id=?", (card_id,)).fetchone()
                    home = str(h[0]) if h and h[0] else None
                except Exception:
                    home = None
            ready_since, notes = None, 0
            if str(row[0]) in QUEUED_STATUSES:
                try:
                    qs = conn.execute(
                        "select kind, created_at from task_events where task_id=? and created_at<=? and kind in "
                        f"({','.join('?' * (len(QUEUE_ENTRY_KINDS) + 1))})",
                        (card_id, now, *QUEUE_ENTRY_KINDS, STALL_NOTE_KIND)).fetchall()
                    ready_since, notes = queue_facts_from_events([(str(k), _ts(t)) for k, t in qs], now)
                except Exception:
                    ready_since, notes = None, 0
            queue = _queue_position(conn, card_id) if str(row[0]) == "ready" else None
            return {"id": card_id, "status": str(row[0]), "created_at": _ts(row[1]),
                    "ready_since": ready_since, "stall_notes": notes, "queue": queue,
                    "claimed_at": _ts(cl[0]) if cl and cl[0] else None,
                    "last_kind": str(ev[0]) if ev else None, "last_at": _ts(ev[1]) if ev else None,
                    "run": run_state, "run_failed": bool(run_state and _FAILED_RUN_RE.search(run_state)),
                    "waits_on": waits[:BOARD_MAX_PARENTS], "probe": probe, "wake": wake, "db": str(path),
                    "replica": replica, "home": home}
        except Exception:
            continue
        finally:
            try:
                conn.close()
            except Exception:
                pass
    return None


# agent-61b50f34ae: a scheduled card parked on a wake_check probe (the Kanban protocol's own wait: kanban_schedule +
# wake_check + awaiting) looked identical to a dead park, since its newest event is the episode start, often days old.
# The probe's own run record (task_wake_checks.last_at/every/last_rc) says whether the dispatcher is still checking:
# live = it ran within one extra interval of its schedule (at least PROBE_SLACK_S) and last exited 0/1 (met / not
# yet); a probe that stopped running or exits 2+ (broken) is stale. Episode checks/first_at are shown when present.
PROBE_SLACK_S = 900


def _wake_probe(conn, card_id: str, now: float) -> Optional[dict]:
    """{live, last_s, every, rc, checks, since_s} for a card's wake probe, or None (no probe row / no table)."""
    try:
        w = conn.execute("select every, last_at, last_rc, fails from task_wake_checks where task_id=? and "
                         "coalesce(purpose,'wake')='wake'", (card_id,)).fetchone()
    except Exception:
        return None
    if not w:
        return None
    try:
        ep = conn.execute("select first_at, checks from task_wake_episodes where task_id=?", (card_id,)).fetchone()
    except Exception:
        ep = None
    every = int(w[0] or 0)
    last = _ts(w[1]) if w[1] else None
    last_s = (now - last) if last else None
    rc = w[2]
    live = bool(last_s is not None and -120 <= last_s <= every + max(every, PROBE_SLACK_S)
                and rc in (0, 1) and int(w[3] or 0) < 3)
    return {"live": live, "last_s": last_s, "every": every, "rc": rc,
            "checks": int(ep[1]) if ep and ep[1] is not None else None,
            "since_s": (now - ep[0]) if ep and ep[0] else None}


def probe_text(facts: dict) -> str:
    """`probe=live(rc=1 last=10m every=30m checks=77 since=1d)` / `probe=stale(...)`, or "" without a probe."""
    p = facts.get("probe") if isinstance(facts, dict) else None
    if not p:
        return ""
    bits = [f"rc={p['rc']}" if p.get("rc") is not None else "rc=?",
            f"last={_ago(p['last_s'])}" if p.get("last_s") is not None else "last=never",
            f"every={_ago(p['every'])}" if p.get("every") else ""]
    if p.get("checks") is not None:
        bits.append(f"checks={p['checks']}")
    if p.get("since_s") is not None:
        bits.append(f"since={_ago(p['since_s'])}")
    return f"probe={'live' if p.get('live') else 'stale'}(" + " ".join(b for b in bits if b) + ")"


# agent-93c5dbebae: the protocol's other wait is a timed wake (kanban_continue(resume_after_seconds=N), or a
# kanban_schedule timed park). The dispatcher wakes the card at the `wake_at` its parking event (`continued` /
# `scheduled`) carries; without that fact a card due in 12 min looked like a dead park. Core reads the same payload
# with kanban_continuation.pending_wake_payload; the coach falls back to reading `wake_at` itself when core is absent.
# A wake more than WAKE_HORIZON_S ahead is `later`, one past due by under PROBE_SLACK_S is `due` (the dispatcher's
# tick), and one past due by more is `overdue`: the card should have woken and didn't.
WAKE_HORIZON_S = 24 * 3600
_PARK_EVENT_KINDS = ("continued", "scheduled")


def _pending_wake_payload(kind: str, payload: Any) -> Optional[dict]:
    try:
        from hermes_cli.kanban_continuation import pending_wake_payload
        return pending_wake_payload(kind, payload)
    except Exception:
        pass
    if kind not in _PARK_EVENT_KINDS:
        return None
    d = payload if isinstance(payload, dict) else _as_dict(payload)
    return d if isinstance(d, dict) and isinstance(d.get("wake_at"), (int, float)) else None


def _timed_wake(conn, card_id: str, now: float) -> Optional[dict]:
    """{at_s, due_in_s, kind: continue|clock} from the parking event that holds a scheduled card, or None."""
    try:
        ev = conn.execute("select kind, payload from task_events where task_id=? and created_at<=? and kind in "
                          f"({','.join('?' * len(_PARK_EVENT_KINDS))}) order by id desc limit 1",
                          (card_id, now, *_PARK_EVENT_KINDS)).fetchone()
    except Exception:
        return None
    if not ev:
        return None
    p = _pending_wake_payload(str(ev[0]), ev[1])
    if not p:
        return None
    at = float(p["wake_at"])
    at = int(at) if at == int(at) else at
    return {"at_s": at, "due_in_s": int(round(at - now)), "kind": "continue" if ev[0] == "continued" else "clock"}


def wake_text(facts: dict) -> str:
    """`wake=in(12m kind=continue)` / `wake=due(3m ago kind=clock)` / `wake=overdue(2h kind=..)` /
    `wake=later(3d kind=..)`, or "" without a timed wake."""
    w = facts.get("wake") if isinstance(facts, dict) else None
    if not w or not isinstance(w.get("due_in_s"), (int, float)):
        return ""
    d, k = w["due_in_s"], f"kind={w.get('kind') or '?'}"
    if d > WAKE_HORIZON_S:
        return f"wake=later({_ago(d)} {k})"
    if d >= 0:
        return f"wake=in({_ago(d)} {k})"
    if -d <= PROBE_SLACK_S:
        return f"wake=due({_ago(-d)} ago {k})"
    return f"wake=overdue({_ago(-d)} {k})"


def _wait_text(facts: dict) -> str:
    return " ".join(t for t in (probe_text(facts), wake_text(facts)) if t)


def _card_probe_text(card_id: str, now: float) -> str:
    """The scheduled card's wait facts (wake probe and timed wake) from this host's boards, "" without any."""
    try:
        facts = board_card_facts(card_id, now=now)
    except Exception:
        return ""
    return _wait_text(facts) if facts else ""


def _waits_text(facts: dict) -> str:
    return " ".join(f"waits_on={pid}:{st}" + (f"({_ago(age)})" if age is not None else "")
                    for pid, st, age in facts.get("waits_on") or [])


BOARD_LINE_PREFIX = "   <- BOARD"


def board_fact_line(facts: dict, now: Optional[float] = None) -> str:
    """`   <- BOARD task=<id> status=<s> created=<age> claimed=<age|never> run=<state|none> last=<age>(<kind>)
    [waits_on=<parent>:<status>(<age>)]`: the coach's own read of a card the reply names (reply_check)."""
    now = time.time() if now is None else now

    def age(t):
        return _ago(now - t) if t else "?"
    parts = [f"task={facts['id']}", f"status={facts['status']}", f"created={age(facts.get('created_at'))}",
             f"claimed={age(facts['claimed_at']) if facts.get('claimed_at') else 'never'}",
             f"run={facts.get('run') or 'none'}"]
    if facts.get("last_at"):
        parts.append(f"last={age(facts['last_at'])}({facts.get('last_kind')})")
    qt = queue_text(facts, now)
    if qt:
        parts.append(qt)
    qp = queue_position_text(facts)
    if qp:
        parts.append(qp)
    pr = _wait_text(facts)
    if pr:
        parts.append(pr)
    w = _waits_text(facts)
    if facts.get("replica"):  # agent-a8184f8541: read from this host's replica of the card's home board
        w = (w + " " if w else "") + f"home={facts.get('home') or '?'} (replica)"
    return (f"{BOARD_LINE_PREFIX} " + " ".join(parts) + (f" {w}" if w else ""))[:OK_LINE_MAX]


def _with_board_facts(body: str, cards: list, now: float) -> str:
    """A raw owner-read body that printed no timestamp gets the card's newest event (and, for a queued or parked
    card, its unfinished parents) from this host's board (agent-61f2644a68). Unchanged when the board has nothing."""
    if not cards:
        return body
    if "last=" in body:
        pr = _card_probe_text(cards[0], now) if "status=scheduled" in body else ""
        if not pr:
            return body
        head, sep, rows = body.partition(" rows: ")
        return f"{head} {pr}{sep}{rows}" if sep else f"{body} {pr}"
    try:
        facts = board_card_facts(cards[0], now=now)
    except Exception:
        facts = None
    if not facts or not facts.get("last_at"):
        return body
    add = (f"last={facts.get('last_kind')} @ {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(facts['last_at']))} "
           f"({_ago(now - facts['last_at'])} ago)")
    if _wait_text(facts):
        add += " " + _wait_text(facts)
    if facts["status"] in ("todo", "ready", "scheduled", "blocked", "triage") and facts.get("waits_on"):
        add += " " + _waits_text(facts)
    head, sep, rows = body.partition(" rows: ")
    return f"{head} {add}{sep}{rows}" if sep else f"{body} {add}"


def session_result_line(tool: str, args: Any, result: Any, now: Optional[float] = None) -> Optional[str]:
    """Observed transcript activity, not an assertion that the remote owner is running."""
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    if name not in ("cross_session", "tool_call"):
        return None
    d = result if isinstance(result, dict) else _as_dict(result)
    if not isinstance(d, dict) or d.get("error") or d.get("ok") is False:
        return None
    if name == "tool_call":
        # Pair each result with its call; never borrow an unrelated successful payload.
        calls, results = a.get("calls"), d.get("results")
        if not isinstance(calls, list) or not isinstance(results, list) or len(calls) != len(results):
            return None
        lines = []
        for call, res in zip(calls, results):
            if not isinstance(call, dict) or not isinstance(res, dict):
                continue
            if str(call.get("name") or "").rsplit("__", 1)[-1] != "cross_session":
                continue
            if res.get("name") != call.get("name") or res.get("error") or res.get("status") == "error":
                continue
            line = session_result_line(call["name"], call.get("arguments"), res.get("result"), now)
            if line:
                lines.append(line)
        return "\n".join(lines) if lines else None
    if name != "cross_session" or a.get("action") != "read" or d.get("ok") is not True:
        return None
    messages = d.get("messages")
    target = " ".join(str(a.get("target") or d.get("ref") or "").split())[:160]
    if not target or not isinstance(messages, list):
        return None
    try:
        rows = [(at, i, m) for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role")
                for at in [_ts(m.get("at"))] if at is not None]
        if not rows:
            return None
        at, _, last = max(rows, key=lambda row: row[:2])
        stamp = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        age = _ago((time.time() if now is None else now) - at)
        role = " ".join(str(last["role"]).split())[:24]
        excerpt = " ".join(str(last.get("content") or "").split())[:160]
        return (f"   <- OK session {target}: last={role} @ {stamp} ({age} ago) "
                f"excerpt={json.dumps(excerpt, ensure_ascii=False)}")[:OK_LINE_MAX]
    except (ValueError, TypeError, OverflowError, OSError):
        return None



# agent-1b6c276b0a: a session_outcome wait that could not link its card returned ok/declared, and the judges read the
# bare `-> session_outcome(...)` call as an armed watch. One `<- OK wait` line carries whether it wakes the chat.
_WAIT_UNLINKED_RE = re.compile(r"\bNothing will wake this chat for ([^.]+)\.")


def wait_result_line(tool: str, args: Any, result: Any) -> Optional[str]:
    """`   <- OK wait wakes_chat=<bool> ...` for a session_outcome wait whose result reports wakes_chat, else None.
    Callers skip failed calls."""
    if (tool or "").rsplit("__", 1)[-1] != "session_outcome":
        return None
    if not isinstance(args, dict) or str(args.get("kind") or "") != "wait":
        return None
    d = _as_dict(result)
    if not isinstance(d, dict) or not isinstance(d.get("wakes_chat"), bool):
        return None
    body = f"wait wakes_chat={'true' if d['wakes_chat'] else 'false'}"
    linked = [str(c) for c in d.get("linked") or []]
    if linked:
        body += " linked=" + ",".join(linked[:4])
    m = _WAIT_UNLINKED_RE.search(str(d.get("warning") or ""))
    if m:
        body += " unlinked=" + m.group(1).replace(" ", "")
    return f"   <- OK {body}"[:OK_LINE_MAX]


# agent-f0722b8b79: an approved run stalled 2 hours on a decide tile whose choices were "Go now: <a>" / "Go now: <b>" /
# "Hold". Two or more go choices mean the run is settled and only a detail is open. The ask is a tool call, so the
# reply's wording never showed it: this line puts it in the turn log, and reply_check.go_variant_ask makes `confirm`
# a candidate from it. Go labels come from go_option(), matching the approval path.
GO_VARIANTS_LINE = "   <- decide go_variants="
_GO = re.compile(r"^(?:now|right\s+now|yes|go(?:\s+ahead)?|approve|do\s+it(?:\s+now)?|run\s+it(?:\s+now)?|proceed|asap|"
                 r"when\s+(?:it'?s\s+)?idle|(?:once|after)\s+(?:it'?s\s+)?idle|tonight|immediately|start\s+now)[.!]?$", re.I)
_GO_PREFIX = re.compile(r"^(?:approve|go(?:\s+now|\s+ahead)?|yes)(?:\s|[:,—–-]|$)", re.I)
_NO_GO = re.compile(r"\b(?:no|not|don['’]?t|later|wait|hold|skip|never|cancel|stop|pause|defer|tomorrow|"
                    r"if|unless|maybe|perhaps|might|pending|possibly|probably)\b", re.I)


def _ws(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _coach_off(*names: str, sid: str = "", log=None) -> bool:
    """True when coach's per-rule off-list (off.py: COACH_OFF / settings.off) names any of `names`."""
    try:
        import importlib.util as _ilu
        import sys as _sys
        from pathlib import Path as _P
        cache = _sys.modules.get("_coach_module_cache")
        if cache is None:
            spec = _ilu.spec_from_file_location("_coach_module_cache", _P(__file__).resolve().parent / "module_cache.py")
            assert spec and spec.loader
            cache = _ilu.module_from_spec(spec)
            spec.loader.exec_module(cache)
            cache = _sys.modules.setdefault("_coach_module_cache", cache)
        return bool(cache.load_sibling(_P(__file__).resolve().parent, "off").is_off(*names, sid=sid, log=log))
    except Exception:
        return False


def go_option(label: str) -> bool:
    """Clear go/approve prefixes approve; negative or conditional labels never do."""
    label = _ws(label).strip()
    return bool(_GO.fullmatch(label) or _GO_PREFIX.match(label)) and not _NO_GO.search(label)


def go_labels(choices: Any) -> list:
    """The go labels among a decide item's choices (dicts with a label, or bare strings)."""
    out = []
    for c in choices if isinstance(choices, list) else []:
        label = c.get("label") if isinstance(c, dict) else c
        if isinstance(label, str) and label.strip() and go_option(" ".join(label.split())):
            out.append(" ".join(label.split()))
    return out


def decide_go_line(tool: str, args: Any, result: Any = None, refused: bool = False) -> Optional[str]:
    """`   <- decide go_variants=<n>: "<a>" | "<b>"[ why_not_default=...][ refused]` for a session_outcome decide (direct
    or via tool_call) with an item of two or more go choices, else None."""
    a = args if isinstance(args, dict) else {}
    name = (tool or "").rsplit("__", 1)[-1]
    calls = ([(name, a)] if name != "tool_call" else
             [(str((c or {}).get("name") or "").rsplit("__", 1)[-1], (c or {}).get("arguments"))
              for c in a.get("calls") or [] if isinstance(c, dict)])
    for n, ca in calls:
        if n != "session_outcome" or not isinstance(ca, dict) or ca.get("kind") != "decide":
            continue
        for it in ca.get("items") or []:
            if not isinstance(it, dict):
                continue
            go = go_labels(it.get("choices"))
            if len(go) < 2:
                continue
            body = f"{GO_VARIANTS_LINE}{len(go)}: " + " | ".join(json.dumps(g) for g in go[:4])
            why = " ".join(str(it.get("why_not_default") or "").split())
            if why:
                body += f" why_not_default={json.dumps(why[:160])}"
            d = _as_dict(result)
            if refused or (isinstance(d, dict) and d.get("ok") is False):
                body += " refused"
            return body[:OK_LINE_MAX + 200]
    return None


# agent-a679e846ca: the report_only judges clear an item the user chose to drop or rescope only when a tool log shows
# where his decision is recorded ("a card read or comment carrying the decision"). The OK line keeps only
# status/run/last (`last=commented`), so a revision that read the card still showed the judge no decision. After a
# successful card read one `<- comments` line carries that card's newest comments (who, when, the head of each).
COMMENT_LINE_MAX = 560
COMMENT_HEAD = 220
COMMENTS_SHOWN = 2


def _comments_of(task: dict, outer: dict) -> list:
    for src in (task, outer):
        for key in ("comments", "last_comments"):
            got = src.get(key) if isinstance(src, dict) else None
            if isinstance(got, list) and got:
                return [c for c in got if isinstance(c, dict) and str(c.get("body") or "").strip()]
    return []


def _card_reads(obj: Any, depth: int = 0) -> list:
    """(task, comments) for each Kanban card read in a tool result, the same shapes _tasks_in accepts."""
    if depth > 5:
        return []
    if isinstance(obj, str):
        s = obj.strip()
        if s[:1] not in "{[":
            m = re.search(r"^[\[{]", s[:200], re.M)
            s = s[m.start():] if m else ""
        try:
            return _card_reads(json.loads(s), depth + 1) if s[:1] in "{[" else []
        except Exception:
            return []
    if isinstance(obj, list):
        return [t for x in obj[:10] for t in _card_reads(x, depth + 1)]
    if not isinstance(obj, dict):
        return []
    t = obj.get("task")
    if isinstance(t, dict) and t.get("status"):
        return [(t, _comments_of(t, obj))]
    if str(obj.get("id") or "").startswith("t_") and obj.get("status"):
        return [(obj, _comments_of(obj, {}))]
    return [x for v in obj.values() if isinstance(v, (dict, list, str)) for x in _card_reads(v, depth + 1)]


def comment_result_line(result: Any) -> Optional[str]:
    """`   <- comments <card> (<shown> of <n>, newest last): [<when> <author>] "<head>" ...` for the first card read in
    `result` that has comments, else None. Callers add it only after a successful owner read."""
    for task, comments in _card_reads(result if isinstance(result, (dict, list)) else str(result or "")):
        if not comments:
            continue
        stamped = sorted(enumerate(comments), key=lambda ic: (_ts(ic[1].get("created_at", ic[1].get("at"))) or 0,
                                                             ic[0]))
        segs = []
        for _, c in stamped[-COMMENTS_SHOWN:]:
            at = _ts(c.get("created_at", c.get("at")))
            when = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(at)) if at else "?"
            who = " ".join(str(c.get("author") or "?").split())[:40]
            head = " ".join(str(c.get("body") or "").split())[:COMMENT_HEAD]
            segs.append(f"[{when} {who}] {json.dumps(head, ensure_ascii=False)}")
        tid = task.get("id") or "?"
        return (f"   <- comments {tid} ({len(segs)} of {len(comments)}, newest last): "
                + " ".join(segs))[:COMMENT_LINE_MAX]
    return None


def owner_result_line(tool: str, args: Any, result: Any, now: Optional[float] = None,
                      saved: Any = ()) -> Optional[str]:
    """The `   <- OK ...` line for a successful owner read, else None. Callers skip failed calls. `saved`: files an
    earlier `hermes-hub tasks ... > <file>` call of this session wrote (owner_read_forms)."""
    session = session_result_line(tool, args, result, now)
    if session:
        return session
    if subagent_list_call(tool, args):
        try:
            return subagent_list_line(result)
        except Exception:
            return None
    if subagent_steer_call(tool, args):
        try:
            return subagent_steer_line(args, result)
        except Exception:
            return None
    if not owner_read_call(tool, args, saved):
        return None
    now = time.time() if now is None else now
    if list_read_call(tool, args):
        try:
            line = list_result_line(result, now)
        except Exception:
            line = None
        if line:
            return line  # else the generic forms below (unparsed list output still gets its head)
    try:
        found = _tasks_in(result if isinstance(result, (dict, list)) else str(result or ""))
        if found:
            body = " | ".join(_task_summary(t, r, e, now) for t, r, e in found[:2])
        else:
            d = _as_dict(result)
            text = str((d or {}).get("output") or (d or {}).get("result") or result or "")
            m = re.search(r"^\s*status:\s+(\S+)", text, re.M)
            name = (tool or "").rsplit("__", 1)[-1]
            a = args if isinstance(args, dict) else {}
            if not m and owner_read_forms(name, a, saved):
                cards = list(dict.fromkeys(_CARD_ID_RE.findall(_shell_text(name, a))))
                body = _with_board_facts(_raw_owner_body(text, cards, now), cards, now)
            else:
                body = (f"status={m.group(1)} " if m else "") + " ".join(text.split())[:160]
                if m and m.group(1) == "scheduled":  # `hermes kanban show <id>` text: is its probe still running?
                    cards = list(dict.fromkeys(_CARD_ID_RE.findall(_shell_text(name, a) + " " + text[:400])))
                    pr = _card_probe_text(cards[0], now) if cards else ""
                    if pr:
                        body = f"task={cards[0]} status=scheduled {pr} " + " ".join(text.split())[:100]
    except Exception:
        return None
    return f"   <- OK {body}"[:OK_LINE_MAX]


# agent-9f966b0682: report_only nudged a Kanban worker right after it blocked its card for the user's decision; the
# block had ended the run, so no revised reply could pass. reply_check.lifecycle_park exempts a turn that parked its
# run (a human block or a schedule). The `-> kanban_block(...)` line is cut at 140 chars, which drops `kind` and
# `human_request` for any real reason text, so after a successful park call one `<- OK park={...}` line keeps the facts
# reply_check.human_block needs to classify it (no reason text, no card id).
# agent-8a6863884a: the review handoff ends the run too (core's _RUN_LIFECYCLE_TOOLS); kanban_request_review /
# kanban_request_changes hand the card to its next owner (reviewer / implementer). Every run-ending tool must be here,
# in reply_check.JUDGED_AFTER_RUN_END, or (kanban_continue) reply_check.continued_run: a test enforces it.
PARK_TOOLS = ("kanban_block", "kanban_schedule", "kanban_request_review", "kanban_request_changes", "kanban_retain")


_PARK_CARD_RE = re.compile(r"\bt_[0-9a-f]{8,}\b")


def linked_parents(tool: str, args: Any) -> list:
    """Parent card ids a kanban_link call (direct or via tool_call) links. Callers skip failed calls."""
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    if name == "tool_call":
        out: list = []
        for c in a.get("calls") or []:
            if isinstance(c, dict):
                out += [p for p in linked_parents(str(c.get("name") or ""), c.get("arguments")) if p not in out]
        return out
    pid = str(a.get("parent_id") or "") if name == "kanban_link" else ""
    return [pid] if _PARK_CARD_RE.fullmatch(pid) else []


def park_result_line(tool: str, args: Any, linked: Optional[list] = None, result: Any = None) -> Optional[str]:
    """The `   <- OK park={...}` line for a park call (direct or via tool_call), else None. Callers skip failed calls.
    A dependency block also records the parent cards it waits on: ids its reason names plus `linked` (parents this
    turn's successful kanban_link calls linked), for reply_check.lifecycle_park (agent-b04f510c13). A block also
    records `landed`, the block_kind its result reports: an assignment handoff counts only when the kernel landed it
    as one (agent-081fb3bbc3). A local tool_call carries one entry and returns that tool's own result."""
    name = (tool or "").rsplit("__", 1)[-1]
    a = args if isinstance(args, dict) else {}
    if name == "tool_call":
        for c in a.get("calls") or []:
            if isinstance(c, dict):
                got = park_result_line(str(c.get("name") or ""), c.get("arguments"), linked, result)
                if got:
                    return got
        return None
    if name not in PARK_TOOLS:
        return None
    # Retention is stop-only triage, not completion or execution authority. Unknown delivery
    # must preserve the exact request: only its explicit terminal receipt proves this run ended.
    if name == "kanban_retain":
        receipt = _as_dict(result) or {}
        if receipt.get("ok") is not True or receipt.get("terminal_for_run") is not True:
            return None
    # every PARK_TOOLS call that succeeded ended the run of the card it names (`task`; absent = the worker's own):
    # reply_check.own_run_ended routes a report_only finding to that card instead of nudging (agent-689886b70b)
    facts: dict = {"tool": name, "run_ended": True}
    if a.get("task_id"):
        facts["task"] = str(a.get("task_id"))[:40]
    if name == "kanban_block":
        facts.update(kind=str(a.get("kind") or ""), human_request=bool(isinstance(a.get("human_request"), dict)
                                                                       and a.get("human_request")),
                     needs=bool(a.get("needs")))
        landed = (_as_dict(result) or {}).get("block_kind")
        if isinstance(landed, str) and landed:
            facts["landed"] = landed
        if facts["kind"] == "dependency":
            parents = list(dict.fromkeys(_PARK_CARD_RE.findall(str(a.get("reason") or "")) + list(linked or [])))
            if parents:
                facts["parents"] = parents[:4]
    return "   <- OK park=" + json.dumps(facts, sort_keys=True)


# Events that show a parent card's owner moving: a status change or a run (agent-b04f510c13). Comments and links
# don't: a card nobody works can still collect comments, and a child's kanban_link is logged on the child.
_OWNER_MOVE_EXCLUDED = ("commented", "linked", "unlinked")


def parent_owner_live(card_id: str, now: Optional[float] = None, dbs: Optional[list] = None,
                      fresh_s: float = 24 * 3600) -> bool:
    """True when this host's boards have `card_id` open (not done/archived) with a status change or run event in
    the last `fresh_s` seconds as of `now`. Unknown cards and read errors are False (the turn stays judged)."""
    now = time.time() if now is None else now
    for path in (board_dbs() if dbs is None else dbs):
        try:
            conn = _board_connect(path)
        except Exception:
            continue
        try:
            row = conn.execute("select status from tasks where id=?", (card_id,)).fetchone()
            if not row:
                continue
            if str(row[0]) in ("done", "archived"):
                return False
            marks = ",".join("?" * len(_OWNER_MOVE_EXCLUDED))
            ev = conn.execute(f"select max(created_at) from task_events where task_id=? and created_at<=? "
                              f"and kind not in ({marks})", (card_id, now, *_OWNER_MOVE_EXCLUDED)).fetchone()
            return bool(ev and ev[0] and now - float(ev[0]) < fresh_s)
        except Exception:
            continue
        finally:
            conn.close()
    return False


class AgentCoach:
    def __init__(self, checkout: Optional[Path] = None, signals=None, clock: Callable[[], float] = time.monotonic):
        self.checkout = checkout
        self.signals = signals  # SignalStore-like: subagents(sid, n), long_job(sid, reason), bug(sid, sig, sample)
        self.clock = clock
        self.sessions: dict[str, dict] = {}
        self.state_db: Optional[Path] = None  # None = <HERMES_HOME>/state.db (resume rehydration, agent-521fd3b5d4)
        self.hint_lock = threading.RLock()  # shared across reloads; interim hooks run asynchronously

    def _hint_state(self, sid):
        return self._s(sid).setdefault("hint_tracking", {"active": {}, "calls": {}, "seen": deque(maxlen=256)})

    def _hint_outcome(self, sid, entry, heeded, evidence):
        st = self._hint_state(sid)
        if st["active"].pop(entry["hint_id"], None) is None:
            return
        if self.signals:
            self.signals.log({"event": "agent_hint_outcome", "rule": entry["rule"],
                              "hint_id": entry["hint_id"], "session_id": sid,
                              "heeded": bool(heeded), "evidence": evidence})

    def hint_tool_start(self, sid, tool_call_id):
        """Reserve the next five *started after delivery* calls, not five completions.

        Pre/post correlation is required. Older hosts without IDs abstain rather than
        attribute an in-flight call to a hint the model had not yet seen.
        """
        if not sid:
            return
        with self.hint_lock:
            st = self._hint_state(sid)
            if not tool_call_id:
                st["active"].clear()
                return
            if tool_call_id in st["calls"] or tool_call_id in st["seen"]:
                return
            slots = []
            for e in st["active"].values():
                if len(e["slots"]) < 5:
                    slot = {"done": False}
                    e["slots"].append(slot)
                    slots.append((e["hint_id"], slot))
            st["calls"][tool_call_id] = slots
            if len(st["calls"]) > 256:
                lost = st["calls"].pop(next(iter(st["calls"])))
                for hid, _ in lost:
                    st["active"].pop(hid, None)

    def hint_tool_end(self, sid, tool_call_id, tool, args, result, status):
        if not sid:
            return
        with self.hint_lock:
            st = self._hint_state(sid)
            if tool_call_id in st["seen"]:
                return
            if not tool_call_id or tool_call_id not in st["calls"]:
                st["active"].clear()  # missed pre hook: the observation window is incomplete
                return
            slots = st["calls"].pop(tool_call_id, [])
            if tool_call_id:
                st["seen"].append(tool_call_id)
            for hid, slot in slots:
                e = st["active"].get(hid)
                if e is None:
                    continue
                if status not in ("ok", "success", "error", "timeout"):
                    st["active"].pop(hid, None)  # cancellation/unknown is not observed behavior
                    continue
                slot.update(done=True, poll=is_poll(tool, args),
                            loop=is_poll_loop(tool, args) and not args.get("background"))
                name = tool.rsplit("__", 1)[-1]
                d = _as_dict(result)
                checkpoint = (name in ("kanban_continue", "kanban_comment", "kanban_heartbeat")
                              and status in ("ok", "success") and d is not None
                              and not failed(name, d, status) and d.get("ok") is not False)
                if e["rule"] == "no_checkpoint" and checkpoint:
                    self._hint_outcome(sid, e, True, "successful " + name)
                elif len(e["slots"]) == 5 and all(x["done"] for x in e["slots"]):
                    self._hint_window_end(sid, e, "five tool calls")

    def _hint_window_end(self, sid, e, boundary):
        if e["rule"] == "poll_loop":
            polls = sum(x.get("poll", False) for x in e["slots"])
            loop = any(x.get("loop", False) for x in e["slots"])
            self._hint_outcome(sid, e, polls < 3 and not loop,
                               f"{boundary}: polling_calls={polls}, foreground_poll_loop={loop}")
        else:
            self._hint_outcome(sid, e, False, boundary + ": no report or successful checkpoint")

    def hint_report(self, sid, text):
        if not sid or not isinstance(text, str) or not text.strip():
            return
        with self.hint_lock:
            for e in list(self._hint_state(sid)["active"].values()):
                if e["rule"] == "no_checkpoint":
                    self._hint_outcome(sid, e, True, "nonempty assistant report")

    def hint_turn_end(self, sid, text="", valid=False):
        with self.hint_lock:
            if valid:
                self.hint_report(sid, text)
            st = self._hint_state(sid)
            for e in list(st["active"].values()):
                if valid and e["rule"] == "poll_loop" and all(x["done"] for x in e["slots"]):
                    self._hint_window_end(sid, e, "turn ended")
            st["active"].clear()  # incomplete, shutdown and unknown never become heeded/ignored
            st["calls"].clear()

    def _s(self, sid: str) -> dict:
        s = self.sessions.get(sid)
        if s is None:
            s = self.sessions[sid] = {"turn": 0, "turn_tools": 0, "fails": {}, "recent": deque(maxlen=POLL_WINDOW),
                                      "fired": set(), "pending": [], "bg": {}, "ask": "",
                                      "turn_log": deque(maxlen=60), "turn_rich": deque(maxlen=60), "loop": {"fails": []}}
        return s

    def _fire(self, s: dict, sid: str, rule: str, key: str, **fmt) -> None:
        if _coach_off(rule, sid=sid, log=self.signals.log if self.signals else None):
            return  # per-rule off switch (off.py)
        with self.hint_lock:
            k = f"{rule}:{key}"
            if k in s["fired"]:
                return
            s["fired"].add(k)
            s["pending"].append(HINTS[rule].format(**fmt))
            if rule in CORRECTION_RULES:  # the turn-end audit is shown the request once delivered (take)
                s.setdefault("pending_corrections", []).append(s["pending"][-1])
            hid = "h_" + uuid.uuid4().hex if rule in ("no_checkpoint", "poll_loop") else None
            if hid:
                s.setdefault("pending_hint_ids", []).append({"hint_id": hid, "rule": rule, "slots": []})
            if self.signals:
                self.signals.log({"event": "agent_hint", "session_id": sid, "rule": rule,
                                  **({"hint_id": hid} if hid else {})})

    def turn_start(self, sid: str, user_message: Any = None, platform: str = "", parent_session_id: str = "",
                   replied_before: bool = False) -> Optional[str]:
        self.hint_turn_end(sid)  # a new turn without an observed end is unknown, not stopped
        s = self._s(sid)
        s["turn"] += 1
        # plan_first arms on a new build ask while the user has seen no reply in this session; a reply (turn_end)
        # or a go message disarms it. Cron runs and subagents (spec already decided by the parent) never arm it.
        if replied_before:
            s["replied"] = True
        if platform == "cron" or parent_session_id or s.get("replied"):
            s["plan_due"] = False
        elif is_build_ask(user_message):
            s["plan_due"] = True
        elif isinstance(user_message, str) and GO_ASK_RE.search(user_message):
            s["plan_due"] = False
        s["turn_tools"] = 0
        s["turn_log"].clear()
        s.pop("pr_read_scripts", None)
        s["turn_rich"].clear()
        s.pop("turn_commits", None)
        s.pop("turn_linked", None)
        s["turn_t0"] = time.time()  # wall clock: the diff review asks git for commits made since the turn began
        s.pop("resume", None)
        if is_resume_note(user_message):
            # core's resume note continues a turn the backend cut (update pause, crash): its calls ran in a turn
            # this process may never have seen, so the judged log would be empty (agent-521fd3b5d4)
            s["resume"] = {"resumed_turn": True, "rehydrated": self._rehydrate_resumed_turn(sid, s)}
        if isinstance(user_message, str) and user_message.strip():
            # the user's own request (preloaded-skill blocks dropped), capped: "Diagnosis only." can end a Kanban body
            # past char 2000 (self-heal agent-668442d68f). Prompt builders clip it (reply_check.request_excerpt).
            s["ask"] = request_text(user_message)[:ASK_CAP]
        return self.take(sid)

    def _state_db_path(self) -> Path:
        p = getattr(self, "state_db", None)  # an instance built by an older module (kept across reloads) lacks it
        return Path(p) if p else (
            Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / "state.db")

    def _rehydrate_resumed_turn(self, sid: str, s: dict) -> int:
        """Rebuild the cut turn's turn_log/turn_rich from state.db: the assistant tool calls and their tool results
        since the session's last real user message (resume notes are skipped, so a turn resumed twice is read whole),
        formatted by observe()'s own _log_call, capped at REHYDRATE_MAX_LINES, newest kept. Fires no hint or signal.
        Logs `turn_log_rehydrated {session_id, lines, cards}`. Returns the line count; 0 on any failure (fail-open)."""
        try:
            calls = resumed_turn_calls(self._state_db_path(), sid)
        except Exception:
            calls = []
        if not calls:
            return 0
        log = deque(maxlen=REHYDRATE_MAX_LINES)
        rich = deque(maxlen=REHYDRATE_MAX_LINES)
        tmp = {"turn_log": log, "turn_rich": rich}
        if s.get("owner_read_files"):
            tmp["owner_read_files"] = s["owner_read_files"]
        for name, args, result in calls:
            try:
                if isinstance(args.get("command"), str) and INJECTED_PREAMBLE_RE.match(args["command"]):
                    args = dict(args, command=strip_injected_preamble(args["command"]))
                self._log_call(tmp, name, args, result, None)
            except Exception:
                continue
        s["turn_log"].extend(log)
        s["turn_rich"].extend(rich)
        for k in ("turn_commits", "turn_linked"):
            if tmp.get(k):
                s[k] = tmp[k]
        if tmp.get("owner_read_files"):
            s["owner_read_files"] = tmp["owner_read_files"]
        n = len(s["turn_log"])
        if self.signals and n:
            try:
                cards = list(dict.fromkeys(_CARD_ID_RE.findall(" ".join(s["turn_log"]))))[:10]
                self.signals.log({"event": "turn_log_rehydrated", "session_id": sid, "lines": n, "calls": len(calls),
                                  "cards": cards})
            except Exception:
                pass
        return n

    def resume_info(self, sid: str) -> dict:
        """{"resumed_turn": True, "rehydrated": <lines>} when this turn is core's resume note, else {} (telemetry for
        report_only_scored and reply_nudge_outcome; signals.resume_lost_outcome files a coach defect on rehydrated 0)."""
        r = self._s(sid).get("resume")
        return dict(r) if isinstance(r, dict) else {}

    def queue_hint(self, sid: str, text: str) -> None:
        """A hint from a background judge: delivered with the next tool result or the next turn's context."""
        self._s(sid)["pending"].append(text[len("[coach] "):] if text.startswith("[coach] ") else text)

    def turn_end(self, sid: str, reply: str) -> None:
        """Remember the turn's final answer and tool log: the fix-loop judge reads them on the next user turn."""
        self.hint_turn_end(sid, reply, valid=isinstance(reply, str) and bool(reply.strip()))
        s = self._s(sid)
        if isinstance(reply, str) and reply.strip():
            s["replied"] = True
            s["plan_due"] = False
            hits = bare_metrics(reply)
            if hits:  # metric_split on the final reply: delivered with the next turn's context
                self._fire_metric_split(sid, "Your last reply", hits,
                                        "If the user saw it, correct it in your next message.")
        s["loop"]["last_reply"] = reply[-4000:]
        s["loop"]["last_log"] = list(s["turn_log"])[-25:]
        # the reply check of a no-tool follow-up turn reads these (prev_turn; self-heal agent-1f34642d7f)
        s["loop"]["last_head"] = reply[:800] if isinstance(reply, str) else ""
        s["loop"]["last_rich"] = list(s.get("turn_rich") or [])[-25:]
        s["loop"]["last_end"] = time.time()

    def prev_turn(self, sid: str) -> Optional[dict]:
        """The previous turn of this session for the reply check: {"reply" (its first 800 chars), "rich" (its tool log
        with real arguments), "ended_at", "gap_s" (from its end to this turn's start)}, or None before any turn ended.
        A follow-up turn that only sums up checks made a turn earlier is judged with them (agent-1f34642d7f)."""
        lp = self._s(sid)["loop"]
        end = lp.get("last_end")
        if not end:
            return None
        start = self._s(sid).get("turn_t0") or time.time()
        return {"reply": lp.get("last_head") or "", "rich": list(lp.get("last_rich") or []), "ended_at": end,
                "gap_s": max(0.0, start - end)}

    def loop_state(self, sid: str) -> dict:
        return self._s(sid)["loop"]

    def turn_number(self, sid: str) -> int:
        return self._s(sid)["turn"]

    def turn_context(self, sid: str) -> tuple[str, list[str]]:
        """(latest user ask, this turn's tool log) for the reply check."""
        s = self._s(sid)
        return s["ask"], list(s["turn_log"])

    def kanban_db_down(self, sid: str) -> bool:
        """The session's last Kanban call was refused because the board couldn't be read (stale view or damage)."""
        return bool(self._s(sid).get("kanban_db_down"))

    def turn_commit_lines(self, sid: str) -> list[str]:
        """This turn's terminal commands that mention `git ... commit`, uncut (`-> terminal(<command>)`): the 140-char
        turn_log and 300-char rich log can cut `cd <long path> && git commit` before the commit, so the diff review
        reads the commit dirs from these."""
        return list(self._s(sid).get("turn_commits") or [])

    def note_live_subagents(self, sid: str, records: Optional[list] = None) -> None:
        """Add this session's running subagents (live_subagents_line) to both turn logs once, before the reply check.
        `records` defaults to core's live registry."""
        line = live_subagents_line(sid, registry_subagents() if records is None else records)
        if not line:
            return
        s = self._s(sid)
        if any(LIVE_REGISTRY_TAG in str(x) for x in s["turn_log"]):
            return
        s["turn_log"].append(line)
        s.setdefault("turn_rich", deque(maxlen=60)).append(line)

    def turn_rich(self, sid: str) -> list[str]:
        """This turn's tool log with real arguments (kanban_create title and body, delegate goals, patch paths), for the
        report_only second opinion."""
        return list(self._s(sid).get("turn_rich") or [])

    def turn_started(self, sid: str) -> float | None:
        """Wall-clock start of the session's current turn (None before the first turn)."""
        return self._s(sid).get("turn_t0")

    def take(self, sid: str) -> Optional[str]:
        with self.hint_lock:
            s = self.sessions.get(sid)
            if not s or not s["pending"]:
                return None
            out = " ".join(s["pending"])
            s["pending"] = []
            if s.get("pending_corrections"):
                s["delivered_corrections"] = s.get("delivered_corrections", []) + s.pop("pending_corrections")
            st = self._hint_state(sid)
            for e in s.pop("pending_hint_ids", []):
                st["active"][e["hint_id"]] = e
            return out

    def take_corrections(self, sid: str) -> list[str]:
        """Correction-request hints (CORRECTION_RULES) delivered since the last call, oldest first; clears them. The
        plugin persists them per session so the turn-end audit sees what the coach asked for (agent-9c2de0075e)."""
        with self.hint_lock:
            s = self.sessions.get(sid)
            return list(s.pop("delivered_corrections", None) or []) if s else []

    def check_live(self, sid: str, tool: str, args: Any) -> None:
        """live_checkout rule for one call. Also run from transform_tool_result: core's sequential path fires
        transform BEFORE post_tool_call, so a hint queued only from observe() lands on the NEXT result."""
        if not sid:
            return
        hit = touches_live_checkout(tool, args if isinstance(args, dict) else {}, self.checkout)
        if hit:
            self._fire(self._s(sid), sid, "live_checkout", "session", path=hit.replace(str(Path.home()), "~", 1))

    def check_empty_wait(self, sid: str, tool: str, args: Any, result: Any) -> None:
        """empty_wait rule (once per job): a wait that exited 0 with empty output. Also run from
        transform_tool_result so the hint lands on the result that showed the empty output."""
        if not sid:
            return
        hit = empty_wait(tool, args if isinstance(args, dict) else {}, result)
        if hit:
            key, cmd, shown = hit
            short = cmd if len(cmd) <= 100 else cmd[:97] + "..."
            self._fire(self._s(sid), sid, "empty_wait", key, cmd=short, shown=shown)

    def check_kanban_db_write(self, sid: str, tool: str, args: Any) -> None:
        """kanban_db_write rule (once per session): a hand-written SQL write to the board's task tables.
        Also run from transform_tool_result so the hint lands on this very call."""
        if sid and writes_kanban_db(tool, args if isinstance(args, dict) else {}):
            self._fire(self._s(sid), sid, "kanban_db_write", "session")

    def check_hub_ssh_heavy(self, sid: str, tool: str, args: Any) -> None:
        """hub_ssh_heavy rule (once per session): a suite or CI wait run on the hub over raw ssh from another host.
        Also run from transform_tool_result so the hint lands on this very call."""
        if not sid:
            return
        hit = hub_ssh_heavy(tool, args if isinstance(args, dict) else {})
        if hit:
            self._fire(self._s(sid), sid, "hub_ssh_heavy", "session", host=hit[0], what=hit[1])

    def check_worker_ssh_refused(self, sid: str, tool: str, args: Any, result: Any) -> None:
        """worker_ssh_refused rule (once per session): on the hub, an ssh to a worker refused by auth or host key.
        Also run from transform_tool_result so the hint lands on the refused call itself."""
        if not sid:
            return
        host = worker_ssh_refused(tool, args if isinstance(args, dict) else {}, result)
        if host:
            self._fire(self._s(sid), sid, "worker_ssh_refused", "session", host=host)

    def check_widget_send(self, sid: str, tool: str, args: Any) -> None:
        """widget_send rule (once per widget file): a chat widget that ignores hermes.send's ack or relies on browser
        storage. Also run from transform_tool_result so the hint lands on the write itself."""
        if not sid:
            return
        hit = widget_send_issue(tool, args if isinstance(args, dict) else {})
        if hit:
            self._fire(self._s(sid), sid, "widget_send", hit[0], path=hit[0], issue=hit[1])

    def check_cleanup_sweeper(self, sid: str, tool: str, args: Any, result: Any = None,
                              status: Optional[str] = None) -> None:
        """cleanup_sweeper rule (once per session): a successful call scheduled a recurring archive/delete/kill job.
        Also run from transform_tool_result so the hint lands on the scheduling call itself."""
        if not sid:
            return
        s = self._s(sid)
        hit = cleanup_sweeper(tool, args, result, status, s.setdefault("sweeper_units", set()))
        if hit:
            self._fire(s, sid, "cleanup_sweeper", "session", what=hit.replace("{", "(").replace("}", ")"))

    def check_search_cap(self, sid: str, tool: str, args: Any, result: Any) -> None:
        """search_cap rule (once per session): a GitHub read that printed a count of exactly 1000 (the search cap).
        Also run from transform_tool_result so the hint lands on the result that showed the count."""
        if not sid:
            return
        shown = search_cap(tool, args if isinstance(args, dict) else {}, result)
        if shown:
            self._fire(self._s(sid), sid, "search_cap", "session",
                       shown=shown.replace("{", "(").replace("}", ")").replace("`", "'"))

    def check_gated_dispatch(self, sid: str, tool: str, args: Any, result: Any) -> None:
        """gated_dispatch rule (once per delegation): a background helper dispatched with an admission-gated goal.
        Run from transform_tool_result so the hint lands on the dispatch result itself."""
        if not sid:
            return
        deleg = gated_dispatch(tool, args, result)
        if deleg:
            self._fire(self._s(sid), sid, "gated_dispatch", deleg, delegation=deleg,
                       gate=gated_phrase(args, result))

    def check_metric_split(self, sid: str, tool: str, args: Any) -> None:
        """metric_split rule (once per number per session): a kanban_complete/comment/create text with a metric score
        and no val/test split. Also run from transform_tool_result so the hint lands on the handoff call itself."""
        if not sid:
            return
        hits = [h for t in metric_split_texts(tool, args) for h in bare_metrics(t)]
        if not hits:
            return
        names = [(tool or "").rsplit("__", 1)[-1]]
        if names[0] == "tool_call" and isinstance(args, dict):
            names = [str(c.get("name") or "") for c in args.get("calls") or [] if isinstance(c, dict)]
        closed = any(n.endswith("kanban_complete") for n in names)
        self._fire_metric_split(sid, "This handoff", hits,
                                "The card is closed: post a kanban_comment with the labelled numbers." if closed
                                else "Post a corrected comment or edit before the next step.")

    def check_card_claim(self, sid: str, tool: str, args: Any) -> None:
        """card_claim rule (once per claim per session): a kanban_complete/comment/create text stating a fleet-wide
        state or an absence as fact. Also run from transform_tool_result so the hint lands on the card call itself."""
        if not sid:
            return
        hits = [h for t in metric_split_texts(tool, args) for h in card_claims(t)]
        if not hits:
            return
        s = self._s(sid)
        new = [h for h in dict.fromkeys(hits) if f"card_claim:{h.lower()}" not in s["fired"]]
        if not new:
            return
        for h in new[1:]:
            s["fired"].add(f"card_claim:{h.lower()}")
        names = [(tool or "").rsplit("__", 1)[-1]]
        if names[0] == "tool_call" and isinstance(args, dict):
            names = [str(c.get("name") or "") for c in args.get("calls") or [] if isinstance(c, dict)]
        fix = ("The card is closed: post a kanban_comment correcting or sourcing it." if
               any(n.endswith("kanban_complete") for n in names) else
               "Post a corrected comment before the next step.")
        shown = ", ".join(f"\"{h}\"" for h in new[:3]).replace("{", "(").replace("}", ")")
        self._fire(s, sid, "card_claim", new[0].lower(), where="This card text", hits=shown, fix=fix)

    def _fire_metric_split(self, sid: str, where: str, hits: list, fix: str) -> None:
        """One hint per new bare number: numbers already hinted this session stay quiet."""
        s = self._s(sid)
        new = [h for h in dict.fromkeys(hits) if f"metric_split:{h}" not in s["fired"]]
        if not new:
            return
        for h in new[1:]:
            s["fired"].add(f"metric_split:{h}")
        shown = ", ".join(f"\"{h}\"" for h in new[:4]).replace("{", "(").replace("}", ")")
        self._fire(s, sid, "metric_split", new[0], where=where, hits=shown, fix=fix)

    def check_plan_first(self, sid: str, tool: str, args: Any) -> None:
        """plan_first rule for one call (also run from transform_tool_result, so the hint lands on this call)."""
        if not sid:
            return
        s = self._s(sid)
        if s.get("plan_due") and is_file_change(tool, args):
            self._fire(s, sid, "plan_first", "session")

    def observe(self, sid: str, tool: str, args: Any, result: Any = None, status: Optional[str] = None,
                duration_ms: int = 0, error_type: Optional[str] = None, error_message: Optional[str] = None) -> None:
        if not sid:
            return
        args = args if isinstance(args, dict) else {}
        if isinstance(args.get("command"), str) and INJECTED_PREAMBLE_RE.match(args["command"]):
            args = dict(args, command=strip_injected_preamble(args["command"]))
        s = self._s(sid)
        s["turn_tools"] += 1
        now = self.clock()
        self._log_call(s, tool, args, result, status)

        # repeat_failure
        key = command_key(tool, args)
        if failed(tool, result, status):
            n = s["fails"].get(key, 0) + 1
            s["fails"][key] = n
            if n >= REPEAT_FAILS:
                shown = key.split(":", 1)[1][:120] if tool == "terminal" else tool
                self._fire(s, sid, "repeat_failure", key, n=n, cmd=shown)
        else:
            s["fails"].pop(key, None)
        self._observe_rules(s, sid, tool, args, result, status, now, duration_ms, error_type, error_message)

    def _log_call(self, s: dict, tool: str, args: dict, result: Any = None, status: Optional[str] = None) -> None:
        """Append one call's lines to the session's turn logs (turn_log, turn_rich and the per-turn facts the reply
        check reads). Shared by observe() and the resume rehydration (agent-521fd3b5d4), which replays a cut turn's
        calls from state.db through exactly this formatting, without firing any hint or signal."""
        try:
            arg = next((str(args[k]) for k in ("command", "code", "path", "url", "query", "goal", "name")
                        if args.get(k)), json.dumps(args, default=str))
        except Exception:
            arg = ""
        s["turn_log"].append(f"-> {tool}({arg[:TURN_LOG_ARG_CAP]})")
        s.setdefault("turn_rich", deque(maxlen=60)).append(rich_tool_line(tool, args, arg))
        if tool in ("terminal", "execute_code"):
            for line in pr_read_lines(arg) + deploy_read_lines(arg) + setting_read_lines(arg) + quota_read_lines(arg):
                s["turn_log"].append(line)
                s["turn_rich"].append(line)
        for line in _pr_script_reads.observe(s, tool, args, result, not failed(tool, result, status)):
            s["turn_log"].append(line)
            s["turn_rich"].append(line)
        if tool == "terminal" and "commit" in arg and "git" in arg:
            s.setdefault("turn_commits", deque(maxlen=20)).append(f"-> terminal({arg[:8000]})")
        if failed(tool, result, status) and not wait_check_not_yet(tool, args, result):
            mark = f" {GATEWAY_DOWN_MARK}" if gateway_down_result(result) else ""
            s["turn_log"].append(f"   <- ERROR {str(result)[:120]}{mark}")
        else:
            ok = owner_result_line(tool, args, result, saved=s.get("owner_read_files") or ())
            if ok:  # what a successful owner check found, for the report_only judges (agent-9516de5af8)
                s["turn_log"].append(ok)
                s.setdefault("turn_rich", deque(maxlen=60)).append(ok)
                try:  # the card's newest comments: where a user's decision is recorded (agent-a679e846ca)
                    said = comment_result_line(result)
                except Exception:
                    said = None
                if said:
                    s["turn_log"].append(said)
                    s["turn_rich"].append(said)
            files = saved_read_files(tool, args)
            if files:  # a hub card list saved for a later filter by card id (agent-a8184f8541)
                kept = s.setdefault("owner_read_files", deque(maxlen=8))
                kept.extend([f for f in files if f not in kept])
            linked = linked_parents(tool, args)
            if linked:  # parents a dependency park this turn waits on (agent-b04f510c13)
                s.setdefault("turn_linked", []).extend(p for p in linked if p not in s.get("turn_linked", []))
            park = park_result_line(tool, args, s.get("turn_linked"), result)
            if park:  # this turn parked its run: reply_check.lifecycle_park (agent-9f966b0682)
                s["turn_log"].append(park)
                s.setdefault("turn_rich", deque(maxlen=60)).append(park)
            try:  # whether a session_outcome wait armed anything (agent-1b6c276b0a)
                waited = wait_result_line(tool, args, result)
            except Exception:
                waited = None
            if waited:
                s["turn_log"].append(waited)
                s.setdefault("turn_rich", deque(maxlen=60)).append(waited)
            try:  # quota state in the output of a read that names no quota source (agent-823488ec97)
                quota = quota_result_lines(tool, result)
            except Exception:
                quota = []
            for line in quota:
                s["turn_log"].append(line)
                s.setdefault("turn_rich", deque(maxlen=60)).append(line)
        try:  # which named cards a board write changed or was refused (reply_check.claimed_mutation)
            mut = mutation_result_line(tool, args, result, status)
        except Exception:
            mut = None
        if mut:
            s["turn_log"].append(mut)
            s.setdefault("turn_rich", deque(maxlen=60)).append(mut)
        try:  # a decide tile of go variants: reply_check.go_variant_ask (agent-f0722b8b79)
            go_line = decide_go_line(tool, args, result, refused=failed(tool, result, status))
        except Exception:
            go_line = None
        if go_line:
            s["turn_log"].append(go_line)
            s.setdefault("turn_rich", deque(maxlen=60)).append(go_line)
        if is_kanban_call(tool, args):  # sticky across turns until the next Kanban call answers
            s["kanban_db_down"] = bool(failed(tool, result, status) and KANBAN_DB_DOWN.search(str(result)))
        if tool in ("terminal", "execute_code"):  # card ids past the arg cap (agent-b9a5074a0c); last, so the
            try:                                   # status line stays right after its `->` line
                cards = card_read_line(arg, result, ok=not failed(tool, result, status))
            except Exception:
                cards = None
            if cards:
                s["turn_log"].append(cards)
                s.setdefault("turn_rich", deque(maxlen=60)).append(cards)

    def _observe_rules(self, s: dict, sid: str, tool: str, args: dict, result: Any, status: Optional[str],
                       now: float, duration_ms: int = 0, error_type: Optional[str] = None,
                       error_message: Optional[str] = None) -> None:
        """observe()'s hint rules and user-channel signals for one live call (never run on a replayed call)."""
        # poll_loop
        poll = is_poll(tool, args)
        s["recent"].append(poll)
        if is_poll_loop(tool, args) or (poll and sum(s["recent"]) >= POLL_HITS):
            self._fire(s, sid, "poll_loop", f"t{s['turn']}" if not is_poll_loop(tool, args) else "loop")

        # no_checkpoint (once per turn)
        if s["turn_tools"] >= CHECKPOINT_TOOLS:
            self._fire(s, sid, "no_checkpoint", f"t{s['turn']}", n=s["turn_tools"])

        # live_checkout (once per session)
        self.check_live(sid, tool, args)
        self.check_kanban_db_write(sid, tool, args)
        self.check_hub_ssh_heavy(sid, tool, args)
        self.check_worker_ssh_refused(sid, tool, args, result)
        self.check_widget_send(sid, tool, args)
        self.check_empty_wait(sid, tool, args, result)
        self.check_cleanup_sweeper(sid, tool, args, result, status)
        self.check_metric_split(sid, tool, args)
        self.check_card_claim(sid, tool, args)
        self.check_search_cap(sid, tool, args, result)
        # plan_first (once per session). A clarify the user answered showed them the plan: that counts as a reply.
        if tool == "clarify":
            d = _as_dict(result) or {}
            if d.get("outcome") == "submitted" or any(
                    isinstance(r, dict) and r.get("status") == "answered" for r in d.get("responses") or []):
                s["replied"] = True
                s["plan_due"] = False
        self.check_plan_first(sid, tool, args)

        if not self.signals:
            return
        # user-channel signals
        if tool == "delegate_task":
            tasks = args.get("tasks")
            n = len(tasks) if isinstance(tasks, list) and tasks else 1
            self.signals.add_subagents(sid, n)
        # Long job = it really ran (or was waited on) for 10+ min. A generous `timeout=` alone is not evidence:
        # agents set 600 s caps on 5-second commands, which made every such call look like board work.
        if tool == "terminal":
            if args.get("background"):
                d = _as_dict(result) or {}
                pid = str(d.get("session_id") or d.get("process_id") or d.get("pid") or "")
                if pid:
                    s["bg"][pid] = now
        if tool == "process_manage":
            pid = str(args.get("session_id") or args.get("process_id") or "")
            started = s["bg"].get(pid)
            if started is not None and now - started >= LONG_JOB_S:
                self.signals.long_job(sid, f"waiting on a background job for {int((now - started) // 60)} min")
        if duration_ms and duration_ms >= LONG_JOB_S * 1000:
            self.signals.long_job(sid, f"{tool} ran {int(duration_ms // 60000)} min")
        sig = bug_signature(tool, result, status, error_type, error_message)
        if sig:
            self.signals.bug(sid, sig, str(error_message or "")[:300])
