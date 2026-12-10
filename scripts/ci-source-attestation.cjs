// Actions tested-source producer. Test jobs capture identities without check-write
// authority; a separate job parses their data and updates existing check output.
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const SHA = /^[0-9a-f]{40}$/;
const MATRIX = ['3.11', '3.14'].flatMap(py => [1,2,3,4,5,6].map(n => `suites (${py}, ${n})`));

function validate(proof, context, env) {
  if (!['workflow_dispatch', 'schedule'].includes(context.eventName) ||
      !proof || proof.source_sha !== context.sha || !SHA.test(proof.source_sha) ||
      proof.event !== context.eventName || proof.run_id !== context.runId ||
      !Number.isSafeInteger(proof.run_id) || proof.run_id <= 0 ||
      proof.run_attempt !== Number(env.GITHUB_RUN_ATTEMPT) ||
      !Number.isSafeInteger(proof.run_attempt) || proof.run_attempt <= 0) {
    throw new Error('invalid tested-source run identity');
  }
  const sources = proof.tested_sources;
  const repo = `${context.repo.owner}/${context.repo.repo}`;
  if (!Array.isArray(sources) || ![1,2].includes(sources.length) ||
      sources[0].repository !== repo || sources[0].sha !== proof.source_sha ||
      (sources.length === 2 && (sources[1].repository !== 'daveey/hermes-agent' || !SHA.test(sources[1].sha)))) {
    throw new Error('invalid resolved source inventory');
  }
}

function capture({context, env = process.env, git = execFileSync}) {
  const sha = dir => git('git', ['-C', dir, 'rev-parse', '--verify', 'HEAD'], {encoding: 'utf8'}).trim();
  const source = sha(env.GITHUB_WORKSPACE);
  const proof = {source_sha: source, event: context.eventName,
    run_id: Number(env.GITHUB_RUN_ID), run_attempt: Number(env.GITHUB_RUN_ATTEMPT),
    job_name: env.ATTEST_JOB_NAME,
    tested_sources: [{repository: `${context.repo.owner}/${context.repo.repo}`, sha: source}]};
  if (!MATRIX.includes(proof.job_name) && proof.job_name !== 'source-attestation') throw new Error('invalid job name');
  if (env.HERMES_CORE_CHECKOUT) {
    const coreSha = sha(env.HERMES_CORE_CHECKOUT);
    if (!SHA.test(coreSha) || coreSha !== env.CORE_TESTED_SHA) throw new Error('resolved core source changed after checkout');
    proof.tested_sources.push({repository: 'daveey/hermes-agent', sha: coreSha});
  } else if (env.MATRIX_PYTHON === '3.14' && env.HAS_SUITES === '1') {
    throw new Error('missing tested core checkout');
  }
  validate(proof, context, env);
  return proof;
}

async function publish({github, context, core, env = process.env, proofs,
  sleep = ms => new Promise(resolve => setTimeout(resolve, ms))}) {
  const names = proofs.map(p => p.job_name);
  const expected = [...MATRIX, 'source-attestation'];
  if (names.length !== expected.length || new Set(names).size !== names.length ||
      expected.some(name => !names.includes(name))) throw new Error('incomplete or duplicate source inventory');
  for (const proof of proofs) validate(proof, context, env);
  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRunAttempt, {
    ...context.repo, run_id: context.runId, attempt_number: Number(env.GITHUB_RUN_ATTEMPT), per_page: 100,
  });
  for (const proof of proofs) {
    const matches = jobs.filter(job => job.name === proof.job_name &&
      job.run_id === context.runId && job.head_sha === context.sha);
    if (matches.length !== 1) throw new Error('current job identity is ambiguous or unavailable');
    const url = new URL(matches[0].check_run_url);
    const prefix = `/repos/${context.repo.owner}/${context.repo.repo}/check-runs/`;
    const id = Number(url.pathname.slice(prefix.length));
    if (url.origin !== 'https://api.github.com' || !url.pathname.startsWith(prefix) ||
        !/^[1-9][0-9]*$/.test(url.pathname.slice(prefix.length)) || !Number.isSafeInteger(id) || url.search || url.hash) {
      throw new Error('invalid job check URL');
    }
    const {data: check} = await github.rest.checks.get({...context.repo, check_run_id: id});
    if (check.head_sha !== context.sha || check.name !== proof.job_name || check.app?.slug !== 'github-actions') {
      throw new Error('job check identity mismatch');
    }
    const output = {title: 'repopt-source-v1', summary: JSON.stringify(proof)};
    // Output only: preserve genuine Actions status/conclusion, including failures.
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
    core.info(`Attested ${proof.job_name}: ${output.summary}`);
  }
}

// Files are JSON data only; never import or execute downloaded test artifacts.
function readProofs(dir) {
  return fs.readdirSync(dir).map(name => {
    if (!/^source-(3\.11|3\.14)-[1-6]\.json$/.test(name)) throw new Error('unexpected proof artifact');
    const file = path.join(dir, name);
    if (!fs.lstatSync(file).isFile() || fs.statSync(file).size > 4096) throw new Error('invalid proof file');
    const proof = JSON.parse(fs.readFileSync(file, 'utf8'));
    const match = /^source-(3\.11|3\.14)-([1-6])\.json$/.exec(name);
    if (proof.job_name !== `suites (${match[1]}, ${match[2]})`) throw new Error('artifact job identity mismatch');
    return proof;
  });
}
module.exports = {capture, publish, readProofs};
