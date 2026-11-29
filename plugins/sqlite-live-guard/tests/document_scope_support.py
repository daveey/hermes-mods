"""Shared helpers for the document-scope (data-only backtick/brace/$PWD) tests.

Loads the plugin's guard.py exactly as production does. `baseline()` is the verdict with the
document-scope exemption switched off, i.e. the floor this rule narrows. Synthetic fixtures only.
"""
import contextlib
import importlib.util
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('document_scope_guard', PLUGIN / 'guard.py')
g = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(g)
g.check_shell('true')  # publishes g._SHELL_CONTEXT
ctx = g._SHELL_CONTEXT

NoCertificate = getattr(ctx, '_NoCertificate', type('MissingNoCertificate', (Exception,), {}))
BQ = chr(96)  # backtick, built indirectly so the source stays plain text
UNSUPPORTED = 'file mutation in an unsupported shell state context'


def certificate(text):
    """(ok, kind-or-reason, twin) from the production certificate."""
    try:
        kind, twin = ctx._document_certificate(text, g)
        return True, kind, twin
    except (NoCertificate, OSError) as e:
        return False, str(e), None


def sed_program(s):
    return ctx._doc_sed_program(s)


@contextlib.contextmanager
def exemption_off():
    old = getattr(ctx, '_document_scope_exempt', None)
    ctx._document_scope_exempt = lambda *a, **k: False
    try:
        yield
    finally:
        if old is None:
            del ctx._document_scope_exempt
        else:
            ctx._document_scope_exempt = old


def baseline(text, cwd=''):
    """Verdict of the same guard with the exemption disabled (the floor)."""
    with exemption_off():
        return g.check_shell(text, cwd)


def command(folder, kind='sed'):
    prefix = f'cd {folder} && cp input.md output.md && '
    return prefix + ("sed -i '1s/alpha/`data`/; 2s/beta/{note}/' output.md && sed -n 1p output.md" if kind == 'sed'
                     else 'grep -n "alpha\\`data\\`" input.md | cut -c1-80')
