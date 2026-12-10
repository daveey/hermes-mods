// Trusted workflow orchestration is the authority for what commands run. Resolve
// immutable inputs before external setup/tests; never accept suite-written proof.
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const SHA = /^[0-9a-f]{40}$/;
const MATRIX = ['3.11', '3.14'].flatMap(py => [1,2,3,4,5,6].map(n => `suites (${py}, ${n})`));
const NAMES = ['source-resolution', ...MATRIX, 'source-attestation'];
const CORE_STEP = 'Check out public core (3.14 leg)';

function validate(source, context, env) {
  if (!source || source.source_sha !== context.sha || !SHA.test(source.source_sha) ||
      source.repository !== `${context.repo.owner}/${context.repo.repo}` ||
      source.event !== context.eventName || source.run_id !== context.runId ||
      !Number.isSafeInteger(source.run_id) || source.run_id <= 0 ||
      source.run_attempt !== Number(env.GITHUB_RUN_ATTEMPT) ||
      !Number.isSafeInteger(source.run_attempt) || source.run_attempt <= 0 ||
      !SHA.test(source.core_sha)) throw new Error('invalid resolved source/run identity');
}

function resolve({context, env = process.env, git = execFileSync, temp = fs.mkdtempSync}) {
  const run = args => git('git', args, {encoding: 'utf8'}).trim();
  const dir = temp(path.join(env.RUNNER_TEMP, 'core-source-'));
  const source = {repository: `${context.repo.owner}/${context.repo.repo}`,
    source_sha: run(['-C', env.GITHUB_WORKSPACE, 'rev-parse', '--verify', 'HEAD']),
    event: context.eventName, run_id: Number(env.GITHUB_RUN_ID),
    run_attempt: Number(env.GITHUB_RUN_ATTEMPT)};
  // Fetch objects only: no checkout, dependency installation or external code.
  run(['-C', dir, 'init', '-q']);
  run(['-C', dir, 'fetch', '-q', '--depth', '1', '--',
    'https://github.com/daveey/hermes-agent.git', env.CORE_REF]);
  source.core_sha = run(['-C', dir, 'rev-parse', '--verify', 'FETCH_HEAD^{commit}']);
  validate(source, context, env);
  return source;
}

async function publish({github, context, core, env = process.env,
  sleep = ms => new Promise(resolve => setTimeout(resolve, ms))}) {
  if (!['workflow_dispatch', 'schedule'].includes(context.eventName)) throw new Error('unsupported event');
  const source = JSON.parse(env.SOURCE_RESOLUTION);
  validate(source, context, env);
  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRunAttempt, {
    ...context.repo, run_id: context.runId, attempt_number: Number(env.GITHUB_RUN_ATTEMPT), per_page: 100,
  });
  // Validate the entire inventory before the first write. Attempt-specific API
  // identities, not check names alone, select the existing Actions checks.
  const targets = [];
  for (const name of NAMES) {
    const matches = jobs.filter(job => job.name === name &&
      job.run_id === context.runId && job.head_sha === context.sha);
    if (matches.length !== 1) throw new Error('current job identity is ambiguous or unavailable');
    const job = matches[0];
    if (name !== 'source-attestation' && job.status !== 'completed') throw new Error('unfinished source job');
    if (name === 'source-resolution' && job.conclusion !== 'success') throw new Error('source resolution failed');
    const coreSteps = (job.steps || []).filter(step => step.name === CORE_STEP);
    const coreResolved = coreSteps.length === 1 && coreSteps[0].conclusion === 'success';
    if (name.startsWith('suites (3.14,') && job.conclusion === 'success' && !coreResolved) {
      throw new Error('successful core job lacks resolved checkout');
    }
    const url = new URL(job.check_run_url);
    const prefix = `/repos/${context.repo.owner}/${context.repo.repo}/check-runs/`;
    const id = Number(url.pathname.slice(prefix.length));
    if (url.origin !== 'https://api.github.com' || !url.pathname.startsWith(prefix) ||
        !/^[1-9][0-9]*$/.test(url.pathname.slice(prefix.length)) || !Number.isSafeInteger(id) || url.search || url.hash) {
      throw new Error('invalid job check URL');
    }
    const {data: check} = await github.rest.checks.get({...context.repo, check_run_id: id});
    if (check.head_sha !== context.sha || check.name !== name || check.app?.slug !== 'github-actions' ||
        check.app?.id !== 15368) throw new Error('job check identity mismatch');
    const proof = {source_sha: source.source_sha, event: source.event,
      run_id: source.run_id, run_attempt: source.run_attempt,
      tested_sources: [{repository: source.repository, sha: source.source_sha}]};
    if (name.startsWith('suites (3.14,') && coreResolved) {
      proof.tested_sources.push({repository: 'daveey/hermes-agent', sha: source.core_sha});
    }
    // Setup-failed jobs keep their real failure and do not claim a core checkout
    // that never succeeded. Resolved inputs remain diagnostic, not a green vote.
    proof.resolved_core_sha = source.core_sha;
    targets.push({id, proof});
  }
  if (new Set(targets.map(t => t.id)).size !== NAMES.length) throw new Error('duplicate job check identity');
  for (const {id, proof} of targets) {
    const output = {title: 'repopt-source-v1', summary: JSON.stringify(proof)};
    // Output only: never change the genuine Actions status or conclusion.
    await github.rest.checks.update({...context.repo, check_run_id: id, output});
    let verified = false;
    for (const delay of [0, 1000, 2000, 4000, 8000]) {
      if (delay) await sleep(delay);
      const {data: updated} = await github.rest.checks.get({...context.repo, check_run_id: id});
      if (updated.output?.title === output.title && updated.output?.summary === output.summary) {
        verified = true;
        break;
      }
    }
    if (!verified) throw new Error('source attestation readback mismatch');
    core.info(`Attested check ${id}: ${output.summary}`);
  }
}
module.exports = {resolve, publish};
