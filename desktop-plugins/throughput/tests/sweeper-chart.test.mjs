import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()

const END = 1764700000
const BUCKET_S = 300
const LEN = 24

function makeSeries() {
  const since = END - LEN * BUCKET_S
  return {
    now: END,
    since,
    bucket_s: BUCKET_S,
    range: '6h',
    local: 'hub',
    gateways: ['hub', 'worker-a1'],
    series: {
      tokens_io: { hub: Array(LEN).fill(900_000), 'worker-a1': Array(LEN).fill(300_000) },
      tokens_cache: { hub: null, 'worker-a1': null },
      sess_in: { hub: Array(LEN).fill(1), 'worker-a1': Array(LEN).fill(1) },
      sess_out: { hub: Array(LEN).fill(1), 'worker-a1': Array(LEN).fill(1) },
      cards_in: { hub: Array(LEN).fill(2), 'worker-a1': Array(LEN).fill(1) },
      cards_out: { hub: Array(LEN).fill(2), 'worker-a1': Array(LEN).fill(1) }
    },
    product_cards_in: { hub: Array(LEN).fill(2), 'worker-a1': Array(LEN).fill(1) },
    product_cards_out: { hub: Array(LEN).fill(2), 'worker-a1': Array(LEN).fill(1) },
    overhead_cards_in: { hub: Array(LEN).fill(0), 'worker-a1': Array(LEN).fill(0) },
    overhead_cards_out: { hub: Array(LEN).fill(0), 'worker-a1': Array(LEN).fill(0) },
    recent: {
      tokens_io: { hub: Array(15).fill(150_000), 'worker-a1': Array(15).fill(50_000) },
      cards_out: { hub: Array(15).fill(1), 'worker-a1': Array(15).fill(1) }
    },
    recent_product_cards_out: { hub: Array(15).fill(1), 'worker-a1': Array(15).fill(1) },
    product_summary: { product_cards: 72, overhead_cards: 6, overhead_ratio_pct: 7.7 },
    sweeper_api: true
  }
}

function makeSweeper() {
  const since = END - LEN * BUCKET_S
  const sweeps = Array.from({ length: LEN }, (_, i) => 8 + (i % 3))
  const prestage = Array.from({ length: LEN }, (_, i) => (i % 6 === 0 ? 2 : 0))
  const resume = Array.from({ length: LEN }, (_, i) => (i % 8 === 0 ? 1 : 0))
  const compacted = Array.from({ length: LEN }, (_, i) => (i === 5 || i === 17 ? 180_000 : 0))
  const rotated = Array.from({ length: LEN }, (_, i) => (i === 11 ? 240_000 : 0))
  const prestaged = Array.from({ length: LEN }, () => 1_210_000)
  return {
    ok: true,
    range: '6h',
    since,
    now: END,
    bucket_s: BUCKET_S,
    has_series: true,
    sweeps,
    actions: {
      prestage_handoff: prestage,
      auto_resume_transient: resume,
      completion_nudge: Array(LEN).fill(0),
      hermes_compaction: Array.from({ length: LEN }, (_, i) => (i === 5 || i === 17 ? 1 : 0)),
      session_rotate: Array.from({ length: LEN }, (_, i) => (i === 11 ? 1 : 0)),
      auto_rotate_session: Array(LEN).fill(0),
      model_fallback_503: Array(LEN).fill(0)
    },
    tokens: {
      hermes_compacted: compacted,
      hermes_rotated: rotated,
      agy_rotated: Array(LEN).fill(0),
      agy_prestaged: prestaged
    },
    summary: {
      source: 'victoriametrics',
      agy_up: true,
      sweep_interval_s: 38,
      last_sweep_duration_s: 1.2,
      sweeps_total: 1633,
      sweeps_in_window: sweeps.reduce((a, b) => a + b, 0),
      sessions_monitored: 17,
      window_reclaimed_tokens: 600_000,
      total_reclaimed_tokens: 1_107_143,
      hermes_compacted_tokens_total: 461_297,
      hermes_rotated_tokens_total: 645_846,
      agy_rotated_tokens_total: 0,
      agy_prestaged_tokens: 1_210_407,
      agy_prestaged_handoffs: 3,
      agy_sessions_affected: 14,
      hermes_compaction_sessions_affected: 6,
      hermes_rotation_sessions_affected: 8,
      agy_hits_avg: 2.4,
      agy_hits_max: 6,
      hermes_hits_avg: 1.5,
      hermes_hits_max: 3,
      compactions_total: 8,
      rotations_total: 4,
      window_actions: 9,
      grafana_uid: 'hermes-sweeper'
    }
  }
}

