"""Guard: plugin code that polls for Stop (``is_interrupted``) must also honour yield (``consume_yield``).

Root cause it prevents: run_in_user_terminal waited up to 10 min on the owner's terminal while the owner typed
in the chat. Core delivers a mid-turn chat message only after the running tool returns, and asks long tools to
return early with ``tools.interrupt.request_yield``. The plugin's wait loops checked Stop but never yield, so
the message sat unseen until the owner pressed Esc (self-heal agent-d01a5a5c1d). Any plugin tool that waits in
a loop long enough to check Stop waits long enough to need yield too.

Run: ``python -m pytest tests/test_yield_contract_guard.py`` or ``python tests/test_yield_contract_guard.py``.
"""
import ast
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Spelled in halves so this file does not trip its own scan.
STOP = re.compile(r"\bis_" + r"interrupted\b")
YIELD = re.compile(r"\bconsume_" + r"yield\b")
SCAN_PREFIX = ("plugins/", "tools/")


def _is_test(path: str) -> bool:
    name = Path(path).name
    return name.startswith(("test_", "tests_")) or name == "conftest.py" or "/tests/" in path


def _code(text: str) -> str:
    """Drop comment lines so prose that mentions the API is not counted."""
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _public_control(code: str) -> tuple[bool, set[str]]:
    """Recognize real named public polls and compared results, not prose.

    This is a lexical conservation guard, not proof of loop control flow; real
    registry tests exercise persistent Stop and one-shot yield behavior.
    """
    tree = ast.parse(code)
    names = {a.asname or a.name for n in ast.walk(tree)
             if isinstance(n, ast.ImportFrom) and n.module == 'hermes_cli.plugin_runtime'
             for a in n.names if a.name == 'poll_tool_control'}
    polls = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id in names for n in ast.walk(tree))
    states = {value.value for n in ast.walk(tree) if isinstance(n, ast.Compare)
              for value in [n.left, *n.comparators]
              if isinstance(value, ast.Constant) and value.value in ('stop', 'yield')}
    return polls, states


def violations(root: Path, files: list[str]) -> list[str]:
    bad = []
    for rel in files:
        if not rel.endswith(".py") or not rel.startswith(SCAN_PREFIX) or _is_test(rel):
            continue
        try:
            raw = (root / rel).read_text(errors="replace")
            code = _code(raw)
        except OSError:
            continue
        polls, states = _public_control(raw)
        if ((STOP.search(code) and not YIELD.search(code))
                or (polls and not {'stop', 'yield'} <= states)):
            bad.append(rel)
    return bad


def _tracked() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.splitlines()


class YieldContractGuard(unittest.TestCase):
    def test_every_stop_polling_plugin_also_yields(self):
        bad = violations(ROOT, _tracked())
        self.assertEqual(bad, [], 'these files poll control without conserving Stop and yield. '
                         'Prefer the named public poll_tool_control() and handle both results; '
                         'legacy Stop readers must still consume yield. Return early with work left running.')

    def test_guard_flags_a_stop_only_wait_loop(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "plugins" / "x").mkdir(parents=True)
            (root / "plugins" / "x" / "__init__.py").write_text(
                "from tools.interrupt import is_" "interrupted\nwhile not is_" "interrupted():\n    pass\n")
            (root / "plugins" / "y").mkdir()
            (root / "plugins" / "y" / "__init__.py").write_text(
                "from tools.interrupt import is_" "interrupted, consume_" "yield\n")
            (root / "plugins" / "x" / "tests_x.py").write_text("is_" "interrupted()\n")
            (root / "plugins" / "z.py").write_text("# is_" "interrupted is mentioned only in prose\n")
            files = ["plugins/x/__init__.py", "plugins/y/__init__.py", "plugins/x/tests_x.py", "plugins/z.py"]
            self.assertEqual(violations(root, files), ["plugins/x/__init__.py"])

    def test_user_terminal_is_in_scope(self):
        # The plugin that caused this guard must stay covered: it polls Stop, so the scan reads it.
        self.assertIn("plugins/user-terminal/__init__.py", _tracked())
        code = _code((ROOT / "plugins/user-terminal/__init__.py").read_text())
        polls, states = _public_control(code)
        self.assertTrue((STOP.search(code) and YIELD.search(code))
                        or (polls and {'stop', 'yield'} <= states))
        self.assertEqual(violations(ROOT, ['plugins/user-terminal/__init__.py']), [])

    def test_public_poll_requires_both_result_branches_and_ignores_prose(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'plugins').mkdir()
            prefix = 'from hermes_cli.plugin_runtime import poll_tool_control as poll\ncontrol = poll()\n'
            cases = {
                'both': prefix + "if control == 'stop': pass\nif control == 'yield': pass\n",
                'stop_only': prefix + "if control == 'stop': pass\n# yield\nlabel = 'yield'\n",
                'yield_only': prefix + "if control == 'yield': pass\n",
                'no_branches': prefix + "label = 'stop yield'\n",
            }
            for name, text in cases.items():
                (root / 'plugins' / (name + '.py')).write_text(text)
            files = ['plugins/' + name + '.py' for name in cases]
            self.assertEqual(violations(root, files),
                             ['plugins/stop_only.py', 'plugins/yield_only.py', 'plugins/no_branches.py'])


if __name__ == "__main__":
    unittest.main()
