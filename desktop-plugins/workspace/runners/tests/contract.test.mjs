import test from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { once } from 'node:events'
import { React, loadPlugin, mount } from './sdk-mock.mjs'
const P = await loadPlugin()

test('primary-hub FastAPI/jsdom: canonical reasons, cache, degraded/frozen controls <3s', { timeout: 20000 }, async t => {
  const server = spawn(process.env.PYTHON || 'python3', [new URL('../../../../plugins/runners/tests/desktop_contract_server.py', import.meta.url).pathname], { stdio: ['ignore', 'pipe', 'pipe'] })
  let stderr = ''
  server.stderr.on('data', b => { stderr += b })
  t.after(() => server.kill())
  const lines = createInterface({ input: server.stdout })
  let timer
  const boot = await Promise.race([
    once(lines, 'line').then(([line]) => JSON.parse(line)),
    new Promise((_, reject) => { timer = setTimeout(() => reject(Error(`FastAPI boot failed: ${stderr}`)), 8000) })
  ]).finally(() => clearTimeout(timer))
  for (let attempt = 0; ; attempt++) {
    try { await fetch(`${boot.url}/fixture`); break }
    catch (e) { if (attempt >= 40) throw Error(`FastAPI startup: ${stderr}`, { cause: e }); await new Promise(r => setTimeout(r, 25)) }
  }
  const calls = []
  const host = { state: { gateways: { get: () => [{ id: 'local' }, { id: 'hermes-hub' }, { id: 'peer' }] } },
    profileRoutes: () => { throw Error('must not enumerate peer profiles') } }
  const ctx = { rest: async (path, opts) => {
    calls.push({ path, ...opts })
    assert.equal(opts.connectionId, 'hermes-hub')
    const response = await fetch(`${boot.url}/api/plugins/runners${path}`, {
      method: opts.method || 'GET', headers: { 'content-type': 'application/json' },
      ...(opts.body ? { body: JSON.stringify(opts.body) } : {})
    })
    const body = await response.json()
    if (!response.ok) throw Object.assign(Error(body.detail), { status: response.status })
    return body
  } }
  const transport = P.createTransport(ctx, host)
  const scalerClient = P.createScalerClient(ctx, host)
  const capsClient = P.createCapsClient(ctx, host)
  const mode = async mode => {
    const r = await fetch(`${boot.url}/fixture`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ mode }) })
    assert.equal(r.status, 200)
  }
  const start = performance.now()
  const view = await transport.poll()
  assert.equal(view.gateways.state, 'ready', stderr + JSON.stringify(view))
  assert.equal(view.gateways.machines[0].waiting, 7)
  const before = await (await fetch(`${boot.url}/fixture`)).json()
  await transport.poll({ force: true })
  const after = await (await fetch(`${boot.url}/fixture`)).json()
  assert.deepEqual(after.calls, before.calls, 'warm fleet returns cached items without CP I/O')
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), scalerClient, capsClient, throttle: after.throttle }))
  try {
    assert.equal(ui.container.querySelector('[data-reason="capability"]').textContent, 'capability: 2')
    assert.equal(ui.container.querySelector('[data-reason="lane_policy"]').textContent, 'lane_policy: 1')
    assert.ok(ui.container.querySelector('input[aria-label="Slots per worker"]'))
    assert.ok(ui.container.querySelector('input[aria-label="Min workers"]'))
    assert.ok(ui.container.querySelector('[data-slot="runners-throttle"]'))
    assert.ok(performance.now() - start < 3000)
  } finally { await ui.close() }
  for (const fault of ['degraded', 'frozen']) {
    await mode(fault)
    const started = performance.now()
    const bad = await transport.poll({ force: true })
    const ui = await mount(React.createElement(P.Panel, { view: bad, now: Date.now(), scalerClient, capsClient }))
    try {
      assert.ok(ui.container.querySelector('input[aria-label="Slots per worker"]'), fault)
      assert.ok(ui.container.querySelector('input[aria-label="Min workers"]'), fault)
      assert.ok(ui.container.querySelector('input[aria-label="Max workers"]'), fault)
      assert.match(ui.container.textContent, fault === 'frozen' ? /Cached snapshot/ : /unavailable/i)
      assert.ok(performance.now() - started < 3000, fault)
    } finally { await ui.close() }
  }
  // Enforce the renderer deadline even if IPC ignores timeoutMs. Healthy controls are independent.
  const blocked = P.createTransport({ rest: () => new Promise(() => {}) }, host, undefined, { timeoutMs: 250 })
  const began = performance.now()
  const missing = await blocked.poll()
  assert.equal(missing.gateways.state, 'unknown')
  assert.ok(performance.now() - began < 1500)
  assert.ok(calls.every(c => c.connectionId === 'hermes-hub'))
  console.log(`contract healthy render ${Math.round(performance.now() - start)}ms total (includes faults and renderer deadline)`)
})
