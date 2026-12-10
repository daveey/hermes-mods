"""Execute the real source producer with in-memory Actions (no credentials)."""
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
const assert = require('node:assert/strict');
const {resolve, publish} = require('./scripts/ci-source-attestation.cjs');
const cfg = JSON.parse(process.argv[1]);
const sha = 'a'.repeat(40), coreSha = 'b'.repeat(40);
const env = {GITHUB_WORKSPACE: '/mods', RUNNER_TEMP: '/runner', CORE_REF: 'main',
  GITHUB_RUN_ID: '123', GITHUB_RUN_ATTEMPT: '2', ...cfg.env};
const context = {repo: {owner: 'example', repo: 'mods'}, sha, runId: 123,
  eventName: 'workflow_dispatch', ...cfg.context};
let calls = [], updates = [], reads = 0, sleeps = [];
const git = (cmd, args) => {
  assert.equal(cmd, 'git'); calls.push(args);
  if (args.includes('HEAD')) return cfg.source || sha;
  if (args.includes('FETCH_HEAD^{commit}')) return cfg.coreSha || coreSha;
  return '';
};
(async () => {
  let error, source, states;
  try {
    source = resolve({context, env, git, temp: () => '/runner/core-source-random'});
    if (!cfg.resolveOnly) {
      env.SOURCE_RESOLUTION = cfg.rawSource || JSON.stringify({...source, ...cfg.badSource});
      const names = ['source-resolution', ...['3.11','3.14'].flatMap(py =>
        [1,2,3,4,5,6].map(n => `suites (${py}, ${n})`)), 'source-attestation'];
      let jobs = names.map((name, i) => ({name, run_id: 123, head_sha: sha,
        check_run_url: `https://api.github.com/repos/example/mods/check-runs/${456+i}`,
        status: name === 'source-attestation' ? 'in_progress' : 'completed',
        conclusion: cfg.failed && name.startsWith('suites') ? 'failure' : 'success',
        steps: name.startsWith('suites (3.14,') ? [{name: 'Check out public core (3.14 leg)',
          conclusion: cfg.setupFailed ? 'skipped' : 'success'}] : []}));
      Object.assign(jobs[cfg.jobIndex || 0], cfg.job || {});
      states = jobs.map(job => ({head_sha: sha, name: job.name,
        app: {slug: 'github-actions', id: 15368}, status: job.status, conclusion: job.conclusion}));
      Object.assign(states[cfg.checkIndex || 0], cfg.check || {});
      const before = states.map(s => [s.status, s.conclusion]);
      const github = {rest: {actions: {listJobsForWorkflowRunAttempt: 'jobs'}, checks: {
        get: async args => {reads++;
          const state = states[args.check_run_id - 456];
          return {data: {...state, output: cfg.badReadback ||
            (cfg.staleReads && updates.length && sleeps.length < cfg.staleReads) ? {} : state.output}};
        },
        update: async args => {
          assert.deepEqual(Object.keys(args).sort(), ['check_run_id','output','owner','repo']);
          updates.push(args); if (cfg.apiError) throw Error('API denied');
          Object.assign(states[args.check_run_id - 456], {output: args.output});
        },
      }}, paginate: async (method, args) => {
        assert.equal(method, 'jobs'); assert.equal(args.attempt_number, 2);
        assert.equal(args.run_id, 123); assert.equal(args.per_page, 100);
        return cfg.duplicateJob ? [jobs[0], ...jobs] : cfg.noJob ? jobs.slice(1) : jobs;
      }};
      await publish({github, context, core: {info: () => {}}, env,
        sleep: async ms => sleeps.push(ms)});
      assert.deepEqual(states.map(s => [s.status, s.conclusion]), before);
    }
  } catch (e) {error = e.message;}
  console.log(JSON.stringify({error, source, calls, updates, reads, sleeps, states}));
})();
'''


class SourceAttestation(unittest.TestCase):
    def run_producer(self, **config):
        result = subprocess.run(['node', '-e', HARNESS, json.dumps(config)], cwd=ROOT,
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_resolves_without_checkout_or_external_execution(self):
        result = self.run_producer(resolveOnly=True, env={'CORE_REF': '--upload-pack=evil'})
        self.assertNotIn('error', result)
        self.assertEqual(result['source']['core_sha'], 'b' * 40)
        self.assertEqual(result['calls'], [
            ['-C', '/mods', 'rev-parse', '--verify', 'HEAD'],
            ['-C', '/runner/core-source-random', 'init', '-q'],
            ['-C', '/runner/core-source-random', 'fetch', '-q', '--depth', '1', '--',
             'https://github.com/daveey/hermes-agent.git', '--upload-pack=evil'],
            ['-C', '/runner/core-source-random', 'rev-parse', '--verify', 'FETCH_HEAD^{commit}']])

    def test_resolved_sources_and_attempt_bound_output_only(self):
        for event in ('workflow_dispatch', 'schedule'):
            for failed in (False, True):
                with self.subTest(event=event, failed=failed):
                    result = self.run_producer(context={'eventName': event}, failed=failed)
                    self.assertNotIn('error', result)
                    self.assertEqual(len(result['updates']), 14)
                    self.assertEqual(result['reads'], 28)
                    for update, state in zip(result['updates'], result['states']):
                        proof = json.loads(update['output']['summary'])
                        self.assertEqual(proof['source_sha'], 'a' * 40)
                        self.assertEqual((proof['run_id'], proof['run_attempt'], proof['event']), (123, 2, event))
                        sources = [{'repository': 'example/mods', 'sha': 'a' * 40}]
                        if state['name'].startswith('suites (3.14,'):
                            sources.append({'repository': 'daveey/hermes-agent', 'sha': 'b' * 40})
                        self.assertEqual(proof['tested_sources'], sources)
                        self.assertEqual(update['output']['title'], 'repopt-source-v1')
                        if failed and state['name'].startswith('suites'):
                            self.assertEqual(state['conclusion'], 'failure')

    def test_early_setup_failure_never_claims_unexecuted_core(self):
        result = self.run_producer(failed=True, setupFailed=True)
        self.assertNotIn('error', result)
        for update in result['updates']:
            proof = json.loads(update['output']['summary'])
            self.assertEqual(len(proof['tested_sources']), 1)
            self.assertEqual(proof['resolved_core_sha'], 'b' * 40)
        self.assertTrue(all(s['conclusion'] == 'failure' for s in result['states'] if s['name'].startswith('suites')))

    def test_refuses_successful_core_job_without_checkout(self):
        result = self.run_producer(setupFailed=True)
        self.assertIn('error', result)
        self.assertEqual(result['updates'], [])

    def test_refuses_unbound_inputs_and_jobs_before_any_write(self):
        cases = [
            {'context': {'eventName': 'push'}}, {'source': 'c' * 40}, {'source': 'main'},
            {'coreSha': 'main'}, {'env': {'GITHUB_RUN_ID': '124'}}, {'env': {'GITHUB_RUN_ATTEMPT': '0'}},
            {'rawSource': 'process.exit(0)'}, {'rawSource': '{}'},
            {'badSource': {'source_sha': 'c' * 40}}, {'badSource': {'run_attempt': 1}},
            {'badSource': {'run_id': 124}}, {'badSource': {'event': 'push'}},
            {'badSource': {'repository': 'other/mods'}}, {'badSource': {'core_sha': None}},
            {'noJob': True}, {'duplicateJob': True},
            {'job': {'conclusion': 'failure'}}, {'job': {'status': 'in_progress'}},
            {'job': {'head_sha': 'c' * 40}}, {'job': {'run_id': 124}}, {'job': {'name': 'other'}},
            {'job': {'check_run_url': 'https://example.com/repos/example/mods/check-runs/456'}},
            {'job': {'check_run_url': 'https://api.github.com/repos/other/mods/check-runs/456'}},
            {'job': {'check_run_url': 'https://api.github.com/repos/example/mods/check-runs/456?q=1'}},
            {'check': {'head_sha': 'c' * 40}}, {'check': {'name': 'other'}},
            {'check': {'app': {'slug': 'github-actions', 'id': 1}}},
            {'checkIndex': 13, 'check': {'name': 'other'}},
        ]
        for config in cases:
            with self.subTest(config=config):
                result = self.run_producer(**config)
                self.assertIn('error', result)
                self.assertEqual(result['updates'], [])

    def test_read_lag_is_bounded_without_rewriting(self):
        result = self.run_producer(staleReads=3)
        self.assertNotIn('error', result)
        self.assertEqual(len(result['updates']), 14)
        self.assertEqual(result['sleeps'], [1000, 2000, 4000])
        result = self.run_producer(badReadback=True)
        self.assertIn('error', result)
        self.assertEqual(result['reads'], 19)
        self.assertEqual(len(result['updates']), 1)
        self.assertEqual(result['sleeps'], [1000, 2000, 4000, 8000])
        self.assertIn('error', self.run_producer(apiError=True))

    def test_workflow_custody_and_pinned_execution(self):
        text = (ROOT / '.github/workflows/plugin-suites.yml').read_text()
        resolver, rest = text.split('  suites:', 1)
        suites, publisher = rest.split('  source-attestation:', 1)
        for segment in (resolver, suites):
            self.assertNotIn('checks: write', segment)
        self.assertIn('checks: write', publisher)
        self.assertIn("if: always() && (github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')", publisher)
        for segment in (resolver, publisher):
            self.assertIn('persist-credentials: false', segment)
            self.assertNotIn('uv sync', segment)
            self.assertNotIn('scripts/test-all --exact', segment)
        self.assertIn('needs: source-resolution', suites)
        self.assertIn('CORE_REF: ${{ needs.source-resolution.outputs.core_sha }}', suites)
        self.assertIn('test "$(git -C "$core" rev-parse HEAD)" = "$CORE_REF"', suites)
        core_step = suites.split('      - name: Check out public core (3.14 leg)', 1)[1]
        self.assertLess(core_step.index('git -C "$core" checkout'), core_step.index('[ -s suites.txt ] || exit 0'))
        self.assertIn('SOURCE_RESOLUTION: ${{ needs.source-resolution.outputs.source }}', publisher)
        self.assertNotIn('actions/download-artifact', publisher)
        self.assertNotIn('continue-on-error', text)


if __name__ == '__main__':
    unittest.main()
