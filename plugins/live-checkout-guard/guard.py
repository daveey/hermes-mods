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

# Keep one namespace per facade instance. Existing callers load this file by
# arbitrary names (often without sys.modules registration), patch its globals,
# and share the ContextVar across recursively nested shell/Python checks.
# Executing these fixed, local source modules in that namespace preserves those
# seams without import-cache aliases, proxy objects or duplicate mutable state.
# Read source directly: the activation hook reloads the complete graph and must
# not reuse second-resolution timestamp bytecode for helper-only edits.
_DECISION_PARTS = (
    "_guard_paths.py", "_guard_lex.py", "_guard_heredoc.py", "_guard_git.py",
    "_guard_shell.py", "_guard_update.py", "_guard_tools.py",
)


def _load_parts():
    namespace = globals()
    for name in _DECISION_PARTS:
        path = Path(__file__).with_name(name)
        # Preserve the facade docstring; helper module docstrings are metadata.
        source = ast.parse(path.read_bytes(), filename=str(path))
        if (source.body and isinstance(source.body[0], ast.Expr)
                and isinstance(source.body[0].value, ast.Constant)
                and isinstance(source.body[0].value.value, str)):
            source.body.pop(0)
        exec(compile(source, str(path), "exec"), namespace)


_load_parts()
del _load_parts
