"""Keep the desktop Node suites in CI without a private desktop checkout."""
import os
import re
import subprocess
import tempfile
import unittest
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def ci_node_globs(text):
    """The file globs node-tests passes to `node --test`, read from the workflow itself."""
    runs = re.findall(r'^\s*node --test (.+)$', text, re.M)
    if len(runs) != 1:
        raise AssertionError(f'expected one `node --test` line in the workflow, found {len(runs)}')
    return [arg for arg in runs[0].split() if not arg.startswith('-')]


def segment_collects(glob_segment, path_segment):
    """bash (no dotglob): a leading '.' must be matched by a literal leading '.' in the pattern."""
    if path_segment.startswith('.') and not glob_segment.startswith('.'):
        return False
    return fnmatchcase(path_segment, glob_segment)


def glob_collects(glob, path):
    """True when the shell expands `glob` to `path`: same depth, each segment matched ('*' never crosses '/')."""
    parts, pattern = PurePosixPath(path).parts, PurePosixPath(glob).parts
    return len(parts) == len(pattern) and all(segment_collects(g, p) for p, g in zip(parts, pattern))


def uncollected_node_tests(paths, globs):
    """*.test.mjs paths node-tests would never run. Only hand-run *.browser.test.mjs suites are exempt."""
    return [p for p in paths
            if not p.endswith('.browser.test.mjs') and not any(glob_collects(g, p) for g in globs)]


