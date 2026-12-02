#!/usr/bin/env python3
"""Codex CLI PreToolUse hook wrapper around claude_hook.py.

Install (idempotent; edits ~/.codex/hooks.json, or --settings PATH):
    python3 <this file> --install [--settings PATH]
Exit 2 + stderr blocks the call.
"""

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("live_checkout_guard_claude_hook", HERE / "claude_hook.py")
claude_hook = importlib.util.module_from_spec(spec)
import threading as _hermes_threading
with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
    claude_hook._hermes_loading = True
    _prev_mod = sys.modules.get(spec.name)
    sys.modules[spec.name] = claude_hook
    try:
        spec.loader.exec_module(claude_hook)
    except BaseException:
        if _prev_mod is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = _prev_mod
        raise
    finally:
        claude_hook.__dict__.pop('_hermes_loading', None)


def main() -> int:
    argv = list(sys.argv[1:])
    if "--install" in argv and "--install-codex" not in argv:
        argv = ["--install-codex" if a == "--install" else a for a in argv]
    return claude_hook.main(argv)


if __name__ == "__main__":
    sys.exit(main())
