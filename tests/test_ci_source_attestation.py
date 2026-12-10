"""Execute the Actions producer with in-memory APIs, never live credentials."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
const assert = require('node:assert/strict');
const {capture, publish, readProofs} = require('./scripts/ci-source-attestation.cjs');
const cfg = JSON.parse(process.argv[1]);
const source = 'a'.repeat(40), coreSha = 'b'.repeat(40);
const env = {GITHUB_WORKSPACE: '/mods', GITHUB_RUN_ID: '123', GITHUB_RUN_ATTEMPT: '2',
  MATRIX_PYTHON: '3.14', HAS_SUITES: '1', HERMES_CORE_CHECKOUT: '/core',
  CORE_TESTED_SHA: coreSha, ATTEST_JOB_NAME: 'suites (3.14, 1)', ...cfg.env};
const context = {repo: {owner: 'example', repo: 'mods'}, sha: source, runId: 123,
  eventName: 'workflow_dispatch', ...cfg.context};
const git = (cmd, args) => {
  assert.equal(cmd, 'git'); assert.deepEqual(args.slice(2), ['rev-parse', '--verify', 'HEAD']);
  return (args[1] === '/mods' ? cfg.source || source : cfg.coreSha || coreSha) + '\n';
};
(async () => {
  let error, proof, updates = [], reads = 0;
  try {
    if (cfg.dir) {console.log(JSON.stringify({proofs: readProofs(cfg.dir)})); return;}
    proof = capture({context, env, git});
    if (!cfg.captureOnly) {
      const names = ['3.11','3.14'].flatMap(py => [1,2,3,4,5,6].map(n => `suites (${py}, ${n})`));
      names.push('source-attestation');
      let proofs = names.map(job_name => ({...proof, job_name}));
      if (cfg.badProof) Object.assign(proofs[0], cfg.badProof);
      if (cfg.missingProof) proofs.pop();
      if (cfg.duplicateProof) proofs[0] = proofs[1];
      const jobs = names.map((name, i) => ({name, run_id: 123, head_sha: source,
        check_run_url: `https://api.github.com/repos/example/mods/check-runs/${456+i}`,
        status: name === 'source-attestation' ? 'in_progress' : 'completed',
        conclusion: cfg.failed ? 'failure' : 'success'}));
      Object.assign(jobs[0], cfg.job || {});
      const github = {rest: {actions: {listJobsForWorkflowRunAttempt: 'jobs'}, checks: {
        get: async args => {
          reads++;
          const i = args.check_run_id - 456;
          const output = updates.find(u => u.check_run_id === args.check_run_id)?.output;
          return {data: {head_sha: source, name: names[i], app: {slug: 'github-actions'},
            output: cfg.badReadback || (cfg.staleReads && reads <= cfg.staleReads) ? {} : output,
            ...cfg.check}};
        },
        update: async args => {
          assert.deepEqual(Object.keys(args).sort(), ['check_run_id','output','owner','repo']);
          updates.push(args); if (cfg.apiError) throw Error('API denied');
        },
      }}, paginate: async (method, args) => {
        assert.equal(method, 'jobs'); assert.equal(args.attempt_number, 2);
        assert.equal(args.run_id, 123); assert.equal(args.per_page, 100);
        return cfg.duplicateJob ? [jobs[0], ...jobs] : cfg.noJob ? jobs.slice(1) : jobs;
      }};
      await publish({github, context, core: {info: () => {}}, env, proofs, sleep: async () => {}});
    }
  } catch (e) {error = e.message;}
  console.log(JSON.stringify({error, proof, updates, reads}));
})();
'''


class SourceAttestation(unittest.TestCase):
    def run_producer(self, **config):
        result = subprocess.run(['node', '-e', HARNESS, json.dumps(config)], cwd=ROOT,
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_resolved_sources_and_attempt_bound_output_only(self):
        for event in ('workflow_dispatch', 'schedule'):
            for failed in (False, True):
                with self.subTest(event=event, failed=failed):
                    result = self.run_producer(context={'eventName': event}, failed=failed)
                    self.assertNotIn('error', result)
                    self.assertEqual(len(result['updates']), 13)
                    self.assertEqual(result['reads'], 26)
                    proof = json.loads(result['updates'][0]['output']['summary'])
                    self.assertEqual(proof['source_sha'], 'a' * 40)
                    self.assertEqual(proof['run_id'], 123)
                    self.assertEqual(proof['run_attempt'], 2)
                    self.assertEqual(proof['event'], event)
                    self.assertEqual(proof['tested_sources'], [
                        {'repository': 'example/mods', 'sha': 'a' * 40},
                        {'repository': 'daveey/hermes-agent', 'sha': 'b' * 40}])
                    self.assertTrue(all(u['output']['title'] == 'repopt-source-v1' for u in result['updates']))

    def test_coreless_and_empty_shard_capture_only_mods(self):
        for extra in ({'MATRIX_PYTHON': '3.11'}, {'HAS_SUITES': ''}):
            result = self.run_producer(captureOnly=True, env={'HERMES_CORE_CHECKOUT': '', **extra})
            self.assertNotIn('error', result)
            self.assertEqual(len(result['proof']['tested_sources']), 1)

    def test_capture_refuses_mismatched_source_run_or_core(self):
        cases = [
            {'context': {'eventName': 'pull_request'}}, {'source': 'c' * 40}, {'source': 'main'},
            {'env': {'GITHUB_RUN_ID': '124'}}, {'env': {'GITHUB_RUN_ATTEMPT': '0'}},
            {'env': {'HERMES_CORE_CHECKOUT': ''}}, {'env': {'CORE_TESTED_SHA': 'main'}},
            {'coreSha': 'c' * 40}, {'env': {'ATTEST_JOB_NAME': 'unknown'}},
        ]
        for config in cases:
            with self.subTest(config=config):
                result = self.run_producer(**config)
                self.assertIn('error', result)
                self.assertEqual(result['updates'], [])

    def test_publish_refuses_incomplete_or_unbound_evidence(self):
        cases = [
            {'missingProof': True}, {'duplicateProof': True}, {'noJob': True}, {'duplicateJob': True},
            {'badProof': {'source_sha': 'c' * 40}}, {'badProof': {'run_attempt': 1}},
            {'badProof': {'run_id': 124}}, {'badProof': {'event': 'push'}},
            {'badProof': {'tested_sources': [{'repository': 'other/mods', 'sha': 'a' * 40}]}},
            {'job': {'head_sha': 'c' * 40}}, {'job': {'run_id': 124}}, {'job': {'name': 'other'}},
            {'job': {'check_run_url': 'https://example.com/repos/example/mods/check-runs/456'}},
            {'job': {'check_run_url': 'https://api.github.com/repos/other/mods/check-runs/456'}},
            {'job': {'check_run_url': 'https://api.github.com/repos/example/mods/check-runs/456?q=1'}},
            {'check': {'head_sha': 'c' * 40}}, {'check': {'name': 'other'}},
            {'check': {'app': {'slug': 'other-app'}}},
        ]
        for config in cases:
            with self.subTest(config=config):
                result = self.run_producer(**config)
                self.assertIn('error', result)
                self.assertEqual(result['updates'], [])

    def test_read_lag_is_bounded_and_does_not_rewrite_output(self):
        result = self.run_producer(staleReads=3)
        self.assertNotIn('error', result)
        self.assertEqual(len(result['updates']), 13)
        self.assertEqual(result['reads'], 28)
        result = self.run_producer(badReadback=True)
        self.assertIn('error', result)
        self.assertEqual(result['reads'], 6)
        self.assertEqual(len(result['updates']), 1)
        self.assertIn('error', self.run_producer(apiError=True))

    def test_artifact_data_is_never_executed_and_filename_is_bound(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'source-3.14-1.json'
            p.write_text(json.dumps({'job_name': 'suites (3.14, 1)'}))
            self.assertEqual(len(self.run_producer(dir=td)['proofs']), 1)
            p.write_text(json.dumps({'job_name': 'suites (3.14, 2)'}))
            self.assertIn('error', self.run_producer(dir=td))
            p.write_text('process.exit(0)')
            self.assertIn('error', self.run_producer(dir=td))
            p.write_text(' ' * 4097)
            self.assertIn('error', self.run_producer(dir=td))
            p.unlink()
            p.symlink_to(ROOT / 'package.json')
            self.assertIn('error', self.run_producer(dir=td))
            p.unlink()
            (Path(td) / 'evil.cjs').write_text('process.exit(0)')
            self.assertIn('error', self.run_producer(dir=td))

    def test_workflow_separates_write_authority_from_suite_code(self):
        text = (ROOT / '.github/workflows/plugin-suites.yml').read_text()
        suites, publisher = text.split('  source-attestation:', 1)
        self.assertNotIn('checks: write', suites)
        self.assertIn('checks: write', publisher)
        self.assertIn("if: always() && (github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')", publisher)
        self.assertIn('persist-credentials: false', publisher)
        self.assertNotIn('test-all', publisher)
        self.assertNotIn('uv sync', publisher)
        self.assertIn('pattern: source-*-attempt-${{ github.run_attempt }}', publisher)
        self.assertIn('readProofs(process.env.SOURCE_PROOFS)', publisher)
        self.assertLess(text.index('      - name: Capture resolved tested source'), text.index('      - name: Run selected suites'))
        self.assertIn('CORE_TESTED_SHA=$(git -C "$core" rev-parse HEAD)', text)
        self.assertNotIn('continue-on-error', text)


if __name__ == '__main__':
    unittest.main()
