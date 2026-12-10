// Bind the existing Actions job check to the source it actually checked out.
// Do not create a second green check or alter the job's status/conclusion.
const {execFileSync} = require('node:child_process');

module.exports = async function attest({github, context, core, env = process.env, git = execFileSync}) {
  if (!['workflow_dispatch', 'schedule'].includes(context.eventName)) {
    throw new Error('source attestation is only for dispatch/schedule');
  }
  const sha = dir => git('git', ['-C', dir, 'rev-parse', '--verify', 'HEAD'], {encoding: 'utf8'}).trim();
  const source = sha(env.GITHUB_WORKSPACE);
  if (!/^[0-9a-f]{40}$/.test(source) || source !== context.sha) {
    throw new Error('resolved source differs from workflow head');
  }
  const runId = Number(env.GITHUB_RUN_ID);
  const attempt = Number(env.GITHUB_RUN_ATTEMPT);
  if (!Number.isSafeInteger(runId) || runId <= 0 || runId !== context.runId ||
      !Number.isSafeInteger(attempt) || attempt <= 0) {
    throw new Error('invalid run identity');
  }
  const testedSources = [{repository: `${context.repo.owner}/${context.repo.repo}`, sha: source}];
  if (env.HERMES_CORE_CHECKOUT) {
    const coreSha = sha(env.HERMES_CORE_CHECKOUT);
    if (!/^[0-9a-f]{40}$/.test(coreSha) || coreSha !== env.CORE_TESTED_SHA) {
      throw new Error('resolved core source changed after checkout');
    }
    testedSources.push({repository: 'daveey/hermes-agent', sha: coreSha});
  } else if (env.MATRIX_PYTHON === '3.14' && env.HAS_SUITES === '1') {
    throw new Error('missing tested core checkout');
  }
  // The attempt-specific endpoint excludes stale jobs from a previous rerun.
  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRunAttempt, {
    ...context.repo, run_id: runId, attempt_number: attempt, per_page: 100,
  });
  const matches = jobs.filter(job => job.name === env.ATTEST_JOB_NAME &&
    job.run_id === runId && job.head_sha === source);
  if (matches.length !== 1) throw new Error('current job identity is ambiguous or unavailable');
  const url = new URL(matches[0].check_run_url);
  const prefix = `/repos/${context.repo.owner}/${context.repo.repo}/check-runs/`;
  if (url.origin !== 'https://api.github.com' || !url.pathname.startsWith(prefix) ||
      !/^[1-9][0-9]*$/.test(url.pathname.slice(prefix.length)) || url.search || url.hash) {
    throw new Error('invalid job check URL');
  }
  const checkId = Number(url.pathname.slice(prefix.length));
  const {data: check} = await github.rest.checks.get({...context.repo, check_run_id: checkId});
  if (check.head_sha !== source || check.name !== env.ATTEST_JOB_NAME ||
      check.app?.slug !== 'github-actions') throw new Error('job check identity mismatch');
  const output = {title: 'repopt-source-v1', summary: JSON.stringify({
    source_sha: source, event: context.eventName, run_id: runId,
    run_attempt: attempt, tested_sources: testedSources,
  })};
  await github.rest.checks.update({...context.repo, check_run_id: checkId, output});
  const {data: updated} = await github.rest.checks.get({...context.repo, check_run_id: checkId});
  if (updated.output?.title !== output.title || updated.output?.summary !== output.summary) {
    throw new Error('source attestation readback mismatch');
  }
  core.info(`Attested ${env.ATTEST_JOB_NAME}: ${output.summary}`);
};
