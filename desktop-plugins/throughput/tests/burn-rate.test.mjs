import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin(new URL('../burn-rate.js', import.meta.url))
test('CP fleet IO uses observed minutes only and never infers lane tokens', () => {
  const payload = { gateways: ['worker'], recent: { tokens_io: { worker: [null, 100, 0, 200] }, tokens_cache: { worker: [999] } } }
  assert.deepEqual(P.burnTokenRates(payload), { total: 100, partial: false })
  assert.deepEqual(P.burnTokenRates({ ...payload, recent: { tokens_io: { worker: [null] } } }), { total: null, partial: false })
})
test('monetary freshness expires cached values and rejects future or missing timestamps', () => {
  const now = Date.now(), payload = { at: new Date(now).toISOString() }
  assert.equal(P.freshSpend(payload, now), payload)
  assert.equal(P.freshSpend(payload, now + 90001), null)
  assert.equal(P.freshSpend(payload, now - 1), null)
  assert.equal(P.freshSpend({}, now), null)
})
test('burn strip preserves known zero, unknown coverage, lane and red model attribution', async () => {
  const spend = { lane_token_estimates: { one: 600 }, total: { coverage: 'complete', usd_per_hour: 0, top_card: 'card-a', top_model: 'model-a' }, lanes: [
    { lane: 'one', coverage: 'complete', usd_per_hour: 12.5, top_model: 'model-a' },
    { lane: 'two', coverage: 'incomplete', usd_per_hour: 0, top_model: 'unknown', unknown_model: true }
  ] }
  const ui = await mount(React.createElement(P.BurnRateStrip, { spend, tokens: { total: 1000, one: 600 } }))
  assert.match(ui.container.textContent, /total: 1\.0k tok\/min.*\$0.00\/hr/)
  assert.match(ui.container.textContent, /one: ~600 tok\/min.*\$12.50\/hr/)
  assert.match(ui.container.textContent, /two:.*tok\/min.*\$\/hr unknown/)
  const unknown = ui.container.querySelector('[data-burn-model="unknown"]')
  assert.ok(unknown.getAttribute('style').includes('#ef4444'))
  await ui.close()
})
