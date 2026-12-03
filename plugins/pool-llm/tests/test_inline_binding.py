"""Frozen real inline grammar and installed publication oracle; never execute core."""
import json
import os
from pathlib import Path
import subprocess

import pytest
from test_runtime_binding import binding, fixture_runtime, launch

FIXTURES = Path(__file__).with_name('fixtures')


def commit(root):
    subprocess.check_call(['/usr/bin/git', '-C', str(root), 'add', '-A'])
    subprocess.check_call(['/usr/bin/git', '-C', str(root), '-c', 'user.name=Fixture',
                           '-c', 'user.email=fixture@example.com', 'commit', '-qm', 'inline publication'])


def inline_runtime(tmp_path):
    root, launcher, env = fixture_runtime(tmp_path)
    (root / 'hermes_cli/_launch_template.py').unlink()
    for source, target in [('inline_launchers.py.txt', '_launchers.py'),
                           ('inline_recovery.py.txt', '_early_recovery.py')]:
        (root / 'hermes_cli' / target).write_bytes((FIXTURES / source).read_bytes())
    program = (FIXTURES / 'inline_program.py.txt').read_text().replace(
        repr('__FIXTURE_CORE_ROOT__'), repr(str(root)))
    selected = binding.parse_shell(launcher)
    selected[3] = program
    launcher.write_text(binding.shell(selected))
    commit(root)
    return root, launcher, env


def test_actual_inline_grammar_matches_independent_publication(tmp_path):
    root, _, env = inline_runtime(tmp_path)
    child = launch(env, 'binding')
    assert child.returncode == 0, child.stderr
    receipt = json.loads(child.stdout)
    assert set(receipt['sources']) == {'hermes_cli/_launchers.py', 'hermes_cli/_early_recovery.py'}
    assert receipt['core'] == str(root)
    assert not Path(env['HERMES_HOME']).exists()
    # An untracked modern source cannot select the modern grammar.
    (root / 'hermes_cli/_launch_template.py').write_text('raise RuntimeError("not committed")\n')
    assert launch(env, 'binding').returncode == 0


@pytest.mark.parametrize('mutation', ['prelude', 'tail', 'body'])
def test_inline_complete_program_equality(tmp_path, mutation):
    _, launcher, env = inline_runtime(tmp_path)
    selected = binding.parse_shell(launcher)
    if mutation == 'body':
        selected[3] = selected[3].replace('import hermes_bootstrap', 'import unrelated_bootstrap')
    else:
        code = 'raise RuntimeError("unpublished prelude")\n'
        selected[3] = code + selected[3] if mutation == 'prelude' else selected[3] + code
    launcher.write_text(binding.shell(selected))
    assert launch(env, 'binding').returncode == 2


@pytest.mark.parametrize('source', ['_launchers.py', '_early_recovery.py'])
@pytest.mark.parametrize('mutation', ['missing', 'dirty'])
def test_inline_missing_or_dirty_sources_refused(tmp_path, source, mutation):
    root, _, env = inline_runtime(tmp_path)
    path = root / 'hermes_cli' / source
    if mutation == 'missing':
        path.unlink()
    else:
        path.write_text(path.read_text() + '\n# dirty\n')
    assert launch(env, 'binding').returncode == 2


@pytest.mark.parametrize('mutation', ['missing', 'dirty', 'invalid', 'executable'])
def test_committed_modern_template_never_falls_back(tmp_path, mutation):
    root, launcher, env = inline_runtime(tmp_path)
    template = root / 'hermes_cli/_launch_template.py'
    program = binding.parse_shell(launcher)[3]
    template.write_text('def render(root, module, func):\n    return ' + repr(program) + '\n')
    commit(root)
    assert launch(env, 'binding').returncode == 0
    if mutation == 'missing':
        template.unlink()
    elif mutation == 'dirty':
        template.write_text(template.read_text() + '# dirty\n')
    else:
        template.write_text('def render(:\n' if mutation == 'invalid' else
                            'def render(root,module,func):\n    return __import__("os").getcwd()\n')
        commit(root)
    assert launch(env, 'binding').returncode == 2


@pytest.mark.parametrize('old,new', [
    ('root = str(repo_root.resolve())', 'root = str(repo_root.absolute())'),
    ('module, func = ENTRY_POINTS[name]', 'module, func = evil()'),
    ('repr(root)', '__import__("os").getcwd()'),
    ('PIN_DEFAULT_HOME_FLAG = "_hermes_pin_default_home"', 'PIN_DEFAULT_HOME_FLAG = str("evil")'),
    ('return (', 'return __import__("os").getcwd()\n    return ('),
])
def test_executable_inline_renderer_expressions_fail_closed(tmp_path, old, new):
    root, _, env = inline_runtime(tmp_path)
    path = root / 'hermes_cli/_launchers.py'
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    commit(root)
    assert launch(env, 'binding').returncode == 2


def test_inline_module_side_effects_are_not_executed(tmp_path):
    root, _, env = inline_runtime(tmp_path)
    marker = tmp_path / 'imported'
    path = root / 'hermes_cli/_launchers.py'
    path.write_text(f'open({str(marker)!r}, "w").close()\n' + path.read_text())
    commit(root)
    assert launch(env, 'binding').returncode == 0
    assert not marker.exists()


def test_real_installed_binding_offline(monkeypatch):
    home = os.environ.get('POOL_INSTALLED_HOME')
    if not home:
        pytest.skip('explicit installed home required; unavailable in public CI')
    original_run = subprocess.run

    def offline_git_only(argv, **kwargs):
        assert argv[0] == '/usr/bin/git', 'resolution attempted runtime execution'
        return original_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, 'run', offline_git_only)
    receipt = binding.resolve(home)
    assert receipt['python_facts_sha256']
    assert receipt['launcher_sha256']
    print('Offline installed binding:', json.dumps(receipt, sort_keys=True))
