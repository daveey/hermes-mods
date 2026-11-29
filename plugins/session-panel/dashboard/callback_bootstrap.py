"""Closed registration-only callback bootstrap; no discovery, generic register or agent startup.

Only sibling implementations explicitly listed here are executable. All support bytes are authenticated
before the first plugin import. Private package loaders compile those exact bounded bytes, not pyc files;
late imports in that namespace cannot escape the declared closure. Core compares the actual registrations
and identity-bound companions after this factory returns, before initial publication/READY.
"""
from __future__ import annotations

import builtins
import hashlib
import importlib
import importlib.abc
import importlib.util
from pathlib import Path
import sys
import types

from hermes_cli.serve_producer_protocol import ProtocolError

MAX_SOURCE = 4 * 1024 * 1024
# A closed policy, not names from a request or plugin enablement guesses.
POLICY = {
    'kanban-honest-done': ('done', 'core', 'register_with',
                         ('core.py', 'acceptance.py', 'comment_branches.py', 'consent.py', 'delivery.py',
                          'origin_gone.py', 'origin_receipts.py', 'shell_commands.py', 'thresholds.py')),
    'chat-closeout': ('waiting', '', 'register_waiting_with',
                      ('__init__.py', 'core.py', 'waiting_inputs.py', 'hook_work.py')),
}


def _root(name):
    return (Path(__file__).resolve().parents[2] / name).resolve(strict=True)


def _read(path):
    try:
        with path.open('rb') as stream:
            data = stream.read(MAX_SOURCE + 1)
    except OSError:
        raise ProtocolError('callback support missing') from None
    if len(data) > MAX_SOURCE:
        raise ProtocolError('callback support too large')
    return data


def _shared_path():
    return _root('session-panel').parent / 'kanban_inventory.py'


def capture_support(registry):
    """Snapshot support for real, supported registrations. Unknown registrations fail in the child, not empty."""
    path = _shared_path()
    result: dict = {'__shared__': {'path': str(path), 'sha256': hashlib.sha256(_read(path)).hexdigest()}}
    for name, (kind, _, _, files) in POLICY.items():
        if name in registry[kind]:
            root = _root(name)
            result[name] = {'root': str(root), 'files': {
                file: hashlib.sha256(_read(root / file)).hexdigest() for file in files}}
    return result


def _authenticated(manifest):
    registry = manifest['callback_registry']
    support = manifest.get('callback_bootstrap')
    wanted = set(registry['done']) | set(registry['waiting'])
    if type(support) is not dict or set(support) != wanted | {'__shared__'} or not wanted <= POLICY.keys():
        raise ProtocolError('unsupported configured callback bootstrap')
    shared_path = _shared_path()
    shared = support['__shared__']
    if (type(shared) is not dict or set(shared) != {'path', 'sha256'}
            or shared['path'] != str(shared_path)):
        raise ProtocolError('shared support closure')
    try:
        resolved = shared_path.resolve(strict=True)
    except OSError:
        raise ProtocolError('shared support missing') from None
    if resolved.parent != shared_path.parent:
        raise ProtocolError('shared support escapes root')
    shared_source = _read(shared_path)
    if hashlib.sha256(shared_source).hexdigest() != shared['sha256']:
        raise ProtocolError('shared support digest mismatch')
    authenticated = {}
    for name in sorted(wanted):
        kind, _, _, files = POLICY[name]
        # wanted is the union of these two registries: exclusion from the other
        # kind already implies membership in this one. Keep one authority check.
        if name in registry['waiting' if kind == 'done' else 'done']:
            raise ProtocolError('callback registration kind')
        entry = support[name]
        root = _root(name)
        if type(entry) is not dict or set(entry) != {'root', 'files'} or entry['root'] != str(root):
            raise ProtocolError('callback registration root')
        digests = entry['files']
        if type(digests) is not dict or set(digests) != set(files):
            raise ProtocolError('callback support closure')
        data = {}
        for file in files:
            path = root / file
            if path.resolve(strict=True).parent != root:
                raise ProtocolError('callback support escapes root')
            source = _read(path)
            if hashlib.sha256(source).hexdigest() != digests[file]:
                raise ProtocolError('callback support digest mismatch')
            data[file] = source
        # Every plugin-owned function/companion must come from this very closure, with the same digest.
        for descriptor in registry[kind][name].values():
            if descriptor is None:
                continue
            path = Path(descriptor['path'])
            if path.parent != root or digests.get(path.name) != descriptor['sha256']:
                raise ProtocolError('callback function outside authenticated closure')
        authenticated[name] = (root, data)
    return authenticated, (shared_path, shared_source)


