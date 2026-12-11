"""scripts/test-all: one broken plugin is reported by name, never swallowed, and the exit code says so."""
import json
import os
import runpy
import shutil
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch
import tempfile

RUNNER = Path(__file__).resolve().parent.parent / "scripts" / "test-all"


def _old_python():
    """A python3 older than 3.11 (no tomllib), e.g. macOS's /usr/bin/python3, or None."""
    for cand in ("/usr/bin/python3",):
        try:
            if Path(cand).is_file() and subprocess.run(
                    [cand, "-c", "import sys; sys.exit(0 if sys.version_info < (3, 11) else 1)"],
                    capture_output=True, timeout=30).returncode == 0:
                return cand
        except (OSError, subprocess.SubprocessError):
            pass
    return None


OLD_PYTHON = _old_python()


def make_tree(root: Path, plugins: dict[str, str]) -> None:
    for name, body in plugins.items():
        d = root / "plugins" / name
        d.mkdir(parents=True)
        # Same basename in every plugin: a single-process run would collide on it.
        (d / "test_load.py").write_text(textwrap.dedent(body))


def run(root: Path, *args: str):
    env = {k: v for k, v in os.environ.items() if k != "HERMES_CORE_CHECKOUT"}
    env["HERMES_MODS_PYTHON"] = sys.executable
    return subprocess.run([sys.executable, str(RUNNER), "--root", str(root), "--hermes-core", "/nonexistent", *args],
                          capture_output=True, text=True, env=env, timeout=120)


