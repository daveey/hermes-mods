#!/usr/bin/env python3
"""Claude Code and Codex CLI PreToolUse hook: same live-checkout rule as the Hermes plugin.

Install (idempotent; edits ~/.claude/settings.json, or --settings PATH):
    python3 <this file> --install [--settings PATH]
Install for Codex CLI (idempotent; edits ~/.codex/hooks.json, or --settings PATH):
    python3 <this file> --install-codex [--settings PATH]
Adds PreToolUse entries for Bash and (for Claude Code) Write|Edit|MultiEdit|NotebookEdit.
Exit 2 + stderr blocks the call.
Protected root: $LIVE_CHECKOUT_ROOT (default ~/code/hermes-mods). Uses the payload's `cwd`. Bad input is refused.
"""

import importlib.util
import json
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("live_checkout_guard_guard", HERE / "guard.py")
guard = importlib.util.module_from_spec(spec)
import threading as _hermes_threading
with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
    guard._hermes_loading = True
    _prev_mod = sys.modules.get(spec.name)
    sys.modules[spec.name] = guard
    try:
        spec.loader.exec_module(guard)
    except BaseException:
        if _prev_mod is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = _prev_mod
        raise
    finally:
        guard.__dict__.pop('_hermes_loading', None)

EDIT_MATCHER = "Write|Edit|MultiEdit|NotebookEdit"
SHELL_TOOLS = frozenset({"Bash", "bash", "shell", "shell_command", "exec_command", "local_shell", "terminal"})


def install(settings_path: Path, *, codex: bool = False) -> None:
    data = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    entries = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
    hook_script = HERE / ("codex_hook.py" if codex else "claude_hook.py")
    cmd = f"python3 {hook_script}"
    matchers = ("Bash",) if codex else ("Bash", EDIT_MATCHER)
    for matcher in matchers:
        if any(h.get("command") == cmd and e.get("matcher") == matcher for e in entries for h in e.get("hooks", [])):
            continue
        entries.append({"matcher": matcher, "hooks": [{"type": "command", "command": cmd, "timeout": 10}]})
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"live-checkout-guard hooks installed in {settings_path}")


def _extract_command(ti: dict) -> str:
    raw = ti.get("command")
    if raw is None:
        raw = ti.get("cmd")
    if isinstance(raw, list):
        return shlex.join(str(x) for x in raw)
    return str(raw or "")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--install-codex" in argv:
        sp = Path(argv[argv.index("--settings") + 1]) if "--settings" in argv else Path.home() / ".codex/hooks.json"
        install(sp, codex=True)
        return 0
    if "--install" in argv:
        sp = Path(argv[argv.index("--settings") + 1]) if "--settings" in argv else Path.home() / ".claude/settings.json"
        install(sp, codex=False)
        return 0
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        tool = payload.get("tool_name") or "Bash"
        raw_ti = payload.get("tool_input")
        ti = {} if raw_ti is None else raw_ti
        if not isinstance(ti, dict):
            raise ValueError("tool_input must be a JSON object")
        cwd = ti.get("workdir") or payload.get("cwd") or None
        if not guard.enabled():
            return 0
        if tool in SHELL_TOOLS:
            cmd = _extract_command(ti)
            why = guard.check_terminal_env(cmd) or guard.check_shell(cmd, cwd)
        else:
            file_args = {
                "path": ti.get("file_path") or ti.get("path") or ti.get("notebook_path"),
                "patch": ti.get("patch") or ti.get("input"),
                "workdir": ti.get("workdir"),
            }
            why = guard.check_file_tool(tool, file_args, cwd)
    except Exception:
        sys.stderr.write('[live-checkout-guard] Refused: classification failed; simplify the call and retry.\n')
        return 2
    if why:
        sys.stderr.write(guard.message(why) + "\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
