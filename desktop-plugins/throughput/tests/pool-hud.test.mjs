// Pool counters are fleet-wide; gateway filters only attribute activity, never pool tokens.
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const { computeWindowScorecard } = await import('../efficiency.js')

test('window scorecard preserves unknown peak and refuses legacy value/token fallback', () => {
  for (const tok of [null, 0, 600]) {
    const p = payload()
    p.series.tokens_io.pool = values(tok)
    const eff = {
      len: 5, bs: 60, tokIo: values(tok), tokShown: values(tok),
      tokRateTotal: values(tok), prodOut: [0, 0, 0, 0, 1], overOut: [0, 0, 0, 0, 0],
      hasValue: true, valPos: [0, 0, 0, 0, 6], valNeg: [0, 0, 0, 0, 0], valNet: [0, 0, 0, 0, 6]
    }
    const score = computeWindowScorecard(p, { summary: { val_per_mtok: 999 } }, p.gateways, view, eff)
    assert.equal(score.peakTokRate, tok)
    assert.equal(score.valPerMtok, tok > 0 ? 10000 : null)
  }
})
test('fleet chip never revives legacy value/token ratios, including outage, zero and positive tokens', () => {
  for (const tok of [null, 0, 600]) {
    const p = payload()
    p.series.tokens_io.pool = values(tok)
    p.recent.tokens_io.pool = values(tok)
    p.value_summary = { has_data: true, rate_per_min: 6, val_per_mtok: 999 }
    p.product_summary = { val_per_mtok: 888 }
    assert.equal(P.chipNumbers(p, view).valPerMtok, null)
    delete p.value_summary.val_per_mtok
    assert.equal(P.chipNumbers(p, view).valPerMtok, null)
    delete p.token_scope
    assert.equal(P.chipNumbers(p, view).valPerMtok, 888)
  }
})
const view = { unit: 'm', range: '1h', cache: false, by: 'gateway' }
const values = (last) => [null, null, null, null, last]
function payload() {
  return {
    now: 1800000000, since: 1800000000 - 300, bucket_s: 60,
    token_scope: 'fleet', token_groups: ['pool'], by: 'gateway',
    gateways: ['hub', 'worker'],
    series: {
      tokens_io: { pool: values(600) }, tokens_cache: { pool: values(900) },
      cards_in: { hub: values(0), worker: values(1) },
      cards_out: { hub: values(0), worker: values(1) },
      sess_in: { hub: values(2), worker: values(3) },
      sess_out: { hub: values(0), worker: values(0) }
    },
    recent: {
      tokens_io: { pool: values(600) }, tokens_cache: { pool: values(900) },
      cards_out: { hub: values(0), worker: values(1) },
      sess_in: { hub: values(2), worker: values(3) }
    }
  }
}

function Panel({ p }) {
  const [filter, setFilter] = React.useState({ solo: null, hidden: [] })
  return React.createElement(P.Panel, { payload: p, frame: p, view, setView: () => {}, filter, setFilter })
}

test('fleet pool chart and grouping label stay fleet-wide while gateway filters retain activity', async () => {
  const p = payload()
  const ui = await mount(React.createElement(Panel, { p }))
  try {
    const tokenChart = () => ui.container.querySelector('[data-chart="tokens"]')
    assert.equal(tokenChart().querySelector('h3').textContent, 'Fleet pool tokens')
    assert.equal(tokenChart().querySelector('[data-now="tokens"]').textContent, '600')
    assert.ok(tokenChart().querySelector('path[data-gw="pool"]'))
    assert.equal(tokenChart().querySelector('path[data-gw="hub"]'), null)
    assert.match(tokenChart().textContent, /scraper hosts do not identify caller gateways/)
    assert.match(tokenChart().querySelector('[aria-label="Token grouping"]').textContent, /fleet pool/)
    assert.equal(ui.container.querySelector('[data-now="sess_in"]').textContent, '5.0')

    await ui.click(ui.container.querySelector('button[data-gw="hub"]'))
    assert.equal(tokenChart().querySelector('[data-now="tokens"]').textContent, '\u2013')
    assert.equal(tokenChart().querySelector('path[data-gw="pool"]'), null)
    assert.match(tokenChart().textContent, /peak \u2013/)
    assert.match(tokenChart().textContent, /Select All gateways.*unknown, not zero/)
    assert.equal(ui.container.querySelector('[data-now="sess_in"]').textContent, '2.0')
    assert.equal(ui.container.querySelector('[data-now="cards_out"]').textContent, '0')

    await ui.click(ui.container.querySelector('button[data-gw="all"]'))
    assert.equal(tokenChart().querySelector('[data-now="tokens"]').textContent, '600')
    assert.equal(ui.container.querySelector('[data-now="cards_out"]').textContent, '1.0')
  } finally { await ui.close() }
})

test('missing pool telemetry renders unknown peak/rate; an observed zero renders zero', async () => {
  for (const [last, expected] of [[null, '\u2013'], [0, '0']]) {
    const p = payload()
    p.series.tokens_io.pool = values(last)
    p.recent.tokens_io.pool = values(last)
    const ui = await mount(React.createElement(Panel, { p }))
    try {
      const chart = ui.container.querySelector('[data-chart="tokens"]')
      assert.equal(chart.querySelector('[data-now="tokens"]').textContent, expected)
      assert.ok(chart.textContent.includes(`peak ${expected}`))
      assert.deepEqual(P.chipNumbers(p, view).tokUnknown, [])
      assert.equal(P.fmtTok(P.chipNumbers(p, view)), last == null ? '\u2014' : '0')
    } finally { await ui.close() }
  }
})

test('model breakdown keeps missing tokens/rates/share distinct from an observed zero and uses cache union coverage', () => {
  const model = {
    token_scope: 'fleet', by: 'model', models: ['missing', 'zero', 'cache'], bucket_s: 3600,
    series: { tokens_io: { missing: [null], zero: [0], cache: [null] }, tokens_cache: { cache: [900] } },
    sampled: { tokens_io: { missing: [0], zero: [1], cache: [0] }, tokens_cache: { cache: [1] }, tokens: { cache: [1] } }
  }
  const rows = P.computeModelBreakdown(model, view)
  assert.deepEqual(rows.map(r => r.model), ['zero', 'cache', 'missing'])
  assert.deepEqual(rows.find(r => r.model === 'missing'), { model: 'missing', tokens: null, avgRate: null, peakRate: null, sharePct: null })
  assert.deepEqual(rows.find(r => r.model === 'zero'), { model: 'zero', tokens: 0, avgRate: 0, peakRate: 0, sharePct: 0 })
  const cached = P.computeModelBreakdown(model, { ...view, cache: true }).find(r => r.model === 'cache')
  assert.deepEqual(cached, { model: 'cache', tokens: 900, avgRate: 900, peakRate: 900, sharePct: 100 })
})