class TestRunnersHarness(unittest.TestCase):
    def test_auth_download_cache_and_corruption_refusal(self):
        import hashlib
        import io
        ns = runpy.run_path(str(RUNNER))
        provision = ns['provision_runners_auth']
        # Transport-only bytes; never executed as auth. Whole runners tests
        # separately execute the real pinned implementation.
        data = b'auth download transport sentinel\n'
        with tempfile.TemporaryDirectory() as tmp, patch.dict(provision.__globals__,
                RUNNERS_SOURCE_SHA256=hashlib.sha256(data).hexdigest()):
            cache = Path(tmp)
            with patch('urllib.request.urlopen', return_value=io.BytesIO(data)) as fetch:
                path = provision(cache)
                self.assertIn(ns['RUNNERS_SOURCE_REVISION'], fetch.call_args.args[0])
                self.assertEqual(path.read_bytes(), data)
            with patch('urllib.request.urlopen', side_effect=AssertionError('cache miss')):
                self.assertEqual(provision(cache), path)
                path.write_bytes(b'corrupted')
                with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
                    provision(cache)
            path.unlink()
            with patch('urllib.request.urlopen', return_value=io.BytesIO(b'wrong download')):
                with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
                    provision(cache)
            self.assertFalse(path.exists())

    def test_real_cli_runners_override_excludes_poisoned_editable_core_and_keeps_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / 'poisoned-venv'
            subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(venv)], check=True)
            py = str(venv / 'bin/python')
            site = Path(subprocess.check_output([py, '-c',
                'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip())
            poison = root / 'foreign-core'
            poison.mkdir()
            (poison / 'hermes_constants.py').write_text('POISONED_CORE = True\n')
            (site / '__editable__.foreign_core.pth').write_text(str(poison) + '\n')
            # The premise observes this venv's editable .pth, not the enclosing
            # core-backed suite's PYTHONPATH. The actual runner below still gets
            # the deliberately contaminated environment and must scrub it.
            subprocess.run([py, '-I', '-c', 'import hermes_constants; assert hermes_constants.POISONED_CORE'], check=True)
            tests = root / 'plugins/runners/tests'
            tests.mkdir(parents=True)
            (tests / 'test_harness_probe.py').write_text(textwrap.dedent(f'''
                import hashlib, importlib.util, os, pathlib, sys, subprocess
                def test_lane_and_core_origin():
                    assert sys.version_info[:2] == {sys.version_info[:2]!r}
                    assert importlib.util.find_spec('hermes_constants') is None
                    assert not any('__editable__.foreign_core' in str(f) for f in sys.meta_path)
                    assert 'HERMES_CORE_SOURCE' not in os.environ
                    assert 'RUNNERS_CORE_ROOT' not in os.environ
                    source = pathlib.Path(os.environ['RUNNERS_CORE_WEB_SERVER'])
                    assert hashlib.sha256(source.read_bytes()).hexdigest() == {runpy.run_path(str(RUNNER))['RUNNERS_SOURCE_SHA256']!r}
                    assert not (source.parent / '__init__.py').exists()
                    subprocess.run([sys.executable, '-c', "import importlib.util; assert importlib.util.find_spec('hermes_constants') is None"], check=True)
            '''))
            env = dict(os.environ, HERMES_MODS_PYTHON=py, HERMES_CORE_SOURCE=str(poison),
                       RUNNERS_CORE_ROOT=str(poison), RUNNERS_CORE_WEB_SERVER=str(poison / 'absent.py'))
            result = subprocess.run([sys.executable, str(RUNNER), '--root', str(root), '--no-core',
                '--exact', '-k', 'plugins/runners', '-j', '1', '--json', str(root / 'result.json')], env=env,
                capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            results = json.loads((root / 'result.json').read_text())
            self.assertEqual(results['suites'][0]['passed'], 1)


class TestDependencyConstraints(unittest.TestCase):
    def test_all_dependency_entry_points_share_the_contract(self):
        ns = runpy.run_path(str(RUNNER))
        contract = ns['TEST_CONSTRAINTS']
        self.assertIn('opentelemetry-api>=1.44.0,<1.46.0', contract.read_text())
        override = ns['SUITE_OVERRIDES']['plugins/runners']
        cmd = override['cmd']
        self.assertEqual(cmd[cmd.index('--with-requirements') + 1], str(contract))
        self.assertEqual(cmd[cmd.index('--python') + 1], '{py}')
        self.assertTrue(override['no_core_path'])
        workflow = (RUNNER.parents[1] / '.github/workflows/runners.yml').read_text()
        self.assertIn(ns['RUNNERS_SOURCE_REVISION'], workflow)
        self.assertIn(ns['RUNNERS_SOURCE_SHA256'], workflow)
        self.assertIn('pip install -c scripts/test-constraints.txt', workflow)
        self.assertEqual(workflow.count("- 'scripts/test-constraints.txt'"), 2)

    def test_cached_site_repair_receipt_is_transactional_and_content_sensitive(self):
        from types import SimpleNamespace
        ns = runpy.run_path(str(RUNNER))
        ensure = ns['ensure_test_site']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            site = root / 'site'
            site.mkdir()
            for name in ('pytest', 'pytest_asyncio', 'xdist', 'yaml', 'ruamel', 'fastapi',
                         'httpx', 'psutil', 'cryptography', 'PIL', 'jsonschema', 'anthropic'):
                (site / name).mkdir()
            (site / 'pytest_timeout.py').touch()
            contract = root / 'constraints.txt'
            contract.write_text('opentelemetry-api>=1.44.0,<1.46.0\n')
            dist = SimpleNamespace(version='test-version', metadata={'Name': 'anthropic'})
            with patch.dict(ensure.__globals__, {
                'test_site': lambda py: site,
                'anthropic_version': lambda core: 'test-version',
                'core_runtime_deps': lambda py, core: ([], []),
                'distributions': lambda **kwargs: [dist],
                'TEST_CONSTRAINTS': contract,
            }), patch('subprocess.run') as install:
                receipt = site / ns['TEST_CONSTRAINTS_STAMP']
                ensure(sys.executable, uv='uv')
                args = install.call_args.args[0]
                self.assertEqual(args[args.index('--constraint') + 1], str(contract))
                self.assertTrue(install.call_args.kwargs['check'])
                self.assertEqual(receipt.read_text(), contract.read_text())
                install.reset_mock()
                ensure(sys.executable, uv='uv')
                install.assert_not_called()
                previous = receipt.read_text()
                contract.write_text(previous + '# changed contract\n')
                install.side_effect = subprocess.CalledProcessError(1, 'uv')
                with self.assertRaises(subprocess.CalledProcessError):
                    ensure(sys.executable, uv='uv')
                self.assertEqual(receipt.read_text(), previous)
                install.side_effect = None
                ensure(sys.executable, uv='uv')
                self.assertEqual(receipt.read_text(), contract.read_text())
                install.reset_mock()
                ensure(sys.executable, uv='uv')
                install.assert_not_called()


class TestAll(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    @unittest.skipUnless(OLD_PYTHON, "needs a python3 older than 3.11 on this host (macOS /usr/bin/python3)")
    def test_driver_started_by_an_old_python3_reruns_itself_under_a_newer_one(self):
        # `scripts/test-all` runs under `#!/usr/bin/env python3`; on macOS that is often 3.9, which has
        # no tomllib, so the driver died on import before running any suite.
        make_tree(self.root, {"alpha": "def test_ok():\n    pass\n"})
        env = {k: v for k, v in os.environ.items() if k not in ("HERMES_CORE_CHECKOUT", "HERMES_TEST_ALL_REEXEC")}
        env["HERMES_MODS_PYTHON"] = sys.executable
        r = subprocess.run([str(OLD_PYTHON), str(RUNNER), "--root", str(self.root), "--hermes-core", "/nonexistent", "--list"],
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("plugins/alpha", r.stdout.split())

    @unittest.skipUnless(OLD_PYTHON, "needs a python3 older than 3.11 on this host (macOS /usr/bin/python3)")
    def test_driver_with_no_newer_python_says_so_instead_of_a_traceback(self):
        env = {k: v for k, v in os.environ.items() if k != "HERMES_CORE_CHECKOUT"}
        env["HERMES_TEST_ALL_REEXEC"] = "1"  # as if the re-run already happened and found nothing newer
        r = subprocess.run([str(OLD_PYTHON), str(RUNNER), "--list"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Python >= 3.11", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    @unittest.skipUnless(os.name == "posix", "POSIX shell fake for uv")
    def test_the_uv_a_run_found_is_on_path_for_its_suites(self):
        # [2026-11-21] each suite runs with an isolated HOME; over ssh PATH lacks ~/.local/bin; the nested test-all
        # of the push-gate tests found no uv and the whole tests suite failed in the hub gate.
        ns = runpy.run_path(str(RUNNER), run_name="test_all_uv_path")
        bindir = self.root / "home" / ".local" / "bin"
        bindir.mkdir(parents=True)
        fake = bindir / "uv"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"PATH": "/nonexistent"}):
            with patch("pathlib.Path.home", return_value=self.root / "home"):
                uv = ns["find_uv"]()
            self.assertEqual(uv, str(fake))
            ns["put_uv_on_path"](uv)
            self.assertEqual(shutil.which("uv"), str(fake), "a suite with another HOME finds it on PATH")
            before = os.environ["PATH"]
            ns["put_uv_on_path"](uv)
            self.assertEqual(os.environ["PATH"], before, "not added twice")
        with patch.dict(os.environ, {"PATH": f"{bindir.parent}{os.pathsep}/nonexistent"}):
            ns["put_uv_on_path"](str(fake))
            self.assertTrue(os.environ["PATH"].startswith(f"{bindir.parent}{os.pathsep}"), "appended: shadows nothing")
        # main() exports it: a suite run with PATH lacking uv finds the one main found.
        import contextlib
        import io
        runner = runpy.run_path(str(RUNNER))
        probe = f"import shutil, sys\nif shutil.which('uv') != {str(fake)!r}: sys.exit(1)\nprint('1 passed')"
        suites = [dict(name="probe", cmd=[sys.executable, "-c", probe])]
        with patch.dict(os.environ, {"PATH": "/nonexistent"}), \
                patch("pathlib.Path.home", return_value=self.root / "home"), \
                patch.dict(runner["main"].__globals__, {
                    "discover": lambda *args, **kwargs: suites,
                    "select_python": lambda core: (sys.executable, False),
                    "ensure_test_site": lambda *args: self.root,
                }), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(runner["main"](["--root", str(self.root)]), 0, out.getvalue())

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "set_blocking"), "POSIX pipes")
    def test_a_non_blocking_stdout_pipe_does_not_crash_a_long_report(self):
        # [2026-11-21] over ssh the gate's stdout pipe was O_NONBLOCK; the skip summary hit BlockingIOError after
        # every suite passed and the push was refused.
        import fcntl
        import threading
        import time
        for i in range(1200):
            d = self.root / "plugins" / f"p{i:04d}-{'x' * 70}"
            d.mkdir(parents=True)
            (d / "test_ok.py").write_text("def test_ok():\n    pass\n")
        rfd, wfd = os.pipe()
        fcntl.fcntl(wfd, fcntl.F_SETFL, fcntl.fcntl(wfd, fcntl.F_GETFL) | os.O_NONBLOCK)
        env = {k: v for k, v in os.environ.items() if k != "HERMES_CORE_CHECKOUT"}
        env["HERMES_MODS_PYTHON"] = sys.executable
        p = subprocess.Popen([sys.executable, str(RUNNER), "--root", str(self.root), "--hermes-core", "/nonexistent",
                              "--list"], stdout=wfd, stderr=subprocess.PIPE, env=env)
        os.close(wfd)
        time.sleep(1.0)  # a slow reader: the >64 KiB listing fills the pipe before anyone drains it
        chunks = []
        drain = threading.Thread(target=lambda: chunks.extend(iter(lambda: os.read(rfd, 65536), b"")))
        drain.start()
        _, err = p.communicate(timeout=120)
        drain.join(30)
        os.close(rfd)
        self.assertEqual(p.returncode, 0, err.decode())
        self.assertNotIn(b"BlockingIOError", err)
        self.assertEqual(b"".join(chunks).count(b"plugins/p"), 1200)

    def test_empty_core_venv_falls_through_to_production(self):
        core = self.root / 'core'
        import venv
        venv.EnvBuilder(with_pip=False).create(core / '.venv')
        runner = runpy.run_path(str(RUNNER))
        select = runner['select_python']
        with patch.dict(os.environ, {'HERMES_MODS_PYTHON': ''}), \
                patch.dict(select.__globals__, production_python=lambda c: '/production/python'):
            self.assertEqual(select(core), ('/production/python', False))

    def test_no_core_excludes_inherited_checkout_and_editable_install(self):
        make_tree(self.root, {'example': '''
            import importlib.util, os, subprocess, sys
            from pathlib import Path
            def test_isolated():
                assert importlib.util.find_spec('hermes_bootstrap') is None
                subprocess.run([sys.executable, '-c', "import importlib.util; assert importlib.util.find_spec('hermes_bootstrap') is None"], check=True)
                assert 'HERMES_CORE_CHECKOUT' not in os.environ
                assert 'HERMES_CORE_SOURCE' not in os.environ
                assert not (Path.home() / '.hermes/hermes-agent').exists()
        '''})
        with patch.dict(os.environ, HERMES_CORE_SOURCE='/inherited/core'):
            result = run(self.root, '--no-core', '--exact', '-k', 'plugins/example')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('core=None', result.stdout)

    def test_show_output_override_retains_full_output_even_on_success(self):
        runner = runpy.run_path(str(RUNNER))
        probe = 'for i in range(50): print(f"line-{i}"); print("1 passed in 0.01s")'
        suite = dict(name='plugins/verbose', show_output=True, cmd=[sys.executable, '-c', probe])
        res = runner['run_suite'](suite, sys.executable, None, 10, self.root, self.root / 'test-site')
        self.assertEqual(res['status'], 'PASS', res)
        self.assertIn('line-0', res['tail'])
        self.assertIn('line-49', res['tail'])

    def test_same_named_test_modules_do_not_collide_and_all_pass(self):
        make_tree(self.root, {"a": "def test_a():\n    assert True\n", "b": "def test_b():\n    assert True\n"})
        r = run(self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("2 PASS", r.stdout)

    def test_collection_error_in_one_plugin_is_reported_by_name_and_fails_the_run(self):
        make_tree(self.root, {"good": "def test_ok():\n    assert True\n",
                              "broken": "import module_that_does_not_exist\n\ndef test_x():\n    pass\n"})
        r = run(self.root)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"FAIL\s+plugins/broken")
        self.assertRegex(r.stdout, r"PASS\s+plugins/good")
        self.assertIn("module_that_does_not_exist", r.stdout)
        self.assertIn("FAILED: plugins/broken", r.stdout)

    def test_process_that_dies_during_collection_is_labelled_silent_exit_not_swallowed(self):
        # The real incident: a test module re-exec'd/exited the interpreter at import, so pytest
        # printed nothing and exited 1.
        make_tree(self.root, {"dies": "import os\nos._exit(1)\n", "good": "def test_ok():\n    pass\n"})
        r = run(self.root)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"SILENT-EXIT\s+plugins/dies")
        self.assertIn("exit 1 with no pytest summary", r.stdout)

    def test_error_after_a_green_summary_fails_the_suite(self):
        # The real incident: TemporaryDirectory's weakref finalizer hit OSError 39 at interpreter exit, after
        # "2475 passed"; pytest's exit status stayed 0 and the run reported PASS -- OK.
        make_tree(self.root, {"finalizer": """
            import weakref
            class Home: pass
            _home = Home()
            def _cleanup():
                raise OSError(39, 'Directory not empty')
            weakref.finalize(_home, _cleanup)
            def test_ok():
                pass
        """, "good": "def test_ok():\n    pass\n"})
        out = self.root / "r.json"
        r = run(self.root, "--json", str(out))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"FAIL\s+plugins/finalizer")
        self.assertRegex(r.stdout, r"PASS\s+plugins/good")
        self.assertIn("exit 0 but errors after the final summary", r.stdout)
        rows = {s["name"]: s for s in json.loads(out.read_text())["suites"]}
        self.assertEqual((rows["plugins/finalizer"]["rc"], rows["plugins/finalizer"]["passed"]), (0, 1))
        self.assertIn("Directory not empty", rows["plugins/finalizer"]["tail"])
        runner = runpy.run_path(str(RUNNER))
        # Tracebacks a failing test captured print BEFORE the summary and are not interpreter-exit errors.
        self.assertEqual(runner["post_summary_errors"]("Traceback (most recent call last):\n1 passed in 0.1s\n"), [])
        self.assertEqual(runner["post_summary_errors"]("no summary\nTraceback (most recent call last):\n"), [])
        self.assertEqual(runner["post_summary_errors"]("Ran 1 test in 0.0s\nOK\nException ignored in: <x>\n"),
                         ["Exception ignored in: <x>"])

    def test_output_dir_retains_early_failure_bytes_and_failure_error_ids(self):
        import hashlib
        make_tree(self.root, {
            'broken': '''
                import atexit
                import pytest
                def late_output():
                    for i in range(80): print('late-output-' + str(i))
                atexit.register(late_output)
                def test_early_failure():
                    assert False, 'EARLY_FAILURE_MARKER'
                @pytest.fixture
                def broken_fixture():
                    raise RuntimeError('SETUP_ERROR_MARKER')
                def test_setup_error(broken_fixture): pass
            ''',
            'good': 'def test_ok(): pass\n',
        })
        output = self.root / 'logs'
        receipt = self.root / 'results.json'
        r = run(self.root, '--no-core', '--output-dir', str(output), '--json', str(receipt))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        rows = {s['name']: s for s in json.loads(receipt.read_text())['suites']}
        for name, rc in [('plugins/broken', 1), ('plugins/good', 0)]:
            row = rows[name]
            path = Path(row['log_path'])
            self.assertEqual(path.parent, output.resolve())
            raw = path.read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), row['log_sha256'])
            self.assertEqual(row['rc'], rc)
        row = rows['plugins/broken']
        raw = Path(row['log_path']).read_bytes()
        self.assertIn(b'EARLY_FAILURE_MARKER', raw)
        self.assertIn(b'FAILED plugins/broken/test_load.py::test_early_failure', raw)
        self.assertIn(b'ERROR plugins/broken/test_load.py::test_setup_error', raw)
        self.assertNotIn('EARLY_FAILURE_MARKER', row['tail'])
        self.assertEqual(len(row['tail'].splitlines()), 40)
        self.assertNotIn('EARLY_FAILURE_MARKER', r.stdout)
        # Each invocation keeps its own logs even when reusing the directory.
        again = run(self.root, '--no-core', '--output-dir', str(output), '--json', str(receipt))
        self.assertEqual(again.returncode, 1, again.stdout + again.stderr)
        self.assertEqual(len(list(output.glob('*.log'))), 4)

    def test_failed_test_ids_survive_a_skip_flood_that_hides_them_from_the_tail(self):
        # plugins/coach in CI: 3 failed, 4560 skipped -> the 40-line tail was all SKIPPED rows.
        make_tree(self.root, {
            'flood': '''
                import pytest
                @pytest.mark.parametrize('n', range(120))
                def test_skipped(n):
                    pytest.skip('needs Hermes core %d' % n)
                def test_real_failure():
                    assert False, 'SECRET_MESSAGE_MARKER'
                @pytest.fixture
                def broken_fixture():
                    raise RuntimeError('boom')
                def test_setup_error(broken_fixture): pass
                def test_ok(): pass
            ''',
        })
        output = self.root / 'logs'
        receipt = self.root / 'results.json'
        r = run(self.root, '--no-core', '--output-dir', str(output), '--json', str(receipt))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        row = json.loads(receipt.read_text())['suites'][0]
        self.assertEqual(row['failed_ids'], ['FAILED plugins/flood/test_load.py::test_real_failure',
                                             'ERROR plugins/flood/test_load.py::test_setup_error'])
        self.assertNotIn('FAILED plugins/flood', row['tail'])  # really hidden from the bounded tail
        self.assertIn('failed/error tests in plugins/flood (2):', r.stdout)
        self.assertIn('FAILED plugins/flood/test_load.py::test_real_failure', r.stdout)
        self.assertIn('ERROR plugins/flood/test_load.py::test_setup_error', r.stdout)
        self.assertIn('full log: ' + row['log_path'], r.stdout)
        self.assertNotIn('SECRET_MESSAGE_MARKER', r.stdout)  # ids only; messages stay in the retained log
        self.assertIn(b'SECRET_MESSAGE_MARKER', Path(row['log_path']).read_bytes())

    def test_failed_ids_read_only_the_last_short_summary_block(self):
        runner = runpy.run_path(str(RUNNER))
        out = ('FAILED fake/nested.py::captured_output - x\n'
               '=== short test summary info ===\n'
               'FAILED a/b.py::T::t[1] - AssertionError: m\n'
               'ERROR c/d.py::e\n'
               'SKIPPED [1] f.py:1: why\n'
               '=== 1 failed in 1s ===\n')
        self.assertEqual(runner['failed_ids'](out), ['FAILED a/b.py::T::t[1]', 'ERROR c/d.py::e'])
        self.assertEqual(runner['failed_ids']('FAILED x.py::t - m\n3 passed in 1s\n'), [])
        many = '=== short test summary info ===\n' + ''.join(f'FAILED t.py::t{i}\n' for i in range(300))
        self.assertEqual(len(runner['failed_ids'](many)), runner['FAILED_ID_CAP'])

    def test_output_dir_retains_timeout_partial_bytes(self):
        import hashlib
        make_tree(self.root, {'hang': '''
            import os, time
            os.write(1, b'partial-stdout-\\xff\\r\\n')
            os.write(2, b'partial-stderr\\n')
            time.sleep(60)
        '''})
        receipt = self.root / 'timeout.json'
        with patch.dict(os.environ, PYTEST_ADDOPTS='-s'):
            r = run(self.root, '--no-core', '--timeout', '3', '--output-dir', str(self.root / 'logs'),
                    '--json', str(receipt))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        row = json.loads(receipt.read_text())['suites'][0]
        self.assertEqual(row['status'], 'TIMEOUT')
        self.assertIsNone(row['rc'])
        raw = Path(row['log_path']).read_bytes()
        self.assertIn(b'partial-stdout-\xff\r\npartial-stderr\n', raw)
        self.assertEqual(row['log_sha256'], hashlib.sha256(raw).hexdigest())

    def test_without_output_dir_keeps_receipt_shape_and_return_codes(self):
        make_tree(self.root, {'good': 'def test_ok(): pass\n',
                              'bad': 'def test_bad(): assert False\n'})
        receipt = self.root / 'results.json'
        for name, expected in [('good', 0), ('bad', 1)]:
            r = run(self.root, '--no-core', '--exact', '-k', 'plugins/' + name,
                    '--json', str(receipt))
            self.assertEqual(r.returncode, expected, r.stdout + r.stderr)
            row = json.loads(receipt.read_text())['suites'][0]
            self.assertNotIn('log_path', row)
            self.assertNotIn('log_sha256', row)
            self.assertLessEqual(len(row['tail'].splitlines()), 40)
        self.assertFalse((self.root / 'logs').exists())

    def test_retained_log_names_cannot_escape_or_collide_for_suite_names(self):
        runner = runpy.run_path(str(RUNNER))
        import hashlib
        output = self.root / 'logs'
        output.mkdir()
        paths = []
        for name in ['../../outside', 'plugins/a:b', 'plugins/a?b']:
            row = runner['run_suite']({'name': name, 'cmd': [sys.executable, '-c',
                                      "import os; os.write(1, b'1 passed\\n')"]},
                                      sys.executable, None, 3, self.root, self.root,
                                      output_dir=output)
            self.assertEqual(row['status'], 'PASS')
            path = Path(row['log_path'])
            self.assertEqual(path.parent, output.resolve())
            self.assertEqual(row['log_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            paths.append(path)
        self.assertEqual(len(set(paths)), 3)

    def test_retained_log_names_replace_every_unsafe_character_not_only_slash(self):
        # Pins the whole [^a-zA-Z0-9_-] class: replacing only '/' would leave spaces, ':', '..', '*',
        # newlines and non-ASCII in the --output-dir filename.
        runner = runpy.run_path(str(RUNNER))
        output = self.root / 'logs'
        output.mkdir()
        for name, slug in [('plugins/a b:..*', 'plugins_a_b____'),
                           ('plugins/x\ny\u00e9', 'plugins_x_y_')]:
            row = runner['run_suite']({'name': name, 'cmd': [sys.executable, '-c',
                                      "import os; os.write(1, b'1 passed\\n')"]},
                                      sys.executable, None, 3, self.root, self.root,
                                      output_dir=output)
            self.assertEqual(row['status'], 'PASS')
            path = Path(row['log_path'])
            self.assertEqual(path.parent, output.resolve())
            self.assertTrue(path.resolve().is_relative_to(output.resolve()))
            self.assertRegex(path.name, r'\A[A-Za-z0-9_-]+-.*\.log\Z')
            self.assertRegex(path.name, r'\A[A-Za-z0-9_-]+\.log\Z')
            self.assertTrue(path.name.startswith(slug + '-'), path.name)

    def test_hanging_suite_times_out_and_is_reported(self):
        make_tree(self.root, {"hang": "import time\ntime.sleep(60)\n"})
        r = run(self.root, "--timeout", "3")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"TIMEOUT\s+plugins/hang")

    def test_fleet_scheduling_is_left_to_its_runner(self):
        # tests/fleet_scheduling runs only through scripts/run-fleet-scheduling; its conftest fails a plain
        # collection, so the `tests` suite collecting it turned main red (55a56506, 12ef7807).
        fleet = self.root / "tests" / "fleet_scheduling"
        fleet.mkdir(parents=True)
        (fleet / "test_fleet.py").write_text("def test_fleet():\n    raise SystemExit('runner only')\n")
        (self.root / "tests" / "test_top.py").write_text("def test_top():\n    pass\n")
        runner = runpy.run_path(str(RUNNER))
        suite = next(s for s in runner['discover'](self.root, None, False) if s['name'] == 'tests')
        self.assertEqual(suite['targets'], [str(self.root / "tests" / "test_top.py")])
        self.assertIn("--ignore=" + str(fleet), suite['args'])

    def test_repo_guards_run_in_every_plugin_scoped_run(self):
        """A -k run (what a worker runs before pushing one plugin) must still run the repo-wide guards: the
        coach's bare mode=ro open shipped because `-k coach` never ran tests/test_sqlite_ro_guard.py."""
        make_tree(self.root, {"coach": "def test_coach():\n    pass\n"})
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_sqlite_ro_guard.py").write_text("def test_guard():\n    raise SystemExit('guard ran')\n")
        (tests / "test_top.py").write_text("def test_top():\n    pass\n")
        runner = runpy.run_path(str(RUNNER))
        names = {s['name']: s for s in runner['discover'](self.root, None, False)}
        self.assertEqual(names['repo-guards']['targets'], [str(tests / 'test_sqlite_ro_guard.py')])
        self.assertNotIn(str(tests / 'test_sqlite_ro_guard.py'), names['tests']['targets'])
        listed = run(self.root, '-k', 'coach', '--list')
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertEqual(listed.stdout.split(), ['plugins/coach', 'repo-guards'])
        r = run(self.root, '-k', 'coach')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('repo-guards', r.stdout)
        self.assertEqual(run(self.root, '-k', 'no-such-suite', '--list').stdout.split(), [])

    def test_file_chunks_partition_exhaustively_and_merge_into_one_suite_row(self):
        plugin = self.root / 'plugins' / 'session-panel' / 'tests'
        plugin.mkdir(parents=True)
        for i in range(10):
            (plugin / f'test_part_{i}.py').write_text('def test_ok(): pass\n')
        report = self.root / 'chunks.json'
        logs = self.root / 'chunk-logs'
        r = run(self.root, '--exact', '-k', 'plugins/session-panel', '-j', '4',
                '--json', str(report), '--output-dir', str(logs))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = json.loads(report.read_text())['suites']
        self.assertEqual([row['name'] for row in rows], ['plugins/session-panel'])
        self.assertEqual((rows[0]['status'], rows[0]['passed'], rows[0]['failed']), ('PASS', 10, 0))
        self.assertTrue(Path(rows[0]['log_path']).is_file())
        self.assertEqual(len(list(logs.glob('*.log'))), 1)
        # Failure in one chunk fails the merged suite and surfaces failed_ids
        (plugin / 'test_part_7.py').write_text("def test_boom(): assert False, 'chunk boom'\n")
        red = run(self.root, '--exact', '-k', 'plugins/session-panel', '-j', '4', '--json', str(report))
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        red_row = json.loads(report.read_text())['suites'][0]
        self.assertEqual((red_row['name'], red_row['status'], red_row['passed'], red_row['failed']),
                         ('plugins/session-panel', 'FAIL', 9, 1))
        self.assertTrue(any('test_boom' in fid for fid in red_row['failed_ids']), red_row)

    def test_inbox_chunks_preserve_files_skips_and_failure_aggregation(self):
        plugin = self.root / 'plugins' / 'inbox' / 'tests'
        plugin.mkdir(parents=True)
        (plugin / 'test_skip.py').write_text('import pytest\n\ndef test_s():\n    pytest.skip(\"needs core\")\n')
        for i in range(7):
            (plugin / f'test_part_{i}.py').write_text('def test_ok(): pass\n')
        runner = runpy.run_path(str(RUNNER))
        suites = [s for s in runner['discover'](self.root, None, False) if s['name'] == 'plugins/inbox']
        chunks = runner['expand_file_chunks'](suites, 4)
        self.assertEqual(len(chunks), 4)
        self.assertEqual(sorted(t for c in chunks for t in c['targets']), sorted(suites[0]['targets']))
        self.assertEqual({c['_chunk_parent'] for c in chunks}, {'plugins/inbox'})
        report = self.root / 'inbox.json'
        r = run(self.root, '--exact', '-k', 'plugins/inbox', '-j', '4', '--json', str(report))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = json.loads(report.read_text())['suites']
        self.assertEqual([x['name'] for x in rows], ['plugins/inbox'])
        self.assertEqual((rows[0]['status'], rows[0]['passed'], rows[0]['skipped']), ('PASS', 7, 1))
        (plugin / 'test_part_3.py').write_text('def test_boom(): assert False\n')
        red = run(self.root, '--exact', '-k', 'plugins/inbox', '-j', '4', '--json', str(report))
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        row = json.loads(report.read_text())['suites'][0]
        self.assertEqual((row['status'], row['passed'], row['failed'], row['skipped']), ('FAIL', 6, 1, 1))

    def test_concurrent_suites_isolate_hermes_home_and_tmpdir(self):
        out_a, out_b = self.root / 'a.json', self.root / 'b.json'
        make_tree(self.root, {
            'alpha': f'''
                import json, os
                from pathlib import Path
                def test_env():
                    Path({str(out_a)!r}).write_text(json.dumps([os.environ.get("HERMES_HOME"), os.environ.get("TMPDIR")]))
            ''',
            'beta': f'''
                import json, os
                from pathlib import Path
                def test_env():
                    Path({str(out_b)!r}).write_text(json.dumps([os.environ.get("HERMES_HOME"), os.environ.get("TMPDIR")]))
            ''',
        })
        shared = self.root / 'shared-short'
        shared.mkdir()
        with patch.dict(os.environ, {'HERMES_HOME': str(shared), 'TMPDIR': str(shared)}):
            r = run(self.root, '--exact', '-k', 'plugins/alpha', '-k', 'plugins/beta', '-j', '2')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ha, ta = json.loads(out_a.read_text())
        hb, tb = json.loads(out_b.read_text())
        self.assertNotEqual(ha, hb)
        self.assertNotEqual(ta, tb)
        self.assertEqual(Path(ha).parent, shared)
        self.assertEqual(Path(ta).parent, shared)
        self.assertLessEqual(len(Path(ta).name), 8)

    def test_exact_selects_whole_suite_names_without_adding_repo_guards(self):
        """plugin-suites.yml runs `--exact -k <suite>` per selected suite: `-k plugins/coach` must not also run
        plugins/coach-extra, and repo-guards (run by repo-guards.yml) is not added."""
        make_tree(self.root, {"coach": "def test_coach():\n    pass\n", "coach-extra": "def test_x():\n    pass\n"})
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_sqlite_ro_guard.py").write_text("def test_guard():\n    pass\n")
        listed = run(self.root, '--exact', '-k', 'plugins/coach', '--list')
        self.assertEqual(listed.stdout.split(), ['plugins/coach'], listed.stderr)
        both = run(self.root, '--exact', '-k', 'plugins/coach', '-k', 'repo-guards', '--list')
        self.assertEqual(both.stdout.split(), ['repo-guards', 'plugins/coach'], both.stderr)
        bad = run(self.root, '--exact', '-k', 'coach', '--list')
        self.assertEqual(bad.returncode, 2)
        self.assertIn('no such suite(s): coach', bad.stderr)

    def test_json_reports_per_suite_counts_for_pytest_and_unittest(self):
        make_tree(self.root, {
            "mixed": textwrap.dedent("""
                import pytest
                def test_a(): pass
                def test_b(): pass
                def test_c(): assert False
                @pytest.mark.skip(reason="needs core")
                def test_d(): pass
                @pytest.fixture
                def boom(): raise RuntimeError("x")
                def test_e(boom): pass
            """),
            "green": "def test_ok():\n    pass\n"})
        out = self.root / "r.json"
        r = run(self.root, '--exact', '-k', 'plugins/mixed', '-k', 'plugins/green', '--json', str(out))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        data = json.loads(out.read_text())
        rows = {s['name']: s for s in data['suites']}
        self.assertEqual(set(rows), {'plugins/mixed', 'plugins/green'})
        self.assertEqual({k: rows['plugins/mixed'][k] for k in ('status', 'passed', 'failed', 'errors', 'skipped')},
                         {'status': 'FAIL', 'passed': 2, 'failed': 1, 'errors': 1, 'skipped': 1})
        self.assertEqual((rows['plugins/green']['status'], rows['plugins/green']['passed']), ('PASS', 1))
        self.assertRegex(data['python'], r'^3\.\d+')
        runner = runpy.run_path(str(RUNNER))
        self.assertEqual(runner['counts']("Ran 7 tests in 0.010s\n\nFAILED (failures=1, errors=2, skipped=3)\n"),
                         {'passed': 1, 'failed': 1, 'errors': 2, 'skipped': 3})
        # pytest then unittest in one suite (fast-rate-limit-fallback): both count; a nested summary inside a
        # failure's captured output (before the final line) does not.
        self.assertEqual(runner['counts']("99 passed in 1s\n=== 4 passed, 1 skipped in 2.10s ===\n"
                                          "Ran 3 tests in 0.1s\nOK (skipped=1)\n"),
                         {'passed': 6, 'failed': 0, 'errors': 0, 'skipped': 2})
        self.assertEqual(runner['counts']("no summary"), {'passed': 0, 'failed': 0, 'errors': 0, 'skipped': 0})
        # pytest's subtests plugin adds a two-word "N subtests passed" item; coach's summary has one, and it
        # used to drop the whole line (plugin-suites CI reported coach as 0 passed / 0 skipped).
        self.assertEqual(runner['counts']("1268 passed, 943 skipped, 1 warning, 9 subtests passed in 170.92s (0:02:50)\n"),
                         {'passed': 1268, 'failed': 0, 'errors': 0, 'skipped': 943})
        self.assertEqual(runner['counts']("=== 1 failed, 5 passed, 2 subtests failed, 3 subtests passed in 1.0s ===\n"),
                         {'passed': 5, 'failed': 1, 'errors': 0, 'skipped': 0})

    def test_skips_in_a_passing_suite_are_listed_with_their_reasons(self):
        # A skip counts as a pass, so a missing CI tool used to hide behind a bare "skipped" count.
        make_tree(self.root, {"tooly": """
            import unittest
            class T(unittest.TestCase):
                def test_ran(self): pass
                def test_needs_tool(self): self.skipTest('real tests require sometool')
        """})
        out = self.root / "r.json"
        r = run(self.root, '--exact', '-k', 'plugins/tooly', '--json', str(out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"skipped tests in plugins/tooly \(1\):\n  SKIPPED \[1\] \S*test_load\.py:\d+: "
                                   r"real tests require sometool")
        row = json.loads(out.read_text())['suites'][0]
        self.assertEqual((row['status'], row['passed'], row['skipped']), ('PASS', 1, 1))
        self.assertEqual(len(row['skip_reasons']), 1)

    def test_live_checkout_guard_names_its_real_publication_tests_on_success(self):
        d = self.root / "plugins" / "live-checkout-guard"
        d.mkdir(parents=True)
        (d / "tests_skill_publish.py").write_text("def test_end_to_end():\n    pass\n")
        (d / "tests_other.py").write_text("def test_unrelated():\n    pass\n")
        r = run(self.root, '--exact', '-k', 'plugins/live-checkout-guard')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        echoed = r.stdout.split("=== plugins/live-checkout-guard: required tests ===\n", 1)[1]
        self.assertRegex(echoed, r"^\S*tests_skill_publish\.py::test_end_to_end PASSED")
        self.assertNotIn("test_unrelated", r.stdout)

    def test_suite_needing_core_is_skipped_with_reason_without_one(self):
        (self.root / "plugins" / "needs-core").mkdir(parents=True)
        (self.root / "plugins" / "needs-core" / "test_x.py").write_text("def test_x():\n    pass\n")
        runner = runpy.run_path(str(RUNNER))
        with patch.dict(runner['SUITE_OVERRIDES'], {'plugins/needs-core': {'needs_core': True}}):
            nc = next(s for s in runner['discover'](self.root, None, False) if s['name'] == 'plugins/needs-core')
            self.assertIn('needs a core checkout', nc['skip'])
            with_core = next(s for s in runner['discover'](self.root, self.root, True)
                             if s['name'] == 'plugins/needs-core')
            self.assertNotIn('skip', with_core)

    def test_skill_script_tests_are_one_suite_per_skill_and_a_red_one_fails_the_run(self):
        """skills/**/scripts/test_*.py were never run: a red hermes-coach askgate test sat on main unnoticed."""
        coach = self.root / 'skills' / 'productivity' / 'hermes-coach'
        (coach / 'scripts').mkdir(parents=True)
        (coach / 'SKILL.md').write_text('---\nname: hermes-coach\n---\n')
        # stdlib unittest module importing its sibling, as the real skill scripts do
        (coach / 'scripts' / 'mod.py').write_text('X = 1\n')
        (coach / 'scripts' / 'test_mod.py').write_text(textwrap.dedent("""
            import sys, unittest
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import mod
            class T(unittest.TestCase):
                def test_x(self):
                    self.assertEqual(mod.X, 1)
        """))
        other = self.root / 'skills' / 'devops' / 'other'
        (other / 'tests').mkdir(parents=True)
        (other / 'SKILL.md').write_text('---\nname: other\n---\n')
        (other / 'tests' / 'test_mod.py').write_text('def test_ok():\n    pass\n')  # same basename
        (self.root / 'skills' / 'devops' / 'no-tests').mkdir()
        (self.root / 'skills' / 'devops' / 'no-tests' / 'SKILL.md').write_text('x')
        listed = run(self.root, '--list')
        self.assertEqual(listed.stdout.split(), ['skills/devops/other', 'skills/productivity/hermes-coach'])
        self.assertEqual(run(self.root, '-k', 'hermes-coach', '--list').stdout.split(),
                         ['skills/productivity/hermes-coach'])
        ok = run(self.root)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('2 PASS', ok.stdout)
        (coach / 'scripts' / 'mod.py').write_text('X = 2\n')
        red = run(self.root, '-k', 'hermes-coach')
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        self.assertIn('FAILED: skills/productivity/hermes-coach', red.stdout)

    def test_python_selection_order_with_fake_paths(self):
        runner = runpy.run_path(str(RUNNER))
        core = self.root / 'core'
        venv = core / '.venv/bin/python'
        production = self.root / 'Applications/Hermes Python.app/Contents/MacOS/python3.14'
        override = self.root / 'override-python'
        for p in (venv, production, override):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        with patch('pathlib.Path.home', return_value=self.root), patch('sys.platform', 'darwin'), \
                patch.dict(runner['select_python'].__globals__, core_python_usable=lambda c, p: True), \
                patch.dict(os.environ, {'HERMES_MODS_PYTHON': str(override)}):
            self.assertEqual(runner['select_python'](core), (str(override), False))
            override.unlink()  # a missing override is not a candidate
            self.assertEqual(runner['select_python'](core), (str(venv), False))
            os.environ.pop('HERMES_MODS_PYTHON')
            venv.unlink()
            self.assertEqual(runner['select_python'](core), (str(production), False))
            production.unlink()
            self.assertEqual(runner['select_python'](core), (sys.executable, True))

    def test_linux_uses_gateway_launcher_resolution(self):
        runner = runpy.run_path(str(RUNNER))
        core = self.root / 'core'
        launcher = core / '.hermes/bin/hermes'
        launcher.parent.mkdir(parents=True)
        launcher.touch()
        production = self.root / 'managed-python'
        production.touch()
        import json
        with patch('sys.platform', 'linux'), patch.dict(os.environ, {'HERMES_MODS_PYTHON': ''}), \
                patch('subprocess.check_output', return_value=json.dumps([str(production), '-I'])) as command:
            # No committed venv answer (the probe output is not a path): keep the launcher's interpreter.
            self.assertEqual(runner['select_python'](core), (str(production), False))
            self.assertEqual(command.call_args_list[0].args[0], [str(launcher), '--print-runtime-command'])
        with patch('sys.platform', 'linux'), patch('subprocess.check_output', return_value='invalid json'):
            self.assertIsNone(runner['production_python'](core))

    def test_linux_store_python_selects_committed_venv(self):
        # Regression: the launcher execs PM's bare store Python, whose packages live in the venv
        # committed under the real home. Suites isolate HOME, so running them on the store Python
        # makes core bootstrap exit ("no dependency environment is committed"). Select the venv.
        runner = runpy.run_path(str(RUNNER))
        core = self.root / 'core'
        launcher = core / '.hermes/bin/hermes'
        launcher.parent.mkdir(parents=True)
        launcher.touch()
        store = self.root / 'tools/python-3.14/bin/python3'
        venv_python = self.root / 'installs/k/environments/g/venv/bin/python'
        for p in (store, venv_python):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        import json

        def answer(argv, **kwargs):
            if argv == [str(launcher), '--print-runtime-command']:
                return json.dumps([str(store), '-I', '-c', 'boot'])
            self.assertEqual(argv[:3], [str(store), '-I', '-c'])
            self.assertEqual(argv[4], str(core))
            return f'{venv_python}\n'

        with patch('sys.platform', 'linux'), patch.dict(os.environ, {'HERMES_MODS_PYTHON': ''}), \
                patch('subprocess.check_output', side_effect=answer):
            self.assertEqual(runner['select_python'](core), (str(venv_python), False))
        # Nothing committed (empty answer), a vanished venv, or a failing probe: the store Python stays.
        for result in ('\n', f'{self.root}/missing/bin/python\n', subprocess.CalledProcessError(1, 'x')):
            def fallback(argv, result=result, **kwargs):
                if argv[0] == str(launcher):
                    return json.dumps([str(store)])
                if isinstance(result, Exception):
                    raise result
                return result
            with patch('sys.platform', 'linux'), patch('subprocess.check_output', side_effect=fallback):
                self.assertEqual(runner['production_python'](core), str(store))

    def test_fallback_warning_in_header_and_final_summary(self):
        import contextlib
        import io
        runner = runpy.run_path(str(RUNNER))
        make_tree(self.root, {'ok': 'def test_ok(): pass'})
        main = runner['main']
        output = io.StringIO()
        for fallback in (True, False):
            output.seek(0)
            output.truncate()
            with patch.dict(main.__globals__, {
                'select_python': lambda core: ('/fake/python', fallback),
                'python_version': lambda py: '3.14.9',
                'ensure_test_site': lambda py, core, uv: self.root,
                'run_suite': lambda *args: dict(name='plugins/ok', status='PASS', secs=0, reason=''),
            }), contextlib.redirect_stdout(output):
                self.assertEqual(main(['--root', str(self.root)]), 0)
            lines = output.getvalue().splitlines()
            self.assertIn('python=/fake/python (3.14.9)', lines[0])
            warning = 'NOT the production interpreter (3.14.9)'
            self.assertEqual(lines.count(warning), 2 if fallback else 0)
            if fallback:
                self.assertEqual(lines[1], warning)
                self.assertEqual(lines[-1], warning)

    def make_core(self, deps):
        import json
        core = Path(tempfile.mkdtemp(dir=self.root)) / 'core'
        core.mkdir()
        (core / 'hermes_bootstrap.py').touch()
        (core / 'pyproject.toml').write_text('[project]\ndependencies = ' + json.dumps(deps) + '\n')
        return core

    def test_core_python_floor_is_the_highest_python_version_bound_of_core_deps(self):
        runner = runpy.run_path(str(RUNNER))
        floor = runner['core_python_floor']
        self.assertIsNone(floor(None))
        # Each quote style must carry the highest bound once, or a parser that reads only one style still passes.
        core = self.make_core(["python-dotenv==1.2.4; python_version >= '3.14'",
                               "psutil==7.2.2; sys_platform != 'android' and python_version >= \"3.12\"",
                               "old==1; python_version >= '3.9'", "plain==1"])
        self.assertEqual(floor(core), (3, 14))
        core = self.make_core(["python-dotenv==1.2.4; python_version >= '3.12'",
                               "psutil==7.2.2; sys_platform != 'android' and python_version >= \"3.13\""])
        self.assertEqual(floor(core), (3, 13))
        (core / 'pyproject.toml').write_text('[project]\ndependencies = ["plain==1"]\n')
        self.assertIsNone(floor(core))
        (core / 'pyproject.toml').write_text('not toml [')
        self.assertIsNone(floor(core))

    def run_main_with(self, py_version, fallback, deps):
        import contextlib
        import io
        runner = runpy.run_path(str(RUNNER))
        core = self.make_core(deps)
        if not (self.root / 'plugins').exists():
            make_tree(self.root, {'ok': 'def test_ok(): pass'})
        main = runner['main']
        out, err, calls = io.StringIO(), io.StringIO(), []
        with patch.dict(main.__globals__, {
            'select_python': lambda core: ('/fake/python', fallback),
            'python_version': lambda py: py_version,
            'ensure_test_site': lambda py, core, uv: calls.append('site') or self.root,
            'run_suite': lambda *args: calls.append('suite') or dict(name='plugins/ok', status='PASS', secs=0, reason=''),
        }), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(['--root', str(self.root), '--hermes-core', str(core)])
        return rc, err.getvalue(), calls

    GATED = ["python-dotenv==1.2.4; python_version >= '3.14'"]

    def test_fallback_below_core_python_floor_is_refused_before_installing_or_running(self):
        # A scratch HOME on the hub falls back to /usr/bin/python3 3.12: core's deps are all gated on 3.14,
        # so the test site got none and user-terminal reported 56 `No module named 'dotenv'` failures.
        rc, err, calls = self.run_main_with('3.12.3', True, self.GATED)
        self.assertEqual(rc, 2)
        self.assertEqual(calls, [])
        self.assertIn('refusing fallback python=/fake/python (3.12.3)', err)
        self.assertIn('Python >= 3.14', err)
        self.assertIn('HERMES_MODS_PYTHON', err)

    def test_fallback_at_core_floor_and_explicit_old_python_still_run(self):
        for version, fallback in (('3.14.9', True), ('3.12.3', False)):
            rc, err, calls = self.run_main_with(version, fallback, self.GATED)
            self.assertEqual((rc, calls), (0, ['site', 'suite']), (version, fallback, err))
            self.assertNotIn('refusing', err)

    def test_fallback_runs_when_core_sets_no_python_floor(self):
        rc, err, calls = self.run_main_with('3.12.3', True, ['plain==1'])
        self.assertEqual((rc, calls), (0, ['site', 'suite']), err)

    def assert_core_sdk_install(self, lock, extra, expected, warning=False):
        import contextlib
        import io
        runner = runpy.run_path(str(RUNNER))
        core = self.root / 'core'
        core.mkdir()
        (core / 'hermes_bootstrap.py').touch()
        if lock is not None:
            (core / 'uv.lock').write_text(lock)
        (core / 'pyproject.toml').write_text(
            '[project.optional-dependencies]\nanthropic = [' + repr(extra) + ']\n')
        make_tree(self.root, {'ok': 'def test_ok(): pass'})
        main = runner['main']
        output = io.StringIO()
        with patch.dict(main.__globals__, {
            'TEST_SITE': self.root / 'cache',
            'select_python': lambda core: ('/fake/python', False),
            'python_version': lambda py: '3.14.9',
            'run_suite': lambda *args: dict(name='plugins/ok', status='PASS', secs=0, reason=''),
        }), patch('shutil.which', return_value='/bin/uv'), \
                patch('subprocess.run') as install, contextlib.redirect_stderr(output):
            self.assertEqual(main(['--root', str(self.root), '--hermes-core', str(core)]), 0)
        self.assertIn(f'anthropic=={expected}', install.call_args.args[0])
        if warning:
            self.assertIn('WARNING', output.getvalue())
            self.assertIn(f'fallback anthropic=={expected}', output.getvalue())
        else:
            self.assertEqual(output.getvalue(), '')

    def test_core_current_lock_pin_is_installed(self):
        self.assert_core_sdk_install('[[package]]\nname = "anthropic"\nversion = "0.125.0"\n',
                                     'anthropic==0.124.0', '0.125.0')

    def test_core_changed_lock_pin_is_installed(self):
        self.assert_core_sdk_install('[[package]]\nname = "anthropic"\nversion = "0.126.0"\n',
                                     'anthropic==0.125.0', '0.126.0')

    def test_core_extra_exact_pin_is_installed_without_lock(self):
        self.assert_core_sdk_install(None, 'anthropic == 0.126.0', '0.126.0')

    def test_core_extra_exact_pin_is_installed_without_locked_sdk(self):
        self.assert_core_sdk_install('version = 1\n', 'anthropic==0.126.0', '0.126.0')

    def test_core_no_exact_pin_warns_and_installs_fallback(self):
        self.assert_core_sdk_install(None, 'anthropic>=0.126.0', '0.125.0', warning=True)

    def test_core_wildcard_pin_warns_and_installs_fallback(self):
        self.assert_core_sdk_install(None, 'anthropic==0.126.*', '0.125.0', warning=True)

    def test_test_site_is_versioned_and_installed_for_selected_python(self):
        runner = runpy.run_path(str(RUNNER))
        ensure = runner['ensure_test_site']
        with patch.dict(ensure.__globals__, {'TEST_SITE': self.root, 'python_version': lambda py: '3.14.9'}), \
                patch('shutil.which', return_value='/bin/uv'), patch('subprocess.run') as install:
            site = ensure('/fake/python with spaces')
            # A real site-packages component: coach's isolated_env forwards only those sys.path entries to the
            # children its transport tests spawn (they need core's deps, which live here on macOS).
            self.assertEqual(site, self.root / 'python-3.14' / 'site-packages')
            install.assert_called_once_with(
                ['/bin/uv', 'pip', 'install', '-q', '--python', '/fake/python with spaces',
                 '--target', str(site), '--constraint', str(runner['TEST_CONSTRAINTS']),
                 'pytest', 'pytest-asyncio', 'pytest-xdist', 'pytest-timeout>=2.4,<3', 'pyyaml', 'ruamel.yaml',
                 'fastapi', 'httpx', 'psutil', 'cryptography', 'pillow', 'jsonschema', 'anthropic==0.125.0'], check=True)
            for name in ('pytest', 'pytest_asyncio', 'xdist', 'yaml', 'ruamel', 'fastapi', 'httpx', 'psutil', 'cryptography', 'PIL', 'jsonschema', 'anthropic'):
                (site / name).mkdir(parents=True)
            (site / 'pytest_timeout.py').touch()
            metadata = site / 'anthropic-0.125.0.dist-info' / 'METADATA'
            metadata.parent.mkdir()
            metadata.write_text('Name: anthropic\nVersion: 0.125.0\n')
            ensure('/fake/python with spaces')
            self.assertEqual(install.call_count, 1)
            # A cache from before SDK provisioning must be repaired, not reused.
            (site / 'anthropic').rmdir()
            ensure('/fake/python with spaces')
            self.assertEqual(install.call_count, 2)
            self.assertIn('anthropic==0.125.0', install.call_args.args[0])
            (site / 'anthropic').mkdir()
            metadata.write_text('Name: anthropic\nVersion: 2.3.0\n')
            ensure('/fake/python with spaces')
            self.assertEqual(install.call_count, 3)
            # A selected core upgrade invalidates an otherwise complete old cache.
            metadata.write_text('Name: anthropic\nVersion: 0.125.0\n')
            core = self.root / 'core'
            core.mkdir()
            (core / 'uv.lock').write_text(
                '[[package]]\nname = "anthropic"\nversion = "0.126.0"\n')
            ensure('/fake/python with spaces', core)
            self.assertEqual(install.call_count, 4)
            self.assertIn('anthropic==0.126.0', install.call_args.args[0])

    def test_test_site_missing_any_required_package_is_repaired(self):
        # Core's hermes_yaml imports ruamel, and coach tests run a nested `pytest -n 2`: a site built before
        # both were provisioned failed 11 coach tests on Mac py3.14 that pass under the core venv.
        runner = runpy.run_path(str(RUNNER))
        ensure = runner['ensure_test_site']
        # cryptography, pillow: remote-screen's runtime deps; without core (plugin-suites CI) the suite didn't collect.
        # Coach's provenance tests import the real runners brief, which imports jsonschema.
        required = {'ruamel': 'ruamel.yaml', 'xdist': 'pytest-xdist', 'cryptography': 'cryptography',
                    'PIL': 'pillow', 'jsonschema': 'jsonschema'}
        with patch.dict(ensure.__globals__, {'TEST_SITE': self.root, 'python_version': lambda py: '3.14.9'}), \
                patch('shutil.which', return_value='/bin/uv'), patch('subprocess.run') as install:
            site = self.root / 'python-3.14' / 'site-packages'
            for name in ('pytest', 'pytest_asyncio', 'yaml', 'fastapi', 'httpx', 'psutil', 'anthropic', *required):
                (site / name).mkdir(parents=True)
            (site / 'pytest_timeout.py').touch()
            metadata = site / 'anthropic-0.125.0.dist-info' / 'METADATA'
            metadata.parent.mkdir()
            metadata.write_text('Name: anthropic\nVersion: 0.125.0\n')
            (site / runner['TEST_CONSTRAINTS_STAMP']).write_text(runner['TEST_CONSTRAINTS'].read_text())
            ensure('/fake/python')
            self.assertEqual(install.call_count, 0)  # complete site: reused
            for count, (module_dir, requirement) in enumerate(required.items(), start=1):
                (site / module_dir).rmdir()
                ensure('/fake/python')
                self.assertEqual(install.call_count, count, module_dir)
                self.assertIn(requirement, install.call_args.args[0])
                (site / module_dir).mkdir()
            ensure('/fake/python')
            self.assertEqual(install.call_count, len(required))
            # Older cache sites have every directory but lack the timeout module.
            (site / 'pytest_timeout.py').unlink()
            ensure('/fake/python')
            self.assertEqual(install.call_count, len(required) + 1)
            self.assertIn('pytest-timeout>=2.4,<3', install.call_args.args[0])
            (site / 'pytest_timeout.py').touch()
            ensure('/fake/python')
            self.assertEqual(install.call_count, len(required) + 1)

    def test_test_site_carries_core_runtime_deps_unless_running_core_venv(self):
        # The macOS production interpreter (any interpreter outside core's venv) sees only this site: core's own
        # deps live under the Hermes home, which coach's home guard forbids. Without core's [project].dependencies,
        # 13 coach files failed collection on Mac py3.14 (dotenv, then requests) and remote-screen (cryptography);
        # without core's [tool.uv] overrides those exact pins don't resolve (browser-harness vs Pillow 13).
        runner = runpy.run_path(str(RUNNER))
        ensure = runner['ensure_test_site']
        core = self.root / 'core'
        core.mkdir()
        (core / 'uv.lock').write_text('[[package]]\nname = "anthropic"\nversion = "0.125.0"\n')
        pyproject = core / 'pyproject.toml'

        def declare(*deps):
            pyproject.write_text('[project]\ndependencies = [' + ', '.join(f"'{d}'" for d in deps) + ']\n\n'
                                 '[tool.uv]\noverride-dependencies = ["Pillow==13.0.0"]\n')

        deps = ['python-dotenv==1.2.4; python_version >= "3.14"', 'requests==2.34.2', 'browser-harness==0.1.13']
        declare(*deps)
        production = '/fake/production/python3.14'
        with patch.dict(ensure.__globals__, {'TEST_SITE': self.root / 'cache', 'python_version': lambda py: '3.14.9'}), \
                patch('shutil.which', return_value='/bin/uv'), patch('subprocess.run') as install:
            site = ensure(production, core)
            overrides = site / '.core-overrides.txt'
            argv = install.call_args.args[0]
            self.assertEqual(install.call_count, 1)
            self.assertEqual(argv[argv.index('anthropic==0.125.0') + 1:], [*deps, '--override', str(overrides)])
            self.assertEqual(overrides.read_text(), 'Pillow==13.0.0\n')
            for name in ('pytest', 'pytest_asyncio', 'xdist', 'yaml', 'ruamel', 'fastapi', 'httpx', 'psutil', 'cryptography', 'PIL', 'jsonschema', 'anthropic'):
                (site / name).mkdir(parents=True)
            (site / 'pytest_timeout.py').touch()
            metadata = site / 'anthropic-0.125.0.dist-info' / 'METADATA'
            metadata.parent.mkdir()
            metadata.write_text('Name: anthropic\nVersion: 0.125.0\n')
            ensure(production, core)
            self.assertEqual(install.call_count, 1)  # same core deps: reused
            declare(*deps, 'rich==14.3.4')
            ensure(production, core)
            self.assertEqual(install.call_count, 2)  # core added a dependency: re-provisioned
            self.assertIn('rich==14.3.4', install.call_args.args[0])
            # Interpreters inside core (the hub's .venv, the macOS venv/ bridge) already have core's deps.
            for venv in ('.venv', 'venv'):
                ensure(str(core / venv / 'bin' / 'python'), core)
            self.assertEqual(install.call_count, 2)
            (site / 'xdist').rmdir()
            ensure(str(core / '.venv' / 'bin' / 'python'), core)
            self.assertEqual(install.call_count, 3)
            self.assertEqual(install.call_args.args[0][-1], 'anthropic==0.125.0')

    def test_overrides_keep_the_markers_of_the_deps_they_replace(self):
        # A uv override replaces the whole requirement, marker included: core's unconditional Pillow override
        # made its 3.14-only Pillow dep unconditional, so no Python 3.9 site could resolve (Pillow 13 needs 3.11).
        runner = runpy.run_path(str(RUNNER))
        core = self.root / 'core'
        core.mkdir()
        (core / 'pyproject.toml').write_text(
            '[project]\ndependencies = ["Pillow==13.0.0; python_version >= \'3.14\'", "cryptography==50.0.2", '
            '"psutil==7.2.2; sys_platform != \'android\'", "psutil @ git+https://example.com/p.git ; '
            'sys_platform == \'android\'", "ruamel.yaml==0.18.16; python_version >= \'3.14\'"]\n\n'
            '[tool.uv]\noverride-dependencies = ["Pillow==13.0.0", "cryptography==50.0.2", "pynacl>=1.6,<1.7", '
            '"psutil==7.2.2", "ruamel_yaml==0.18.16; os_name == \'posix\'"]\n')
        deps, overrides = runner['core_runtime_deps']('/fake/production/python3.9', core)
        self.assertEqual(len(deps), 5)
        self.assertEqual(overrides, [
            "Pillow==13.0.0; (python_version >= '3.14')",
            'cryptography==50.0.2',  # unmarked dep: nothing to inherit
            'pynacl>=1.6,<1.7',  # transitive only: unchanged
            "psutil==7.2.2; (sys_platform != 'android') or (sys_platform == 'android')",
            "ruamel_yaml==0.18.16; (os_name == 'posix') and ((python_version >= '3.14'))",
        ])

    def test_test_site_finds_user_uv_or_reports_missing_installer(self):
        runner = runpy.run_path(str(RUNNER))
        ensure = runner['ensure_test_site']
        uv = self.root / '.local/bin/uv'
        uv.parent.mkdir(parents=True)
        uv.touch()
        with patch.dict(ensure.__globals__, {'TEST_SITE': self.root / 'cache', 'python_version': lambda py: '3.14.9'}), \
                patch('pathlib.Path.home', return_value=self.root), patch('shutil.which', return_value=None), \
                patch('subprocess.run') as install:
            ensure('/fake/python')
            self.assertEqual(install.call_args.args[0][0], str(uv))
            uv.unlink()
            with self.assertRaisesRegex(RuntimeError, 'uv is required'):
                ensure('/fake/python')

    def assert_uv_suite(self, on_path):
        runner = runpy.run_path(str(RUNNER))
        uv = self.root / ('.local/bin/uv' if not on_path else 'bin/uv')
        uv.parent.mkdir(parents=True)
        uv.write_text('#!/bin/sh\nprintf "1 passed\\n"\n')
        uv.chmod(0o755)
        with patch('pathlib.Path.home', return_value=self.root), \
                patch('shutil.which', return_value=str(uv) if on_path else None):
            resolved = runner['find_uv']()
        self.assertEqual(resolved, str(uv))
        result = runner['run_suite'](dict(name='uv-suite', cmd=['uv', 'run']),
                                     sys.executable, None, 10, self.root, self.root, resolved)
        self.assertEqual(result['status'], 'PASS', result)

    def test_suite_uv_on_path(self):
        self.assert_uv_suite(True)

    def test_suite_uv_only_in_user_bin(self):
        self.assert_uv_suite(False)

    def test_missing_uv_and_other_executable_fail_without_losing_other_results(self):
        import contextlib
        import io
        runner = runpy.run_path(str(RUNNER))
        main = runner['main']
        suites = [dict(name='uv-suite', cmd=['uv', 'run']),
                  dict(name='missing-suite', cmd=[str(self.root / 'missing')]),
                  dict(name='good-suite', cmd=[sys.executable, '-c', 'print("1 passed")'])]
        output = io.StringIO()
        with patch('pathlib.Path.home', return_value=self.root), \
                patch('shutil.which', return_value=None), patch.dict(main.__globals__, {
                    'discover': lambda *args, **kwargs: suites,
                    'select_python': lambda core: (sys.executable, False),
                    'ensure_test_site': lambda *args: self.root,
                }), contextlib.redirect_stdout(output):
            self.assertIsNone(runner['find_uv']())
            self.assertEqual(main(['--root', str(self.root)]), 1)
        self.assertRegex(output.getvalue(), r'FAIL\s+uv-suite')
        self.assertRegex(output.getvalue(), r'FAIL\s+missing-suite')
        self.assertRegex(output.getvalue(), r'PASS\s+good-suite')
        self.assertIn('executable not found: uv', output.getvalue())
        self.assertIn('cannot execute', output.getvalue())
        self.assertNotIn('Traceback', output.getvalue())

    def test_shell_override_quotes_interpreter_with_spaces(self):
        runner = runpy.run_path(str(RUNNER))
        py = self.root / 'Python App/python'
        py.parent.mkdir()
        # A venv's python can be a copied binary that finds its stdlib only through the pyvenv.cfg beside it (the
        # macOS 3.11 bridge venv): link its base interpreter, as an override outside any venv would be.
        py.symlink_to(os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable))
        suite = dict(name='shell', cmd=['sh', '-ec', '{py} -c "print(123)"'])
        result = runner['run_suite'](suite, str(py), None, 10, self.root, self.root)
        self.assertEqual(result['status'], 'PASS', result)
        self.assertEqual(result['tail'], '123')

    def test_isolated_override_does_not_inherit_test_site(self):
        runner = runpy.run_path(str(RUNNER))
        suite = dict(name='isolated', no_core_path=True,
                     cmd=[sys.executable, '-c', 'import os; print(os.environ["PYTHONPATH"])'])
        result = runner['run_suite'](suite, sys.executable, self.root / 'core', 10,
                                     self.root, self.root / 'test-site')
        self.assertEqual(result['status'], 'PASS', result)
        self.assertEqual(result['tail'], str(self.root))

    def test_suites_see_the_selected_core_as_HERMES_CORE_SOURCE(self):
        # chat-closeout's core-backed tests skip unless HERMES_CORE_SOURCE names the core checkout. test-all
        # exported only HERMES_CORE_CHECKOUT, so its chat-closeout run skipped 12 of them (the watchdog-card
        # origin-link regression tests among them) and still reported the suite green.
        runner = runpy.run_path(str(RUNNER))
        probe = 'import os; print(os.environ.get("HERMES_CORE_SOURCE"))'
        suite = dict(name='core-env', cmd=[sys.executable, '-c', probe])
        core = self.root / 'core'
        for inherited in (None, '/stale/core'):  # a stale inherited value must not point tests at another core
            with patch.dict(os.environ):
                os.environ.pop('HERMES_CORE_SOURCE', None)
                if inherited:
                    os.environ['HERMES_CORE_SOURCE'] = inherited
                result = runner['run_suite'](suite, sys.executable, core, 10, self.root, self.root / 'test-site')
            self.assertEqual(result['status'], 'PASS', result)
            self.assertEqual(result['tail'], str(core), inherited)
        with patch.dict(os.environ):
            os.environ.pop('HERMES_CORE_SOURCE', None)
            result = runner['run_suite'](suite, sys.executable, None, 10, self.root, self.root / 'test-site')
        self.assertEqual(result['tail'], 'None')  # no core found: those suites keep skipping with their reason

    def test_run_suite_scrubs_aurora_and_control_plane_env(self):
        runner = runpy.run_path(str(RUNNER))
        probe = (
            'import json, os; '
            'keys = ("HERMES_AURORA_KANBAN", "HERMES_AURORA_PRIMARY", '
            '"HERMES_AURORA_CP_URL", "HERMES_AURORA_CP_TOKEN", "HERMES_AURORA_DB_URL", '
            '"HERMES_CP_API_TOKEN", "HERMES_CP_URL", '
            '"HERMES_CONTROL_PLANE_URL", "HERMES_CONTROL_PLANE_TOKEN"); '
            'print(json.dumps({k: os.environ.get(k) for k in keys}))'
        )
        suite = dict(name='aurora-env', cmd=[sys.executable, '-c', probe])
        injected = {
            'HERMES_AURORA_KANBAN': '1',
            'HERMES_AURORA_PRIMARY': '1',
            'HERMES_AURORA_CP_URL': 'http://127.0.0.1:9999',
            'HERMES_AURORA_CP_TOKEN': 'fixture-aurora-val',
            'HERMES_AURORA_DB_URL': 'fixture-db-url',
            'HERMES_CP_API_TOKEN': 'fixture-cp-val',
            'HERMES_CP_URL': 'http://127.0.0.1:9998',
            'HERMES_CONTROL_PLANE_URL': 'http://127.0.0.1:9997',
            'HERMES_CONTROL_PLANE_TOKEN': 'fixture-control-plane-val',
        }
        with patch.dict(os.environ, injected):
            result = runner['run_suite'](suite, sys.executable, None, 10, self.root, self.root / 'test-site')
        self.assertEqual(result['status'], 'PASS', result)
        seen = json.loads(result['tail'])
        self.assertEqual(seen['HERMES_AURORA_KANBAN'], '0')
        self.assertEqual(seen['HERMES_AURORA_PRIMARY'], '0')
        for key in (
            'HERMES_AURORA_CP_URL',
            'HERMES_AURORA_CP_TOKEN',
            'HERMES_AURORA_DB_URL',
            'HERMES_CP_API_TOKEN',
            'HERMES_CP_URL',
            'HERMES_CONTROL_PLANE_URL',
            'HERMES_CONTROL_PLANE_TOKEN',
        ):
            self.assertIsNone(seen[key], f'{key} leaked into test suite env')

    def test_default_core_checkout_is_discovered(self):
        runner = runpy.run_path(str(RUNNER))
        core = self.root / '.hermes' / 'hermes-agent'
        core.mkdir(parents=True)
        (core / 'hermes_bootstrap.py').touch()
        with patch('pathlib.Path.home', return_value=self.root), patch.dict(os.environ):
            os.environ.pop('HERMES_CORE_CHECKOUT', None)
            found, explicit = runner['find_core'](None)
        self.assertEqual(found, core.resolve())
        self.assertFalse(explicit)


class TestRunDirSweep(unittest.TestCase):
    """A killed run's synthetic HOME/TMPDIR is swept by the next run; a live concurrent run's is kept."""

    SLEEPER = '''
        import os, time
        from pathlib import Path
        def test_hold():
            Path(os.environ['SWEEP_MARK']).write_text(os.environ['HOME'])
            time.sleep(300)
    '''

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.base = self.tmp / 'hm'
        self.root = self.tmp / 'repo'
        make_tree(self.root, {'sleeper': self.SLEEPER, 'quick': 'def test_ok():\n    pass\n'})
        self.env = {k: v for k, v in os.environ.items() if k != 'HERMES_CORE_CHECKOUT'}
        self.env.update(HERMES_MODS_PYTHON=sys.executable, HERMES_TEST_ALL_HOME_BASE=str(self.base))

    def start_sleeper(self, name: str) -> tuple[subprocess.Popen, str]:
        """Start a whole test-all run that stays inside its suite; return it and its run stem."""
        import signal, time
        mark = self.tmp / f'{name}.home'
        p = subprocess.Popen([sys.executable, str(RUNNER), '--root', str(self.root), '--no-core', '--exact',
                              '-k', 'plugins/sleeper'], env=dict(self.env, SWEEP_MARK=str(mark)),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: (p.poll() is None and os.killpg(p.pid, signal.SIGKILL), p.wait()))
        deadline = time.time() + 120
        while not (mark.exists() and mark.read_text()) and time.time() < deadline:
            self.assertIsNone(p.poll(), 'sleeper run exited early')
            time.sleep(0.2)
        home = Path(mark.read_text())
        self.assertEqual(home.parent, self.base)
        # As short as the bare TemporaryDirectory names it replaced: suites bind AF_UNIX sockets below it.
        self.assertEqual(len(home.name), 8, home)
        stem = home.name[:-1]
        self.assertEqual(self.names(stem), [stem + '.lock', stem + 'h', stem + 't'])
        return p, stem

    def names(self, stem: str) -> list[str]:
        return sorted(p.name for p in self.base.iterdir() if p.name.startswith(stem))

    def age(self, path: Path, secs: int) -> None:
        old = __import__('time').time() - secs
        for dirpath, dirnames, filenames in os.walk(path):
            for n in dirnames + filenames:
                os.utime(os.path.join(dirpath, n), (old, old), follow_symlinks=False)
        os.utime(path, (old, old))

    def age_run(self, stem: str, secs: int) -> None:
        for name in self.names(stem):
            self.age(self.base / name, secs)

    def run_quick(self):
        return subprocess.run([sys.executable, str(RUNNER), '--root', str(self.root), '--no-core', '--exact',
                               '-k', 'plugins/quick'], env=self.env, capture_output=True, text=True, timeout=180)

    def test_killed_run_is_swept_and_live_concurrent_run_is_kept(self):
        import signal
        killed, killed_stem = self.start_sleeper('killed')
        live, live_stem = self.start_sleeper('live')
        self.assertTrue((self.base / (killed_stem + 'h') / 'venv').is_dir())  # the --no-core venv is in HOME
        os.killpg(killed.pid, signal.SIGKILL)  # no finalizer runs: the dirs leak, as on an OOM/card cap
        killed.wait()
        self.assertEqual(len(self.names(killed_stem)), 3)
        # Both look old; only the lock tells the live one apart.
        self.age_run(killed_stem, 4 * 3600)
        self.age_run(live_stem, 4 * 3600)
        r = self.run_quick()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('removed 3 stale run entries', r.stdout)
        self.assertEqual(self.names(killed_stem), [])
        self.assertTrue((self.base / (live_stem + 'h') / 'venv').is_dir())
        self.assertIsNone(live.poll())
        # The quick run removed its own dirs and lock on a normal exit.
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), self.names(live_stem))

    def test_sweep_rules_for_fresh_and_pre_lock_dirs(self):
        runner = runpy.run_path(str(RUNNER))
        home, temp, lock, fd = runner['claim_run_dir'](self.base)
        os.close(fd)  # lock free, but younger than the create->flock grace: kept
        legacy_idle = self.base / 'ab12cd34'
        (legacy_idle / 'pytest-of-me/ro').mkdir(parents=True)
        (legacy_idle / 'pytest-of-me/ro/f').write_text('x')
        os.chmod(legacy_idle / 'pytest-of-me/ro', 0o500)  # read-only dirs as pytest leaves them
        self.age(legacy_idle, 4 * 3600)
        legacy_busy = self.base / 'ef56gh78'
        (legacy_busy / 'deep').mkdir(parents=True)
        self.age(legacy_busy, 4 * 3600)
        (legacy_busy / 'deep/new').write_text('x')  # one fresh file inside keeps a pre-lock dir
        (self.base / 'stray-file').write_text('x')
        removed = runner['sweep_stale_runs'](self.base)
        self.assertEqual(removed, ['ab12cd34'])
        self.assertTrue(home.is_dir() and temp.is_dir() and lock.is_file())
        self.assertTrue(legacy_busy.is_dir() and (self.base / 'stray-file').exists())
        # A run's own dirs are judged by its lock, never by the pre-lock idle rule.
        self.age(home, 4 * 3600)
        self.age(temp, 4 * 3600)
        self.assertEqual(runner['sweep_stale_runs'](self.base), [])
        self.age(lock, 700)
        self.assertEqual(sorted(runner['sweep_stale_runs'](self.base)), sorted([home.name, temp.name, lock.name]))
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ['ef56gh78', 'stray-file'])


if __name__ == "__main__":
    unittest.main()
