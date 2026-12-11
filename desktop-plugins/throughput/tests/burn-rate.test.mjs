import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin(new URL('../burn-rate.js', import.meta.url))
test('only canonical pool rates feed burn tokens, never CP usage estimates', () => {
  const payload = { source: 'pool_llm', total: 100, lanes: { one: 0 } }
  assert.equal(P.burnTokenRates(payload), payload)
  assert.deepEqual(P.burnTokenRates({ total: 900, source: 'cp_run_usage' }), { total: null, lanes: {} })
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
  const ui = await mount(React.createElement(P.BurnRateStrip, { spend, tokens: { total: 1000, lanes: { one: 600, poolonly: 0 } } }))
  assert.match(ui.container.textContent, /total: 1\.0k tok\/min.*\$0.00\/hr/)
  assert.match(ui.container.textContent, /one: 600 tok\/min.*\$12.50\/hr/)
  assert.match(ui.container.textContent, /two:.*tok\/min.*\$\/hr unknown/)
  const unknown = ui.container.querySelector('[data-burn-model="unknown"]')
  assert.ok(unknown.getAttribute('style').includes('#ef4444'))
  await ui.close()
})
const HUD = await loadPlugin()
test('composed HUD wires independent pool tokens and CP spend into its popover', async () => {
  const calls = []
  const at = new Date().toISOString()
  const ctx = { onEvent: () => () => {}, rest: async path => {
    calls.push(path)
    if (path === '/v1/burn-tokens') return { source: 'pool_llm', at, total: 321, lanes: { hermes: 321, product: 0 } }
    if (path === '/v1/spend') return { source: 'cp_run_usage', at, total: { coverage: 'complete', usd_per_hour: 0, top_card: 'top-card', top_model: 'model-a' }, lanes: [{ lane: 'hermes', coverage: 'incomplete', top_model: 'unknown' }] }
    if (path === '/v1/watch') return { feed: 'fixture', series: {} }
    throw Error('unavailable fixture')
  } }
  const ui = await mount(React.createElement(HUD.Throughput, { ctx, placement: 'titlebar' }))
  try {
    assert.equal(ui.container.querySelector('[data-chip-usd]').textContent, '$0.00/hr · ')
    await ui.click(ui.container.querySelector('[data-slot="throughput-chip"]'))
    const strip = document.querySelector('[data-burn-strip]')
    assert.match(strip.textContent, /total: 321 tok\/min.*\$0.00\/hr.*top-card \/ model-a/)
    assert.match(strip.textContent, /hermes: 321 tok\/min.*\$\/hr unknown/)
    assert.match(strip.textContent, /product: 0 tok\/min.*\$\/hr unknown/)
    assert.ok(calls.includes('/v1/burn-tokens') && calls.includes('/v1/spend'))
  } finally { await ui.close() }
})
