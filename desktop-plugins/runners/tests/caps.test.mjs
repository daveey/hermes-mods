import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount } from './sdk-mock.mjs'
const P = await loadPlugin()
const route = { connectionId: 'scaler', targetProfile: 'default' }
const wait = () => React.act(async () => { await new Promise(r => setTimeout(r, P.SCALER_COMMIT_MS + 30)) })
async function input(el, value) {
  assert.ok(el, 'control exists')
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, String(value))
    el.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
}
const click = el => React.act(async () => { assert.ok(el, 'button exists'); el.click() })
function fixture(fail = false) {
  const calls = []
  let cap = 16, override = false, def = 16
  const body = () => ({ contract_version: 1, ok: true, default: def, overrides: override ? { 'worker-a2': cap } : {},
    slots: [{ slot: 'worker-a2', cap, override }] })
  const ctx = { rest: async (path, opts) => {
    calls.push({ path, ...opts })
    if (opts.method === 'POST') {
      if ('all' in opts.body) { def = opts.body.all; if (!override) cap = def }
      else { override = !opts.body.clear; cap = override ? opts.body.cap : def }
      if (fail) throw Error('worker unavailable')
    }
    return body()
  } }
  return { calls, client: () => (P.createCapsClient || P.createScalerClient)(ctx, { profileRoutes: async () => [route] }) }
}
const machine = name => ({ name, state: 'active', slots: 16, running: [], load: null })
const view = { at: Date.now(), gateways: { state: 'ready', machines: ['worker-a2', 'worker-a99', 'mini', 'macbook', 'vetter-hub'].map(machine) }, ci: { state: 'ready', machines: [] } }

test('caps slider release coalesces POST, reads back default and unmount cancels pending save', async () => {
  const f = fixture()
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const slider = ui.container.querySelector('[aria-label="Slots per worker"]')
    assert.ok(slider, 'slots slider exists'); assert.equal(slider.min, '1'); assert.equal(slider.max, '32')
    await input(slider, 12)
    assert.equal(f.calls.length, 1)
    await React.act(async () => { for (const t of ['pointerup', 'keyup', 'focusout']) slider.dispatchEvent(new window.Event(t, { bubbles: true })) })
    await wait()
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').map(c => c.body), [{ all: 12 }])
    assert.equal(slider.value, '12')
    assert.equal(f.calls.at(-1).method, undefined, 'GET readback after mutation')
    assert.equal(f.calls[1].path, '/v1/scaler/caps?profile=default'); assert.equal(f.calls[1].connectionId, 'scaler')
    await input(slider, 10)
    await React.act(async () => slider.dispatchEvent(new window.Event('pointerup', { bubbles: true })))
  } finally { await ui.close() }
  await wait()
  assert.equal(f.calls.filter(c => c.method === 'POST').length, 1)
})

test('only configured workers edit BUSY total; strict field validation, save, marker and reset', async () => {
  const f = fixture()
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    for (const name of ['worker-a99', 'mini', 'macbook', 'vetter-hub'])
      assert.ok(ui.container.querySelector(`[data-machine="${name}"] [aria-label^="Edit slots"]`) === null)
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    const field = row.querySelector('[aria-label="Slots for worker-a2"]')
    await input(field, 12.5)
    assert.equal(row.querySelector('[data-action="save-cap"]').disabled, true)
    await input(field, 12)
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').map(c => c.body), [{ slot: 'worker-a2', cap: 12 }])
    assert.match(row.textContent, /0\/16/, 'BUSY remains the fleet-observed count until fleet refresh')
    assert.ok(row.querySelector('[title="16 default · 12 for this worker"]'))
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await click(row.querySelector('[data-action="reset-cap"]'))
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').at(-1).body, { slot: 'worker-a2', clear: true })
    assert.match(row.textContent, /0\/16/)
  } finally { await ui.close() }
})

test('partial failure shows error, reads desired state back, never automatically retries POST', async () => {
  const f = fixture(true)
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const slider = ui.container.querySelector('[aria-label="Slots per worker"]')
    await input(slider, 12)
    await React.act(async () => slider.dispatchEvent(new window.Event('pointerup', { bubbles: true })))
    await wait(); await wait()
    assert.match(ui.container.querySelector('[role="alert"]').textContent, /worker unavailable/)
    assert.equal(f.calls.filter(c => c.method === 'POST').length, 1)
    assert.equal(f.calls.at(-1).method, undefined)
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '12')
  } finally { await ui.close() }
})

test('caps discovery validates response and refuses ambiguous owners', async () => {
  assert.equal(typeof P.createCapsClient, 'function')
  const client = P.createCapsClient({ rest: async () => ({}) }, { profileRoutes: async () => [route] })
  await assert.rejects(client.read(), /Invalid scaler response/)
  const f = fixture()
  const supported = await f.client().read()
  assert.equal(supported.route.connectionId, 'scaler')
  const response = supported.limits
  const multiple = P.createCapsClient({ rest: async () => response }, {
    profileRoutes: async () => [route, { connectionId: 'other', targetProfile: 'default' }] })
  await assert.rejects(multiple.read(), /Multiple autoscalers/)
  const unsupported = P.createCapsClient({ rest: async () => { throw Error('404: unsupported') } }, {
    profileRoutes: async () => [route] })
  assert.equal(await unsupported.read(), null)
})

test('unknown observed capacity stays unknown; desired cap is only in editor tooltip', async () => {
  const response = { contract_version: 1, ok: true, default: 16, overrides: { 'worker-a2': 12 },
    slots: [{ slot: 'worker-a2', cap: 12, override: true }] }
  const client = { read: async () => ({ route, limits: response }) }
  const unknown = structuredClone(view); unknown.gateways.machines[0].slots = null
  const ui = await mount(React.createElement(P.Panel, { view: unknown, now: Date.now(), capsClient: client }))
  try {
    const button = ui.container.querySelector('[aria-label="Edit slots for worker-a2"]')
    assert.ok(button)
    assert.equal(button.textContent, '0 ·')
    assert.equal(button.dataset.tip, '16 default · 12 for this worker', 'painted CSS tooltip, not native title only')
  } finally { await ui.close() }
})

test('a pending row POST disables slider and other writes; unmount fences late result/readback', async () => {
  const f = fixture()
  let finish, writes = 0, reads = 0
  const real = f.client()
  const client = { ...real, write: async () => { writes++; await new Promise(resolve => { finish = resolve }); return {} },
    refresh: async owner => { reads++; return real.refresh(owner) } }
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: client }))
  try {
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, true)
    assert.equal(row.querySelector('[aria-label="Edit slots for worker-a2"]').disabled, true)
    assert.equal(writes, 1)
  } finally { await ui.close() }
  await React.act(async () => finish())
  assert.equal(reads, 0, 'no post-unmount refresh')
})
