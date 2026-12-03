"""Read-only managed-launcher binding; never execute runtime discovery.

Git identity is provenance, not independent approval. Core/PM/dependencies remain
managed-install trust and must be audited separately from this custom launcher.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess


class BindingError(ValueError):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    data = path.read_bytes()
    if len(data) > 2 * 1024 * 1024:
        raise BindingError('binding source too large')
    return data


def shell(command):
    return '#!/bin/sh\nexec ' + shlex.join(command) + ' "$@"\n'


def parse_shell(path):
    text = read(path).decode('utf-8')
    if not text.startswith('#!/bin/sh\nexec ') or not text.endswith(' "$@"\n'):
        raise BindingError('noncanonical managed launcher')
    command = shlex.split(text[len('#!/bin/sh\nexec '):-len(' "$@"\n')])
    if not command or text != shell(command):
        raise BindingError('extra launcher prelude or shell syntax')
    return command


def evaluate(node, names):
    """Tiny data-only renderer language, not eval/compile/import of core code."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.Tuple):
        return tuple(evaluate(x, names) for x in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = evaluate(node.left, names), evaluate(node.right, names)
        if type(a) is str and type(b) is str:
            return a + b
    if isinstance(node, ast.JoinedStr):
        return ''.join(str(evaluate(x, names)) for x in node.values)
    if isinstance(node, ast.FormattedValue) and node.format_spec is None and node.conversion in (-1, 114):
        value = evaluate(node.value, names)
        return repr(value) if node.conversion == 114 else str(value)
    if isinstance(node, ast.Call) and not node.keywords:
        args = [evaluate(x, names) for x in node.args]
        if isinstance(node.func, ast.Name) and node.func.id == 'repr' and len(args) == 1:
            return repr(args[0])
        if isinstance(node.func, ast.Attribute) and node.func.attr == 'replace' and len(args) == 2:
            value = evaluate(node.func.value, names)
            if type(value) is str and all(type(x) is str for x in args):
                return value.replace(*args)
    raise BindingError('unsupported managed renderer expression')


def render(template, recovery, root, *, inline=False):
    names = {'root': str(root), 'module': 'hermes_cli.main', 'func': 'main'}
    constants = {'INTERRUPTED_PULL_MARKER', 'RECOVERY_CLOSURE', 'RECOVERY_CLOSURE_DIR',
                 'RECOVERY_CLOSURE_INIT', 'RECOVERY_CLOSURE_MANIFEST'}
    for node in ast.parse(recovery).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in constants:
                names[node.targets[0].id] = ast.literal_eval(node.value)
    tree = ast.parse(template)
    if inline:
        # The publisher module also contains executable install/discovery code.
        # Read only these literal data declarations, never interpret that code.
        for key in ('PIN_DEFAULT_HOME_FLAG', '_CLOSURE_REPAIR', 'ENTRY_POINTS'):
            declarations = [node for node in tree.body if isinstance(node, ast.Assign)
                            and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                            and node.targets[0].id == key]
            if len(declarations) != 1:
                raise BindingError('missing or duplicate inline renderer data')
            try:
                names[key] = ast.literal_eval(declarations[0].value)
            except (ValueError, TypeError) as exc:
                raise BindingError('nonliteral inline renderer data') from exc
        entry = names['ENTRY_POINTS']
        if (not isinstance(entry, dict) or entry.get('hermes') != ('hermes_cli.main', 'main')
                or type(names['PIN_DEFAULT_HOME_FLAG']) is not str
                or type(names['_CLOSURE_REPAIR']) is not str):
            raise BindingError('invalid inline renderer data')
    else:
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                names[node.targets[0].id] = evaluate(node.value, names)
    function_name = '_launcher_script' if inline else 'render'
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == function_name]
    if len(functions) != 1:
        raise BindingError('managed renderer missing or duplicated')
    statements = functions[0].body
    if inline:
        # These two exact source expressions stand for pre-bound publication
        # inputs, NOT generally allowed calls, attributes or subscripts.
        prefix = ast.parse('module, func = ENTRY_POINTS[name]\nroot = str(repo_root.resolve())').body
        if (len(statements) < 3 or any(ast.dump(actual) != ast.dump(expected)
                                     for actual, expected in zip(statements[:2], prefix))):
            raise BindingError('unsupported inline renderer inputs')
        statements = statements[2:]
    for index, statement in enumerate(statements):
        if isinstance(statement, ast.ImportFrom) and statement.module == 'hermes_cli._early_recovery' and statement.level == 0:
            if any(x.name not in constants or x.asname for x in statement.names):
                raise BindingError('unsupported renderer import')
        elif isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name):
            names[statement.targets[0].id] = evaluate(statement.value, names)
        elif isinstance(statement, ast.Return) and index == len(statements) - 1:
            result = evaluate(statement.value, names)
            if type(result) is not str:
                raise BindingError('managed renderer did not produce a string')
            return result
        else:
            raise BindingError('unsupported renderer statement')
    raise BindingError('managed renderer missing')


