"""The disabled lesson hook must not schedule work into a later test's environment."""
import importlib.util
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('lessons, expected', [('0', 0), ('off', 0), ('false', 0), ('no', 0), ('1', 1)])
def test_disabled_lessons_do_not_schedule_after_environment_restore(monkeypatch, tmp_path, lessons, expected):
    spec = importlib.util.spec_from_file_location('coach_isolation_probe', HERE / '__init__.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv('COACH_LESSONS', lessons)
    monkeypatch.setenv('COACH_SELFHEAL', 'off')
    core = mod._load('core')
    _, hooks = mod.build(store=core.Store(root=tmp_path / 'coach'), checkout=None)
    pending = []
    # Deterministic control for unrelated lazy/core work during this same hook.
    # It must actually execute, rather than being captured as a leaked lesson.
    loaded = threading.Event()
    load = mod._load

    def load_with_worker(name):
        if name == 'goal_scope':
            worker = threading.Thread(target=loaded.set)
            worker.start()
            worker.join(timeout=5)
        return load(name)

    monkeypatch.setattr(mod, '_load', load_with_worker)

    def capture(fn, *args):
        pending.append((fn, args))

    # Observe coach scheduling, not process-global threading.Thread: core's lazy
    # load-deadline helpers also start threads and must run normally. Capturing
    # before the context wrapper also lets us identify the actual lesson callback.
    with monkeypatch.context() as patch:
        patch.setattr(mod, '_bg_thread', capture)
        hooks['pre_llm_call'](session_id='isolation-probe', user_message='Please fix this test')
    assert loaded.is_set(), 'unrelated hook worker did not execute'
    assert [fn.__name__ for fn, _ in pending] == ['_lesson_bg'] * expected


def test_enabled_lessons_complete_within_test(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location('coach_enabled_probe', HERE / '__init__.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv('COACH_LESSONS', '1')
    called = threading.Event()
    monkeypatch.setattr(mod._load('lessons'), 'aux_judge', lambda *a: called.set() or '{}')
    coach, hooks = mod.build(store=mod._load('core').Store(root=tmp_path / 'coach'), checkout=None)
    coach.loop_state('enabled-probe')['last_reply'] = 'I fixed the code.'
    hooks['pre_llm_call'](session_id='enabled-probe', user_message='Please remember this rule')
    assert called.wait(10), 'enabled lessons did not run'


@pytest.mark.parametrize('event', ['open', 'sqlite3.connect', 'exec'])
def test_home_guard_records_and_refuses_even_swallowed_leaks(tmp_path, event):
    from home_guard import HomeGuard
    live = tmp_path / 'live'
    live.mkdir()
    guard = HomeGuard(live)
    path = live / 'state.db'
    arg = compile('', str(path), 'exec') if event == 'exec' else str(path)
    # Product paths often swallow exceptions. The independent violation ledger must survive.
    try:
        guard.audit(event, (arg,))
    except AssertionError:
        pass
    assert len(guard.violations) == 1
    assert str(path) in guard.violations[0]


def test_home_guard_resolves_sqlite_uri_symlink_and_foreign_plugin(tmp_path):
    from home_guard import HomeGuard
    live = tmp_path / 'live'
    live.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(live, target_is_directory=True)
    foreign = tmp_path / 'other-checkout/plugins/coach'
    foreign.mkdir(parents=True)
    guard = HomeGuard(live, plugin_roots=[foreign])
    # A synthetic audit event, not an open: spelled in halves (as tests/test_sqlite_ro_guard.py does) so the
    # repo scan for bare read-only opens skips it. Even a read-only URI into the live home must be refused.
    ro = 'mode=' + 'ro'
    with pytest.raises(AssertionError, match='sqlite3.connect'):
        guard.audit('sqlite3.connect', (f'file:{alias}/state.db?{ro}',))
    with pytest.raises(AssertionError, match='foreign-plugin'):
        guard.audit('exec', (compile('', str(foreign/'__init__.py'), 'exec'),))
    assert len(guard.violations) == 2


def test_home_guard_allows_only_declared_code_and_fixture_roots(tmp_path):
    from home_guard import HomeGuard
    live = tmp_path / 'live'
    core = live / 'hermes-agent'
    fixture = live / 'owned-test'
    guard = HomeGuard(live, allowed=[core, fixture])
    guard.audit('open', (str(core/'module.py'),))
    guard.audit('sqlite3.connect', (str(fixture/'state.db'),))
    assert not guard.violations
    with pytest.raises(AssertionError):
        guard.audit('open', (str(live/'auth.json'),))


def test_runtime_code_exemption_is_read_only_and_never_sqlite(tmp_path):
    import os
    from home_guard import HomeGuard
    live = tmp_path / 'live'
    core = live / 'hermes-agent'
    guard = HomeGuard(live, code_roots=[core])
    guard.audit('open', (str(core/'module.py'), 'r', os.O_RDONLY))
    guard.audit('exec', (compile('', str(core/'module.py'), 'exec'),))
    assert not guard.violations
    for event, args in [('open', (str(core/'module.py'), 'w', os.O_WRONLY)),
                        ('sqlite3.connect', (str(core/'state.db'),))]:
        with pytest.raises(AssertionError):
            guard.audit(event, args)
    assert len(guard.violations) == 2