test('validSweeper and grafanaDashboardUrl support Sweeper & Compression payloads and Grafana UID', () => {
  const sw = makeSweeper()
  assert.equal(P.validSweeper(sw), true)
  assert.equal(P.validSweeper(null), false)
  assert.equal(P.validSweeper({ sweeps: [] }), false)
  assert.deepEqual(P.sweeperQueryKey('24h'), ['throughput', 'sweeper', '24h'])
  assert.equal(
    P.grafanaDashboardUrl('https://grafana.example.test/', P.SWEEPER_GRAFANA_UID),
    'https://grafana.example.test/d/hermes-sweeper?from=now-24h'
  )
})

test('Panel renders SweeperChart below Tokens with 4 KPI tiles, SVG lines, and mode toggle', async () => {
  localStorage.clear()
  const s = makeSeries()
  const sw = makeSweeper()
  const ctx = {
    rest: async (path) => {
      if (path.startsWith('/v1/series')) return s
      if (path.startsWith('/v1/sweeper')) return sw
      if (path.startsWith('/v1/value')) return null
      if (path.startsWith('/v1/throttle')) {
        return { percent: 0, mode: 'manual', cap_per_s: null, rate_per_s: 2000, pacing: { state: 'off' }, pools: [] }
      }
      if (path.startsWith('/v1/budget')) return { pools: {}, history: {} }
      return {}
    }
  }
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.flush()
    await ui.click(document.querySelector('[data-slot="throughput-chip"]'))
    await ui.flush()

    const charts = [...document.querySelectorAll('[data-chart]')].map((el) => el.getAttribute('data-chart'))
    const tokIdx = charts.indexOf('tokens')
    const swIdx = charts.indexOf('sweeper')
    const cardsIdx = charts.indexOf('cards')
    assert.ok(tokIdx >= 0 && swIdx > tokIdx && cardsIdx > swIdx, `expected tokens < sweeper < cards, got ${charts.join(',')}`)

    const swEl = document.querySelector('[data-chart="sweeper"]')
    assert.ok(swEl, 'SweeperChart mounted')
    assert.match(swEl.querySelector('[data-swkpi="cadence"]')?.textContent || '', /every 38s/)
    assert.match(swEl.querySelector('[data-swkpi="compacted"]')?.textContent || '', /600k tok/)
    assert.match(swEl.querySelector('[data-swkpi="sessions"]')?.textContent || '', /28/)
    assert.match(swEl.querySelector('[data-swkpi="hits"]')?.textContent || '', /avg 2\.4/)
    assert.ok(swEl.querySelector('[data-sweeper-staged]'), 'AGY pre-staged badge rendered')

    // Combined default mode draws sweeps, actions, reclaimed tokens, and AGY prestaged lines.
    assert.ok(swEl.querySelector('[data-line="sweeps"]'))
    assert.ok(swEl.querySelector('[data-line="tokens-reclaimed"]'))
    assert.ok(swEl.querySelector('[data-line="agy-prestaged"]'))
    assert.ok(swEl.querySelector('[data-sweeper-layer="prestage_handoff"]'))

    // Switch to Tokens-only mode.
    const tokBtn = [...swEl.querySelectorAll('button')].find((b) => b.textContent === 'Tokens')
    await ui.click(tokBtn)
    assert.equal(swEl.querySelector('[data-line="sweeps"]'), null)
    assert.ok(swEl.querySelector('[data-sweeper-layer="hermes_compacted"]'))
    assert.ok(swEl.querySelector('[data-line="agy-prestaged"]'))

    // Switch to Sweeps-only mode.
    const swBtn = [...swEl.querySelectorAll('button')].find((b) => b.textContent === 'Sweeps')
    await ui.click(swBtn)
    assert.ok(swEl.querySelector('[data-line="sweeps"]'))
    assert.equal(swEl.querySelector('[data-line="tokens-reclaimed"]'), null)
  } finally {
    await ui.close()
    localStorage.clear()
  }
})
