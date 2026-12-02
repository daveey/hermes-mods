#!/usr/bin/env python3
"""Report drift between account-usage's audited pins and a Hermes core checkout.

Stdlib only; reads files, imports nothing from core. Exit 0 = every pin matches,
1 = drift (manual account choice is refused on hosts running that core until the
seams are re-audited and the pins refreshed), 2 = cannot check.

    check_compat.py [--core ~/.hermes/hermes-agent] [--json]

Pins checked:
- execution-compatibility.json: sha256 of each core file whose seams install() wraps
  or depends on: one digest or a list of every audited version (a core matching none
  makes install() refuse and selection fail closed);
- fast-rate-limit-fallback/compatibility.json: AST digest of each core function that plugin
  wraps or guards (its install() refuses on a mismatch);
- fast-rate-limit-fallback/account-usage-compatibility.json: sha256 of this plugin's
  selection.py (a mismatch makes fast-rate-limit-fallback refuse to compose with it).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent


def _load_pins():
    """The shared drift definition (pins.py), loaded by path: a hyphenated plugin dir is no package."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('account_usage_pins', PLUGIN / 'pins.py')
    module = importlib.util.module_from_spec(spec)
    import threading as _hermes_threading
    with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        module._hermes_loading = True
        _prev_mod = sys.modules.get(spec.name)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if _prev_mod is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = _prev_mod
            raise
        finally:
            module.__dict__.pop('_hermes_loading', None)
    return module


_pins = _load_pins()
_sha = _pins.sha
_accepted = _pins.accepted


def _function_digest(core, key):
    """fast-rate-limit-fallback's pin for 'module:function', computed without importing core:
    sha256 of the attribute-free AST dump of the module's last top-level def of that name
    (the same node its _fingerprint parses from inspect.getsource)."""
    import ast
    import hashlib
    module, _, name = key.partition(':')
    path = Path(core) / (module.replace('.', '/') + '.py')
    if not path.is_file():
        return 'missing'
    try:
        tree = ast.parse(path.read_bytes())
    except SyntaxError:
        return 'unparsable'
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if not nodes:
        return 'missing'
    return hashlib.sha256(ast.dump(nodes[-1], include_attributes=False).encode()).hexdigest()


# ast.dump's node fields differ across Python minors, so the pins only reproduce under the
# Python the Hermes runtime fingerprints with (macOS /usr/bin/python3 is 3.9).
AST_PYTHON = (3, 14)


def _ast_pythons(core):
    import glob
    yield Path(core) / '.venv' / 'bin' / 'python'
    tools = Path.home() / '.hermes' / 'tools' / ('python-%d.%d.*' % AST_PYTHON) / 'bin' / 'python3'
    for path in sorted(glob.glob(str(tools)), reverse=True):
        yield Path(path)


def _function_digests(core, keys):
    """({key: digest}, None), or (None, why) when no AST_PYTHON interpreter is available."""
    if sys.version_info[:2] == AST_PYTHON:
        return {key: _function_digest(core, key) for key in keys}, None
    for python in _ast_pythons(core):
        if not python.is_file():
            continue
        try:
            run = subprocess.run([str(python), '-I', str(Path(__file__).resolve()), '--ast-digests',
                                  json.dumps([str(core), list(keys)])], capture_output=True, text=True, timeout=60)
            if run.returncode == 0:
                return json.loads(run.stdout), None
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return None, 'no Python %d.%d found to compute its AST pins' % AST_PYTHON


def core_inputs(plugin=PLUGIN):
    """Every core path (relative, '/'-separated) check() reads: the execution pins' files plus the
    module of each fast-rate-limit-fallback function pin. A caller that materializes a partial
    core tree (the hub's fork-main watch) must copy all of these, or check() reports 'missing'."""
    paths = set(json.loads((plugin / 'execution-compatibility.json').read_text()))
    fallback = plugin.parent / 'fast-rate-limit-fallback' / 'compatibility.json'
    if fallback.is_file():
        for key in json.loads(fallback.read_text()):
            paths.add(key.partition(':')[0].replace('.', '/') + '.py')
    return sorted(paths)


def check(core, plugin=PLUGIN):
    core = Path(core).expanduser().resolve()
    pins = json.loads((plugin / 'execution-compatibility.json').read_text())
    drift = [{'pin': 'execution-compatibility.json', **item} for item in _pins.pin_drift(core, pins)]
    skipped = []
    fallback = plugin.parent / 'fast-rate-limit-fallback' / 'compatibility.json'
    if fallback.is_file():
        function_pins = json.loads(fallback.read_text())
        digests, why = _function_digests(core, list(function_pins))
        if digests is None:
            skipped.append({'pin': 'fast-rate-limit-fallback/compatibility.json', 'why': why})
            digests, function_pins = {}, {}
        for key, value in function_pins.items():
            actual = digests.get(key, 'missing')
            if actual not in _accepted(value):
                drift.append({'pin': 'fast-rate-limit-fallback/compatibility.json',
                              'file': key, 'expected': value, 'actual': actual})
    composition = plugin.parent / 'fast-rate-limit-fallback' / 'account-usage-compatibility.json'
    if composition.is_file():
        expected = json.loads(composition.read_text()).get('selection_sha256')
        actual = _sha(plugin / 'selection.py')
        if expected != actual:
            drift.append({'pin': 'fast-rate-limit-fallback/account-usage-compatibility.json',
                          'file': 'plugins/account-usage/selection.py', 'expected': expected, 'actual': actual})
    try:
        head = subprocess.run(['git', '-C', str(core), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        head = None
    return {'ok': not drift, 'core': str(core), 'core_head': head, 'drift': drift, 'skipped': skipped}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--core', default=str(Path.home() / '.hermes' / 'hermes-agent'))
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--ast-digests', help=argparse.SUPPRESS)  # internal: [core, [keys]] under AST_PYTHON
    args = parser.parse_args(argv)
    if args.ast_digests is not None:
        if sys.version_info[:2] != AST_PYTHON:
            return 3
        core, keys = json.loads(args.ast_digests)
        print(json.dumps({key: _function_digest(core, key) for key in keys}))
        return 0
    if not (Path(args.core).expanduser() / 'agent').is_dir():
        print(f'cannot check: {args.core} is not a Hermes core checkout', file=sys.stderr)
        return 2
    report = check(args.core)
    if args.json:
        print(json.dumps(report, indent=2))
    elif report['ok']:
        print(f"account-usage pins match core {report['core_head'] or report['core']}")
    else:
        print(f"account-usage pins DRIFT against core {report['core_head'] or report['core']}:")
        for item in report['drift']:
            expected = item['expected']
            shown = (expected[:12] if isinstance(expected, str) else
                     ' or '.join(str(e)[:12] for e in expected) if isinstance(expected, list) and expected
                     else f'malformed pin {expected!r}')
            print(f"  {item['pin']}: {item['file']} expected {shown} got {item['actual'][:12]}")
    if not args.json:
        for item in report['skipped']:
            print(f"  not checked: {item['pin']} ({item['why']})")
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