def git(root, *args):
    # Fixed system Git, no hooks, pager, lazy network fetch, or inherited routing.
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0')
    done = subprocess.run(['/usr/bin/git', '--no-replace-objects', '-C', str(root), *args],
                          env=env, capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise BindingError('managed Git provenance unavailable')
    return done.stdout


def resolve(home=None, *, _with_command=False):
    """Read bytes/Git objects only: no bootstrap, provider, repair or token reads."""
    convenience = (Path.home() if home is None else Path(home)) / '.local/bin/hermes'
    forwarding = parse_shell(convenience)
    if len(forwarding) != 1 or not Path(forwarding[0]).is_absolute():
        raise BindingError('expected managed convenience forwarder')
    launcher = Path(forwarding[0])
    if launcher.parts[-3:] != ('.hermes', 'bin', 'hermes'):
        raise BindingError('unexpected managed launcher selection')
    root = launcher.parents[2].resolve(strict=True)
    commit = git(root, 'rev-parse', 'HEAD').decode().strip()
    if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', commit):
        raise BindingError('invalid managed commit')
    records = {}
    sources = {}
    # Grammar is a property of the pinned commit, never of a dirty/missing
    # working-tree file. A failed tree read or modern render cannot downgrade.
    template_path = 'hermes_cli/_launch_template.py'
    has_template_file = bool(git(root, 'ls-tree', '--full-tree', '-z', commit, '--', template_path))
    required_files = ('hermes_cli/_early_recovery.py', 'hermes_cli/_launchers.py')
    if has_template_file:
        required_files = ('hermes_cli/_launch_template.py', *required_files)
    for relative in required_files:
        source = git(root, 'show', commit + ':' + relative)
        if read(root / relative) != source:
            raise BindingError('managed publication source differs from Git')
        sources[relative] = source
        records[relative] = {'blob': git(root, 'rev-parse', commit + ':' + relative).decode().strip(),
                             'sha256': sha(source)}
    command = parse_shell(launcher)
    if len(command) != 4 or command[1:3] != ['-I', '-c'] or not Path(command[0]).is_absolute():
        raise BindingError('unexpected managed interpreter flags')
    renderer_path = template_path if has_template_file else 'hermes_cli/_launchers.py'
    expected = render(sources[renderer_path], sources['hermes_cli/_early_recovery.py'],
                      root, inline=not has_template_file)
    if command[3] != expected:
        raise BindingError('managed launcher differs from complete committed template')
    python = Path(command[0])
    if not python.is_file() or not os.access(python, os.X_OK):
        raise BindingError('managed interpreter unavailable')
    # Persisted POSIX publishers select the Python package recorded by PM, not
    # an arbitrary absolute executable substituted into an otherwise valid shim.
    store = python.parents[2]
    facts_path = store / 'facts.json'
    facts_bytes = read(facts_path)
    facts = json.loads(facts_bytes)
    entry = facts.get('packages', {}).get('python', {}).get('entry')
    if not isinstance(entry, str) or not entry or Path(entry).is_absolute() or '..' in Path(entry).parts:
        raise BindingError('invalid managed Python selection')
    if python != store / entry / 'bin/python3':
        raise BindingError('interpreter differs from managed Python selection')
    receipt = {'version': 1, 'trust': 'managed-core-and-dependencies-not-plugin-approval',
            'python_facts': str(facts_path), 'python_facts_sha256': sha(facts_bytes),
            'convenience': str(convenience), 'launcher': str(launcher), 'core': str(root),
            'commit': commit, 'sources': records, 'launcher_sha256': sha(read(launcher)),
            'python': str(python), 'python_sha256': sha(python.read_bytes())}
    return (receipt, command) if _with_command else receipt


def command(module, argv):
    # Refuse foreign leading verbs/options and help with any tail: pm repair,
    # kanban why and post-swap dispatch must not be reachable through pool argv.
    # Pool serve is also a bootstrap verb: line 577 defers attestation comparisons;
    # line 694 selects proof-home. Inherited HERMES_PROOF_HOME can re-home
    # HERMES_HOME (token directory and credential home); an agent-origin
    # Desktop-shaped environment on a production home exits 2. Keep serve unchanged.
    if (argv and argv[0] not in ('ask', 'models', 'check', 'serve', 'env', 'status')
            and argv not in (['-h'], ['--help'])):
        raise BindingError('not a pool command')
    bound, selected = resolve(_with_command=True)
    # The full rendered launcher is authenticated as publication DATA, never
    # executed here. Its CLI dispatch branches (--run-module, print-runtime)
    # belong to Hermes, not the pool command. Use this plugin-owned program.
    # Match runtime_command's isolated managed bootstrap, retaining PM's dynamic
    # activation/update ownership without importing the CLI main dispatcher.
    body = (
        "import os, sys, runpy; "
        "os.environ.pop('PYTHONHOME', None); os.environ.pop('PYTHONPATH', None); "
        "os.environ.pop('VIRTUAL_ENV', None); "
        f"sys.path.insert(0, {bound['core']!r}); "
        "sys._hermes_pin_default_home = True; "
        "import hermes_bootstrap; "
        f"sys.argv = [{str(module)!r}] + sys.argv[1:]; "
        f"runpy.run_path({str(module)!r}, run_name='__main__')"
    )
    return [selected[0], '-I', '-c', body, *argv]


def main():
    import sys
    try:
        if sys.argv[1:] == ['binding']:
            print(json.dumps(resolve(), sort_keys=True))
            return 0
        selected = command(Path(__file__).resolve().with_name('pool_llm.py'), sys.argv[1:])
    except (ValueError, OSError, KeyError, TypeError, SyntaxError):
        print('hermes-pool-llm: installed managed runtime binding invalid', file=sys.stderr)
        return 2
    os.execv(selected[0], selected)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