def _support_builtins(shared):
    """Give only verified modules a runpy view executing the authenticated shared bytes.

    No process-wide monkeypatch: ordinary plugins and stdlib runpy remain untouched. The
    view stays with each verified module, so deferred use cannot reopen mutable source.
    """
    import runpy
    proxy = types.ModuleType('runpy')
    proxy.__dict__.update(runpy.__dict__)

    def run_path(path_name, init_globals=None, run_name=None):
        if shared is None:
            raise ProtocolError('undeclared shared support execution')
        path, source = shared
        if Path(path_name).absolute() != path:
            raise ProtocolError('undeclared shared support execution')
        namespace = dict(init_globals or {})
        namespace.update(__name__=run_name or '<run_path>', __file__=str(path),
                         __package__='', __spec__=None, __cached__=None,
                         __builtins__=builtins.__dict__)
        exec(compile(source, str(path), 'exec', dont_inherit=True), namespace)
        return namespace

    proxy.__dict__['run_path'] = run_path
    original_import = builtins.__import__

    def support_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'runpy' and level == 0:
            return proxy
        return original_import(name, globals, locals, fromlist, level)

    return dict(builtins.__dict__, __import__=support_import)


def load_provider_api(path, manifest):
    """Load the API with shared support frozen BEFORE its top-level run_path executes.

    The caller's core execution guard authenticates the dashboard source itself; this
    loader adds the shared parent-directory dependency to that immutable generation.
    """
    _, shared = _authenticated(manifest)
    path = Path(path)
    if path != Path(__file__).resolve().with_name('plugin_api.py'):
        raise ProtocolError('provider API path')
    name = '_session_panel_producer_api_v1'
    loader = _VerifiedLoader(path, _read(path), False, shared)
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


class _VerifiedLoader(importlib.abc.Loader):
    def __init__(self, path, source, package, shared=None):
        self.path, self.source, self.package, self.shared = path, source, package, shared

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = str(self.path)
        module.__dict__['__builtins__'] = _support_builtins(self.shared)
        if self.package:
            module.__path__ = [str(self.path.parent)]
        # Whole authenticated source module, never AST extraction or a callback text slice.
        code = compile(self.source, str(self.path), 'exec', dont_inherit=True)
        exec(code, module.__dict__)


class _ClosedFinder(importlib.abc.MetaPathFinder):
    def __init__(self, packages, shared=None):
        self.packages, self.shared = packages, shared

    def find_spec(self, fullname, path=None, target=None):
        for prefix, (root, files) in self.packages.items():
            if fullname == prefix or fullname.startswith(prefix + '.'):
                suffix = fullname[len(prefix):].lstrip('.')
                file = '__init__.py' if not suffix else suffix + '.py'
                if file not in files:
                    raise ProtocolError('undeclared callback module import')
                loader = _VerifiedLoader(root / file, files[file], not suffix, self.shared)
                return importlib.util.spec_from_loader(fullname, loader, is_package=not suffix)
        return None


def bootstrap(manifest):
    authenticated, shared = _authenticated(manifest)  # authenticate ALL before ANY registrar import
    if not authenticated:
        return
    from hermes_cli import kanban_session_activity as activity
    from hermes_cli.serve_producer_callbacks import verify
    packages = {}
    for name, (root, files) in authenticated.items():
        prefix = '_panel_safe_' + name.replace('-', '_')
        if any(loaded == prefix or loaded.startswith(prefix + '.') for loaded in sys.modules):
            raise ProtocolError('callback namespace already loaded')
        packages[prefix] = (root, files)
    finder = _ClosedFinder(packages, shared)
    sys.meta_path.insert(0, finder)
    # Kept for the child's lifetime: any deferred sibling import uses the authenticated frozen bytes.
    for name, (root, files) in authenticated.items():
        _, module_name, registrar, _ = POLICY[name]
        prefix = '_panel_safe_' + name.replace('-', '_')
        if module_name:
            package = types.ModuleType(prefix)
            package.__path__ = [str(root)]
            sys.modules[prefix] = package  # synthetic namespace; NEVER the honest-done generic __init__
        for file in files:
            suffix = '' if file == '__init__.py' else '.' + Path(file).stem
            importlib.import_module(prefix + suffix)
        module = sys.modules[prefix + ('.' + module_name if module_name else '')]
        getattr(module, registrar)(activity)
    verify(manifest['callback_registry'])
