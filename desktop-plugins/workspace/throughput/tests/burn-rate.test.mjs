import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin(new URL('../burn-rate.js', import.meta.url))
test('only CP run observations feed burn tokens, never pool-local rates', () => {
  const payload = { source: 'cp_run_usage', total: null, observed_total: 100, lanes: { one: null } }
  assert.equal(P.burnTokenRates(payload), payload)
  assert.deepEqual(P.burnTokenRates({ total: 900, source: 'pool_llm' }), { total: null, lanes: {} })
})
test('monetary freshness expires cached values and rejects future or missing timestamps', () => {
  const now = Date.now(), payload = { at: new Date(now).toISOString() }
  assert.equal(P.freshSpend(payload, now), payload)
  assert.equal(P.freshSpend(payload, now + 90001), null)
  assert.equal(P.freshSpend(payload, now - 1), null)
  assert.equal(P.freshSpend({}, now), null)
})
test('compact burn table preserves zero, lower bounds, unknowns and truncated attribution; sorts lanes', async () => {
  const card = 't_' + 'a'.repeat(60)
  const spend = { total: { coverage: 'complete', usd_per_hour: 0 }, lanes: [
    { lane: 'one', coverage: 'complete', usd_per_hour: 12.5, top_card: card, top_model: 'class:standard' },
    { lane: 'two', coverage: 'incomplete', usd_per_hour: 0, top_model: 'unknown', unknown_model: true }
  ] }
  const ui = await mount(React.createElement(P.BurnRateTable, { spend, tokens: { total: 1000, coverage: 'partial', lanes: { one: 600, two: 900, poolonly: 0 }, lane_coverage: { one: 'partial' }, unattributed_tokens_per_min: 20 } }))
  try {
    const cells = lane => [...ui.container.querySelector(`[data-burn-lane="${lane}"]`).children].map(el => el.textContent)
    assert.deepEqual(cells('total').slice(0, 3), ['total', '≥1.0k', '$0.00'])
    assert.deepEqual(cells('one'), ['one', '≥600', '$12.50', card, 'class:standard'])
    assert.deepEqual(cells('two').slice(0, 3), ['two', '900', '–'])
    assert.equal(cells('poolonly')[1], '0')
    const attribution = ui.container.querySelector('[title="' + card + '"]')
    assert.ok(attribution.classList.contains('hermes-tp-burn-truncate'))
    assert.equal(ui.container.querySelector('[data-burn-model="unknown"]').getAttribute('style'), null)
    assert.match(ui.container.querySelector('[data-burn-unattributed]').textContent, /20 tok\/min/)
    const order = () => [...ui.container.querySelectorAll('[data-burn-lane]')].map(el => el.dataset.burnLane)
    assert.deepEqual(order(), ['total', 'two', 'one', 'poolonly'])
    await ui.click(ui.container.querySelector('thead th:nth-child(2) button'))
    assert.deepEqual(order(), ['total', 'poolonly', 'one', 'two'])
    await ui.click(ui.container.querySelector('thead th:nth-child(3) button'))
    assert.deepEqual(order(), ['total', 'one', 'poolonly', 'two'])
    await ui.click(ui.container.querySelector('thead th:first-child button'))
    assert.deepEqual(order(), ['total', 'one', 'poolonly', 'two'])
    assert.equal(ui.container.querySelector('thead th').getAttribute('aria-sort'), 'ascending')
  } finally { await ui.close() }
})
const HUD = await loadPlugin()
function series() {
  const now = Math.floor(Date.now() / 1000)
  return { now, since: now - 3600, bucket_s: 60, range: '1h', local: 'hub', recent_minutes: 15, gateways: ['hub'],
    series: Object.fromEntries(['tokens_io', 'tokens_cache', 'cards_in', 'cards_out', 'sess_in', 'sess_out'].map(key => [key, { hub: Array(60).fill(0) }])), recent: {} }
}
function context(coverage = 'complete') {
  const at = new Date().toISOString()
  return { onEvent: () => () => {}, rest: async path => {
    if (path === '/v1/burn-tokens') return { source: 'cp_run_usage', at, window_seconds: 300, freshness: 'fresh', total: 321, coverage: 'partial', lane_coverage: { hermes: 'partial' }, lanes: { hermes: 123, product: null } }
    if (path === '/v1/spend') return { source: 'cp_run_usage', at, total: { coverage, usd_per_hour: 0, top_card: 'top-card', top_model: 'model-a' }, lanes: [{ lane: 'hermes', coverage: 'incomplete', top_model: 'unknown' }] }
    if (path === '/v1/watch') return { feed: 'fixture', series: {} }
    if (path.startsWith('/v1/series?') && !path.includes('by=model')) return series()
    throw Error('unavailable fixture')
  } }
}
test('popover opens at Panel header/tabs; CP rows appear only inside Breakdowns', async () => {
  localStorage.clear()
  const ui = await mount(React.createElement(HUD.Throughput, { ctx: context(), placement: 'titlebar' }))
  try {
    assert.equal(ui.container.querySelector('[data-chip-usd]').textContent, '$0.00/hr · ')
    await ui.click(ui.container.querySelector('[data-slot="throughput-chip"]'))
    const popover = document.querySelector('.hermes-tp-popover')
    assert.ok(popover.firstElementChild.classList.contains('hermes-tp'))
    assert.ok(popover.firstElementChild.firstElementChild.classList.contains('hermes-tp-top'))
    assert.equal(popover.querySelector('h2').textContent, 'Efficiency & Throughput')
    assert.equal(popover.querySelector('[data-burn-lane]'), null)
    assert.equal(popover.querySelector('[data-burn-strip]'), null)
    await ui.click(popover.querySelector('[data-tab="breakdowns"]'))
    const table = popover.querySelector('#hermes-tp-panel-breakdowns [data-table="burn-rates"]')
    assert.ok(table)
    assert.equal(table.querySelector('[data-burn-lane="total"] td').textContent, '≥321')
    assert.equal(table.querySelector('[data-burn-lane="hermes"] td').textContent, '≥123')
    assert.equal(table.querySelector('[data-burn-lane="product"] td').textContent, '–')
    assert.match(table.textContent, /CP card-run observations.*5-minute window/)
    await ui.click(popover.querySelector('[data-tab="overview"]'))
    assert.equal(popover.querySelector('[data-burn-lane]'), null)
  } finally { await ui.close() }
})
test('titlebar chip omits incomplete monetary coverage instead of unknown noise', async () => {
  const ui = await mount(React.createElement(HUD.Throughput, { ctx: context('incomplete'), placement: 'titlebar' }))
  try {
    assert.equal(ui.container.querySelector('[data-chip-usd]').textContent, '')
    assert.doesNotMatch(ui.container.textContent, /\$\/hr unknown/)
  } finally { await ui.close() }
})
