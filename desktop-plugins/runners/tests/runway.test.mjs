// Pool burn and runway beside the Min/Max worker sliders (throttle payload `burn`, from account-usage history).
import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount } from './sdk-mock.mjs'
const P = await loadPlugin()
const route = { connectionId: 'autoscaler', targetProfile: 'default' }
const limits = (over = {}) => ({ contract_version: 1, ok: true, min: 1, max: 2, active: 2, asg_max: 5, ...over })
const view = { at: Date.now(), gateways: { state: 'ready', machines: [] }, ci: { state: 'ready', machines: [] } }
const burn = {
  pools: {
    anthropic: { accounts: 10, burn_pct_per_h: 0.29, runway_h: 58.4, learning: false, stale: false, left_pct: 17.1 },
    'openai-codex': { accounts: 12, burn_pct_per_h: 0.05, runway_h: 1624, learning: false, stale: false, left_pct: 79.2 },
    'xai-oauth': { accounts: 1, burn_pct_per_h: null, runway_h: null, learning: true, stale: true, left_pct: 0 }
  },
  fleet: { tightest: 'anthropic', runway_h: 58.4 }
}
function client(result = limits()) {
  const ctx = { rest: async (path, opts) => (opts.method === 'POST' ? limits({ ...opts.body }) : result) }
  return P.createScalerClient(ctx, { profileRoutes: async () => [route] })
}

test('runwayModel: tightest burning pool and the runway projected at a worker count', () => {
  const m = P.runwayModel(burn, limits({ max: 4 }))
  assert.equal(m.tight.pool, 'anthropic')
  assert.equal(m.atMax, 58.4 * 2 / 4)
  assert.equal(m.at(1), 116.8)
  assert.equal(P.runwayModel(null, limits()), null)
  assert.equal(P.runwayModel({ pools: {} }, limits()), null)
  assert.equal(P.runwayModel(burn, limits({ active: 0 })).atMax, null) // nothing running: no basis to scale
})

test('scaler shows pool runway and the projection follows the Max slider before it is saved', async () => {
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), scalerClient: client(), burn }))
  try {
    const line = () => ui.container.querySelector('[data-slot="scaler-runway"]')
    assert.match(line().textContent, /^Pool runway: Claude 0\.29%\/h · 58h · GPT 0\.05%\/h · 67\.7d · Grok learning/)
    assert.doesNotMatch(line().textContent, /→/) // Max equals the running count: nothing to project
    const max = ui.container.querySelector('input[aria-label="Max workers"]')
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(max, '4')
      max.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    assert.match(line().textContent, /→ at 4 workers ≈ 29h Claude/)
    assert.equal(line().dataset.tight, 'false')
  } finally {
    await ui.close()
  }
})

test('a projection under a day is flagged; without burn data there is no line', async () => {
  const thin = { pools: { anthropic: { burn_pct_per_h: 2, runway_h: 30, learning: false, stale: false } } }
  let ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), scalerClient: client(limits({ max: 5 })), burn: thin }))
  try {
    const line = ui.container.querySelector('[data-slot="scaler-runway"]')
    assert.match(line.textContent, /at 5 workers ≈ 12h Claude/)
    assert.equal(line.dataset.tight, 'true')
  } finally { await ui.close() }
  ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), scalerClient: client() }))
  try {
    assert.ok(ui.container.querySelector('input[aria-label="Max workers"]'))
    assert.equal(ui.container.querySelector('[data-slot="scaler-runway"]'), null)
  } finally { await ui.close() }
})
