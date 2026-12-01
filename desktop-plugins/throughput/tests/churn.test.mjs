// Churn beside throughput: failures / retries / 429s per unit, the spike verdict, the chip's warning tint, and the
// panel's tiles (GET /v1/churn → control plane). The rest of the chip is unchanged when nothing spikes.
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, button, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const END = 1_800_000_000 - (1_800_000_000 % 60)

function series(range = '1h') {
  const n = 60
  const arr = (v) => Array.from({ length: n }, () => v)
  const rec = (v) => Array.from({ length: 15 }, () => v)
  const none = { hub: null }
  return {
    now: END, since: END - 3600, bucket_s: 60, range, local: 'hub', recent_minutes: 15, gateways: ['hub'],
    series: { tokens_io: { hub: arr(600) }, tokens_cache: { hub: arr(60) }, sess_in: none, sess_out: none,
      cards_in: { hub: arr(1) }, cards_out: { hub: arr(1) } },
    recent: { tokens_io: { hub: rec(600) }, tokens_cache: { hub: rec(60) }, sess_in: none, sess_out: none,
      cards_in: { hub: rec(1) }, cards_out: { hub: rec(1) } },
    sampled: { tokens_io: { hub: arr(1) }, tokens_cache: { hub: arr(1) }, sess_in: none, sess_out: none }
  }
}

function churn(over = {}) {
  const zero = Array.from({ length: 60 }, () => 0)
  return {
    api: 1, minutes: 60, rate_window_min: 15,
    series: { completed: zero, lease_failures: zero.map((_, i) => (i > 50 ? 1 : 0)), retries: zero, rate_limits: zero },
    recent: { completed: 1, lease_failures: 9, retries: 3, rate_limits: 6 },
    rates_per_min: { completed: 1 / 15, lease_failures: 0.6, retries: 0.2, rate_limits: 0.4 },
    error_rate_per_min: 1.2, baseline_error_rate_per_min: 0.1, failure_ratio: 0.9,
    spike: true, spike_reason: '18 failures/retries/429s in 15 min (12.0x the 6 h rate)',
    crash_loops: { count: 1, threshold: 2, cards: [{ id: 't_loop', title: 'Flaky deploy', failures: 4 }] },
    ...over
  }
}

test('churnModel: rates rescale with the unit; quiet window says so; unavailable is null', () => {
  const m = P.churnModel(churn(), 'h')
  assert.equal(m.rates.lease_failures, 36)
  assert.equal(m.errors, 72)
  assert.equal(m.spike, true)
  assert.match(m.title, /^Churn spike: 18 failures/)
  const quiet = P.churnModel(churn({ spike: false, spike_reason: null, recent: { completed: 4, lease_failures: 0, retries: 0, rate_limits: 0 }, crash_loops: { count: 0, cards: [] } }), 'm')
  assert.equal(quiet.title, 'Churn (15 min): no failures, retries or 429s')
  assert.equal(P.churnModel({ available: false, reason: 'x' }), null)
  assert.equal(P.churnModel(null), null)
  assert.ok(P.validChurn(churn()) && P.validChurn({ available: false }) && !P.validChurn({ series: {} }))
})

function ctxFor(churnBody) {
  const calls = []
  return { calls, rest: async (path) => {
    calls.push(path)
    if (path.startsWith('/v1/churn')) return churnBody
    if (path.startsWith('/v1/series')) return series(new URL('http://x' + path).searchParams.get('range'))
    if (path.startsWith('/v1/throttle')) return { percent: 0, cap_per_s: null, rate_per_s: 10, pools: [], gateways: [] }
    return { has_data: false }
  } }
}

test('a churn spike tints the chip and adds err/m beside cards/m; the panel shows the three rates', async () => {
  localStorage.setItem(P.STORE_KEY, JSON.stringify({ unit: 'm', range: '1h', cache: false }))
  const ctx = ctxFor(churn())
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    assert.ok(ctx.calls.includes('/v1/churn?minutes=60'))
    const chip = button('Show throughput')
    assert.equal(chip.dataset.churn, 'spike')
    assert.match(chip.textContent, /cards\/m 1\.2 err\/m/)
    assert.match(chip.getAttribute('title'), /Churn spike: 18 failures/)
    await ui.click(chip)
    const panel = document.querySelector('[data-slot="throughput-churn"]')
    assert.equal(panel.dataset.spike, 'true')
    const big = (k) => panel.querySelector(`[data-tile="${k}"] .hermes-tp-tbig`).textContent
    assert.deepEqual([big('lease_failures'), big('retries'), big('rate_limits')], ['0.60/m', '0.20/m', '0.40/m'])
    assert.match(panel.textContent, /1 crash-looping: Flaky deploy \(4×\)/)
  } finally {
    await ui.close()
    localStorage.clear()
  }
})

test('no spike: chip keeps its old text and no tint; an unreachable control plane says so in the panel only', async () => {
  localStorage.setItem(P.STORE_KEY, JSON.stringify({ unit: 'm', range: '1h', cache: false }))
  for (const body of [churn({ spike: false, spike_reason: null }), { available: false, reason: 'control plane unreachable: OSError' }]) {
    const ui = await mount(React.createElement(P.Throughput, { ctx: ctxFor(body) }))
    try {
      const chip = button('Show throughput')
      assert.equal(chip.dataset.churn, 'ok')
      assert.doesNotMatch(chip.textContent, /err\//)
      await ui.click(chip)
      const panel = document.querySelector('[data-slot="throughput-churn"]')
      if (body.available === false) assert.match(panel.textContent, /unavailable: control plane unreachable/)
      else assert.equal(panel.dataset.spike, 'false')
    } finally {
      await ui.close()
    }
  }
  localStorage.clear()
})
