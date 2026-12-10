"""Execute the Actions producer with an in-memory GitHub API (no credentials)."""
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r'''
const assert = require('node:assert/strict');
const attest = require('./scripts/ci-source-attestation.cjs');
const cfg = JSON.parse(process.argv[1]);
const source = 'a'.repeat(40), coreSha = 'b'.repeat(40);
const env = {GITHUB_WORKSPACE: '/mods', GITHUB_RUN_ID: '123', GITHUB_RUN_ATTEMPT: '2',
  MATRIX_PYTHON: '3.14', HAS_SUITES: '1', HERMES_CORE_CHECKOUT: '/core',
  CORE_TESTED_SHA: coreSha, ATTEST_JOB_NAME: 'suites (3.14, 1)', ...cfg.env};
const context = {repo: {owner: 'example', repo: 'mods'}, sha: source, runId: 123,
  eventName: 'workflow_dispatch', ...cfg.context};
const job = {name: env.ATTEST_JOB_NAME, run_id: 123, head_sha: source,
  check_run_url: 'https://api.github.com/repos/example/mods/check-runs/456', ...cfg.job};
const check = {head_sha: source, name: env.ATTEST_JOB_NAME,
  app: {slug: 'github-actions'}, ...cfg.check};
let updates = [], reads = 0;
const github = {rest: {actions: {listJobsForWorkflowRunAttempt: 'jobs'}, checks: {
  get: async args => {assert.equal(args.check_run_id, 456); reads++;
    return {data: {...check, output: cfg.badReadback ? {} : updates[0]?.output}};},
  update: async args => {updates.push(args); if (cfg.apiError) throw Error('API denied');},
}}, paginate: async (method, args) => {
  assert.equal(method, 'jobs'); assert.equal(args.attempt_number, 2);
  assert.equal(args.run_id, 123); assert.equal(args.per_page, 100);
  return cfg.duplicate ? [job, job] : cfg.noJob ? [] : [job];
}};
const git = (cmd, args, opts) => {
  assert.equal(cmd, 'git'); assert.deepEqual(args.slice(2), ['rev-parse', '--verify', 'HEAD']);
  return (args[1] === '/mods' ? cfg.source || source : cfg.coreSha || coreSha) + '\n';
};
(async () => {
  let error;
  try {await attest({github, context, core: {info: () => {}}, env, git});}
  catch (e) {error = e.message;}
  console.log(JSON.stringify({error, updates, reads}));
})();
'''


class SourceAttestation(unittest.TestCase):
    def run_producer(self, **config):
        result = subprocess.run(['node', '-e', HARNESS, json.dumps(config)], cwd=ROOT,
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_resolved_sources_and_attempt_bound_existing_check_output_only(self):
        for event in ('workflow_dispatch', 'schedule'):
            with self.subTest(event=event):
                result = self.run_producer(context={'eventName': event})
                self.assertNotIn('error', result)
                self.assertEqual(result['reads'], 2)
                update, = result['updates']
                self.assertEqual(set(update), {'owner', 'repo', 'check_run_id', 'output'})
                self.assertEqual(update['check_run_id'], 456)
                self.assertEqual(update['output']['title'], 'repopt-source-v1')
                proof = json.loads(update['output']['summary'])
                self.assertEqual(proof, {'event': event, 'run_id': 123, 'run_attempt': 2,
                    'source_sha': 'a' * 40, 'tested_sources': [
                        {'repository': 'example/mods', 'sha': 'a' * 40},
                        {'repository': 'daveey/hermes-agent', 'sha': 'b' * 40}]})

    def test_coreless_and_empty_shard_attest_only_mods(self):
        for extra in ({'MATRIX_PYTHON': '3.11'}, {'HAS_SUITES': ''}):
            result = self.run_producer(env={'HERMES_CORE_CHECKOUT': '', **extra})
            self.assertNotIn('error', result)
            proof = json.loads(result['updates'][0]['output']['summary'])
            self.assertEqual(len(proof['tested_sources']), 1)

    def test_refuses_unknown_or_mismatched_source_and_job_identities(self):
        cases = [
            {'context': {'eventName': 'pull_request'}},
            {'source': 'c' * 40}, {'source': 'main'},
            {'env': {'GITHUB_RUN_ID': '124'}}, {'env': {'GITHUB_RUN_ATTEMPT': '0'}},
            {'env': {'HERMES_CORE_CHECKOUT': ''}},
            {'env': {'CORE_TESTED_SHA': 'main'}}, {'coreSha': 'c' * 40},
            {'noJob': True}, {'duplicate': True},
            {'job': {'head_sha': 'c' * 40}}, {'job': {'run_id': 124}},
            {'job': {'name': 'other shard'}},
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

    def test_api_and_readback_failures_are_fatal(self):
        for config in ({'apiError': True}, {'badReadback': True}):
            with self.subTest(config=config):
                self.assertIn('error', self.run_producer(**config))

    def test_workflow_uses_existing_job_with_resolved_core_and_no_secret_delivery(self):
        text = (ROOT / '.github/workflows/plugin-suites.yml').read_text()
        step = text.split('      - name: Attest tested source', 1)[1].split('      - name:', 1)[0]
        self.assertIn("if: always() && (github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')", step)
        self.assertIn('await attest({github, context, core});', step)
        self.assertIn('ATTEST_JOB_NAME: suites (${{ matrix.python }}, ${{ matrix.shard }})', step)
        self.assertIn('name: suites (${{ matrix.python }}, ${{ matrix.shard }})', text)
        self.assertIn('CORE_TESTED_SHA=$(git -C "$core" rev-parse HEAD)', text)
        self.assertLess(text.index('exit $rc'), text.index('      - name: Attest tested source'))
        self.assertNotIn('continue-on-error', text)
        self.assertNotIn('secrets.', step)


if __name__ == '__main__':
    unittest.main()