class DesktopPluginCI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / '.github/workflows/desktop-plugin-tests.yml').read_text()

    def test_hosted_read_only_bounded_job(self):
        code = '\n'.join(line.split('#', 1)[0] for line in self.text.splitlines())
        self.assertNotIn('self-hosted', code)
        # Pin the hosted image supported by the lockfile's Playwright build;
        # ubuntu-latest can advance beyond its browser/dependency support matrix.
        self.assertEqual(re.findall(r'^\s*runs-on: (.+)$', code, re.M), ['ubuntu-24.04'])
        self.assertIn('contents: read', code)
        self.assertIn('timeout-minutes: 10', code)
        self.assertNotIn('continue-on-error', code)

    def test_push_and_pr_watch_plugins_and_producer_fixture(self):
        for event in ('push', 'pull_request'):
            section = re.search(
                rf'^  {event}:\n(.*?)(?=^  \w|^permissions:)', self.text, re.M | re.S).group(1)
            for path in ('desktop-plugins/**', 'plugins/*/tests/*.mjs',
                         '.github/workflows/desktop-plugin-tests.yml', 'tests/test_desktop_plugin_ci.py'):
                self.assertIn(f"- '{path}'", section)
            self.assertNotIn('plugins/hub-sync', section)
        self.assertNotIn('desktop-plugins/latency', self.text)
        self.assertNotIn('playwright install', self.text)
        self.assertIn('branches: [main]', self.text)
        self.assertIn('workflow_dispatch:', self.text)

    def test_isolated_pinned_dependencies_and_all_suites(self):
        self.assertIn('HERMES_DESKTOP_DIR: ${{ runner.temp }}/desktop-test-deps', self.text)
        self.assertIn('node-version: \'22.23.4\'', self.text)
        self.assertIn('npm install --prefix "$HERMES_DESKTOP_DIR"', self.text)
        for package in ('react@19.3.0', 'react-dom@19.3.0', 'jsdom@29.1.1',
                        '@tanstack/react-query@5.104.1', 'radix-ui@1.7.0'):
            self.assertIn(package, self.text)
        self.assertIn('HERMES_DESKTOP_PACKAGE=$HERMES_DESKTOP_DIR/package.json', self.text)
        globs = 'desktop-plugins/*/test/*.mjs desktop-plugins/*/tests/*.test.mjs desktop-plugins/workspace/*/test/*.mjs desktop-plugins/workspace/*/tests/*.test.mjs plugins/*/tests/*.test.mjs'
        self.assertIn(f'          node --test --test-concurrency=1 {globs}\n', self.text)
        # node --test's TAP output does not name files: the job lists what it collected.
        self.assertIn(f"          printf 'collected: %s\\n' {globs}\n", self.text)
        files = list(ROOT.glob('desktop-plugins/*/test/*.mjs'))
        files += ROOT.glob('desktop-plugins/*/tests/*.test.mjs')
        files += ROOT.glob('desktop-plugins/workspace/*/test/*.mjs')
        files += ROOT.glob('desktop-plugins/workspace/*/tests/*.test.mjs')
        files += ROOT.glob('plugins/*/tests/*.test.mjs')
        self.assertIn(ROOT / 'desktop-plugins/workspace/session-panel/test/hub-model.test.mjs', files)
        self.assertIn(ROOT / 'desktop-plugins/workspace/runners/tests/fleet.test.mjs', files)
        # Agent-plugin dirs carry node suites for their desktop half; CI once collected none of them.
        self.assertIn(ROOT / 'plugins/session-mentions/tests/user-terminal.test.mjs', files)

    def test_every_node_test_file_is_globbed(self):
        globbed = set(ROOT.glob('desktop-plugins/*/test/*.mjs')) | set(ROOT.glob('desktop-plugins/*/tests/*.test.mjs'))
        globbed |= set(ROOT.glob('desktop-plugins/workspace/*/test/*.mjs')) | set(ROOT.glob('desktop-plugins/workspace/*/tests/*.test.mjs'))
        globbed |= set(ROOT.glob('plugins/*/tests/*.test.mjs'))
        for pattern in ('desktop-plugins/*/test*/*.test.mjs', 'desktop-plugins/workspace/*/test*/*.test.mjs', 'plugins/**/*.test.mjs'):
            for f in ROOT.glob(pattern):
                self.assertIn(f, globbed)
        self.assertIn(ROOT / 'desktop-plugins/workspace/session-panel/test/direct-aurora-decide.test.mjs', globbed)
        self.assertIn(ROOT / 'desktop-plugins/workspace/session-panel/test/health-and-resolve.test.mjs', globbed)

    def test_no_node_suite_hides_outside_the_ci_globs(self):
        # A *.test.mjs is collected only at exactly desktop-plugins/<n>/test(s)/ or plugins/<n>/tests/:
        # not at a plugin root, not in a nested x/test/ dir. Only real-browser suites (esbuild +
        # Playwright + Chromium, run by hand) may live elsewhere, named *.browser.test.mjs.
        found = sorted(f.relative_to(ROOT).as_posix()
                       for pattern in ('desktop-plugins/**/*.test.mjs', 'plugins/**/*.test.mjs')
                       for f in ROOT.glob(pattern) if 'node_modules' not in f.parts)
        self.assertIn('desktop-plugins/workspace/session-panel/test/direct-aurora-decide.test.mjs', found)
        self.assertEqual(uncollected_node_tests(found, ci_node_globs(self.text)), [],
                         'move these into desktop-plugins/<n>/test/ so node-tests runs them')

    def test_retired_legacy_panels_are_removed_everywhere(self):
        for kind in ('desktop-plugins', 'plugins'):
            for legacy in ('blocked-panel', 'user-steps'):
                self.assertFalse((ROOT / kind / legacy).exists(),
                                 f'legacy {kind}/{legacy} must remain removed')
        for legacy in ('kanban-honest-done', 'session-repair'):
            self.assertFalse((ROOT / 'plugins' / legacy).exists(),
                             f'retired plugins/{legacy} must remain removed')
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bin_dir = t / 'bin'
            bin_dir.mkdir()
            log_file = t / 'hermes.log'
            for cmd in ('hermes', 'gitleaks', 'git'):
                shim = bin_dir / cmd
                shim.write_text(f'#!/usr/bin/env bash\necho "{cmd} $@" >> "{log_file}"\nexit 0\n')
                shim.chmod(0o755)
            home = t / 'hermes_home'
            (home / 'plugins').mkdir(parents=True)
            (home / 'desktop-plugins').mkdir(parents=True)
            (home / 'plugins' / 'blocked-panel').symlink_to(t / 'nonexistent-plugin-bp')
            (home / 'plugins' / 'user-steps').symlink_to(t / 'nonexistent-plugin-us')
            (home / 'plugins' / 'kanban-honest-done').symlink_to(t / 'nonexistent-plugin-khd')
            (home / 'plugins' / 'session-repair').symlink_to(t / 'nonexistent-plugin-sr')
            (home / 'plugins' / 'dangling-agent-plugin').symlink_to(t / 'nonexistent-dangling-agent')
            (home / 'desktop-plugins' / 'blocked-panel').symlink_to(t / 'nonexistent-bp')
            (home / 'desktop-plugins' / 'user-steps').symlink_to(t / 'nonexistent-us')
            (home / 'desktop-plugins' / 'dangling-old').symlink_to(t / 'nonexistent-dangling')
            env = dict(os.environ, HOME=str(t), HERMES_HOME=str(home),
                       CLAUDE_SETTINGS=str(t / 'nonexistent-settings.json'),
                       PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
            res = subprocess.run(['bash', str(ROOT / 'install.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertFalse((home / 'plugins' / 'blocked-panel').is_symlink())
            self.assertFalse((home / 'plugins' / 'user-steps').is_symlink())
            self.assertFalse((home / 'plugins' / 'kanban-honest-done').is_symlink())
            self.assertFalse((home / 'plugins' / 'session-repair').is_symlink())
            self.assertFalse((home / 'plugins' / 'dangling-agent-plugin').is_symlink())
            self.assertFalse((home / 'desktop-plugins' / 'blocked-panel').is_symlink())
            self.assertFalse((home / 'desktop-plugins' / 'user-steps').is_symlink())
            self.assertFalse((home / 'desktop-plugins' / 'dangling-old').is_symlink())
            self.assertTrue((home / 'desktop-plugins' / 'workspace').is_symlink())
            calls = log_file.read_text()
            self.assertIn('hermes plugins disable blocked-panel', calls)
            self.assertIn('hermes plugins disable user-steps', calls)
            self.assertIn('hermes plugins disable kanban-honest-done', calls)
            self.assertIn('hermes plugins disable session-repair', calls)
            self.assertIn('hermes plugins disable dangling-agent-plugin', calls)

    def test_audited_retirements_stay_removed_and_are_pruned_on_reinstall(self):
        # Valid historical links matter: dangling-link cleanup alone cannot retire
        # a plugin still pointing at an old checkout. Never delete real copies.
        retired = {
            'plugins': ('prompt-coach', 'system-one', 'spin-out', 'owner-recommendation-guard',
                        'pool-llm', 'llm-split', 'oauth-keepalive'),
            'desktop-plugins': ('prompt-coach', 'spin-out', 'owner-recommendation-guard', 'llm-split'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            home = t / 'oshome'
            home.mkdir()
            hermes_home = home / '.hermes'
            bin_dir = t / 'bin'
            bin_dir.mkdir()
            log_file = t / 'calls.log'
            for cmd in ('hermes', 'gitleaks', 'git'):
                shim = bin_dir / cmd
                shim.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "{cmd} $*" >> "{log_file}"\nexit 0\n')
                shim.chmod(0o755)
            old_checkout = t / 'old-checkout'
            old_checkout.mkdir()
            (old_checkout / 'plugin.js').write_text('export default {id: "retired"}\n')
            for kind, names in retired.items():
                (hermes_home / kind).mkdir(parents=True)
                for name in names:
                    self.assertFalse((ROOT / kind / name).exists())
                    (hermes_home / kind / name).symlink_to(old_checkout, target_is_directory=True)
            env = dict(os.environ, HOME=str(home), HERMES_HOME=str(hermes_home),
                       CLAUDE_SETTINGS=str(home / 'nonexistent-settings.json'),
                       PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
            for _ in range(2):
                result = subprocess.run(['bash', str(ROOT / 'install.sh')], env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for kind, names in retired.items():
                    for name in names:
                        self.assertFalse((hermes_home / kind / name).is_symlink())
                        self.assertFalse((hermes_home / kind / name).exists())
                for kind, name in (('plugins', 'compute-rentals'),
                                   ('desktop-plugins', 'compute-rentals'),
                                   ('desktop-plugins', 'hide-date-dividers'),
                                   ('desktop-plugins', 'hide-sidebar-nav')):
                    self.assertEqual((hermes_home / kind / name).resolve(), ROOT / kind / name)
            calls = log_file.read_text()
            for name in retired['plugins']:
                self.assertIn(f'hermes plugins disable {name}\n', calls)
                self.assertNotIn(f'hermes plugins enable {name}\n', calls)
            # --copy installs are user-owned: disable backend copies but leave
            # their bytes intact, and never remove a real Desktop directory.
            for kind, names in retired.items():
                for name in names:
                    copy = hermes_home / kind / name
                    copy.mkdir()
                    (copy / 'keep.txt').write_text('user-owned\n')
            result = subprocess.run(['bash', str(ROOT / 'install.sh')], env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for kind, names in retired.items():
                for name in names:
                    self.assertEqual((hermes_home / kind / name / 'keep.txt').read_text(), 'user-owned\n')
            self.assertTrue((old_checkout / 'plugin.js').exists())

    def test_plugin_catalog_only_advertises_existing_mods(self):
        text = (ROOT / 'README.md').read_text()
        for kind, name in re.findall(r'^\| \[[^\]]+\]\((plugins|desktop-plugins)/([^/]+)/\)', text, re.M):
            self.assertTrue((ROOT / kind / name).is_dir(), f'stale catalog row: {kind}/{name}')

    def test_guard_globs_come_from_the_workflow(self):
        self.assertEqual(ci_node_globs(self.text), [
            'desktop-plugins/*/test/*.mjs', 'desktop-plugins/*/tests/*.test.mjs',
            'desktop-plugins/workspace/*/test/*.mjs', 'desktop-plugins/workspace/*/tests/*.test.mjs',
            'plugins/*/tests/*.test.mjs'])

    def test_guard_rejects_files_the_ci_globs_miss(self):
        collected = ['desktop-plugins/n/test/a.test.mjs', 'desktop-plugins/n/tests/a.test.mjs',
                     'plugins/n/tests/a.test.mjs', 'desktop-plugins/n/a.browser.test.mjs']
        missed = ['desktop-plugins/n/x/test/a.test.mjs',   # nested test/ dir: parent is named test, CI skips it
                  'desktop-plugins/n/x/tests/a.test.mjs',
                  'desktop-plugins/n/test/sub/a.test.mjs',
                  'desktop-plugins/n/a.test.mjs',          # plugin root
                  'desktop-plugins/test/a.test.mjs',       # too shallow
                  'plugins/n/x/tests/a.test.mjs',
                  'plugins/n/test/a.test.mjs']
        self.assertEqual(uncollected_node_tests(collected + missed, ci_node_globs(self.text)), missed)

    def test_guard_rejects_dot_prefixed_segments_the_shell_skips(self):
        # bash's `*` (no dotglob) never matches a leading '.', while fnmatch's does.
        missed = ['desktop-plugins/.x/test/a.test.mjs',    # dot-prefixed plugin dir
                  'desktop-plugins/p/test/.a.test.mjs',    # dot-prefixed test file
                  'desktop-plugins/p/tests/.a.test.mjs',
                  'plugins/.x/tests/a.test.mjs']
        self.assertEqual(uncollected_node_tests(missed, ci_node_globs(self.text)), missed)
        self.assertTrue(glob_collects('desktop-plugins/*/.hidden/*.mjs', 'desktop-plugins/p/.hidden/a.mjs'))
        self.assertFalse(glob_collects('desktop-plugins/?x/test/*.mjs', 'desktop-plugins/.x/test/a.mjs'))


if __name__ == '__main__':
    unittest.main()
