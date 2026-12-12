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

function makeCtx(s, sw) {
  return {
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
}

async function openPanel(sw) {
  localStorage.clear()
  const ui = await mount(React.createElement(P.Throughput, { ctx: makeCtx(makeSeries(), sw) }))
  await ui.flush()
  await ui.click(document.querySelector('[data-slot="throughput-chip"]'))
  await ui.flush()
  return ui
}

const legend = (el) => el.querySelector('.hermes-tp-sublegend')?.textContent || ''

test('Hermes compression and Antigravity sweeper render as separate cards between Tokens and Cards', async () => {
  const ui = await openPanel(makeSweeper())
  try {
    const charts = [...document.querySelectorAll('[data-chart]')].map((el) => el.getAttribute('data-chart'))
    const tokIdx = charts.indexOf('tokens')
    const hIdx = charts.indexOf('compression')
    const aIdx = charts.indexOf('agy-sweeper')
    const cardsIdx = charts.indexOf('cards')
    assert.ok(tokIdx >= 0 && hIdx > tokIdx && aIdx > hIdx && cardsIdx > aIdx, `expected tokens < compression < agy-sweeper < cards, got ${charts.join(',')}`)
    assert.equal(charts.indexOf('sweeper'), -1, 'combined card is gone')

    // Hermes card: only Hermes series and Hermes numbers.
    const hEl = document.querySelector('[data-chart="compression"]')
    assert.match(hEl.querySelector('h3').textContent, /Hermes Compression/)
    assert.match(hEl.querySelector('[data-now="compression-headline"]').textContent, /1\.1M|1107/)
    assert.match(hEl.querySelector('[data-swkpi="compacted"]').textContent, /600k tok/)
    assert.match(hEl.querySelector('[data-swkpi="sessions"]').textContent, /14.*6 compact.*8 rotate/)
    assert.match(hEl.querySelector('[data-swkpi="hits"]').textContent, /avg 1\.5/)
    assert.match(hEl.querySelector('[data-swkpi="events"]').textContent, /^Events3in /, 'event counts are integers, not 3.0')
    assert.ok(hEl.querySelector('[data-sweeper-layer="hermes_compaction"]'))
    assert.equal(hEl.querySelector('[data-sweeper-layer="prestage_handoff"]'), null)
    assert.equal(hEl.querySelector('[data-line="sweeps"]'), null)
    assert.equal(hEl.querySelector('[data-line="agy-prestaged"]'), null)
    assert.ok(hEl.querySelector('[data-line="tokens-reclaimed"]'))
    assert.doesNotMatch(hEl.textContent, /AGY|Antigravity|Handoff|staged/i)

    // Antigravity card: only agy-sweeper series and numbers.
    const aEl = document.querySelector('[data-chart="agy-sweeper"]')
    assert.match(aEl.querySelector('h3').textContent, /Antigravity Sweeper/)
    assert.match(aEl.querySelector('[data-swkpi="status"]').textContent, /Up/)
    assert.match(aEl.querySelector('[data-swkpi="cadence"]').textContent, /every 38s/)
    assert.match(aEl.querySelector('[data-swkpi="sessions"]').textContent, /^Sessions Affected14\d+ actions in /)
    assert.doesNotMatch(aEl.querySelector('[data-swkpi="sessions"]').textContent, /\.0 actions/)
    assert.match(aEl.querySelector('[data-swkpi="hits"]').textContent, /avg 2\.4/)
    assert.equal(aEl.querySelector('[data-sweeper-down]'), null)
    assert.ok(aEl.querySelector('[data-line="sweeps"]'))
    assert.ok(aEl.querySelector('[data-line="agy-prestaged"]'))
    assert.ok(aEl.querySelector('[data-sweeper-layer="prestage_handoff"]'))
    assert.equal(aEl.querySelector('[data-sweeper-layer="hermes_compaction"]'), null)
    assert.equal(aEl.querySelector('[data-line="tokens-reclaimed"]'), null, 'no Hermes tokens leak into the AGY card')
    assert.doesNotMatch(legend(aEl), /Compact|Session rotate/)

    // Mode toggles are per card.
    await ui.click([...aEl.querySelectorAll('button')].find((b) => b.textContent === 'Tokens'))
    assert.equal(aEl.querySelector('[data-line="sweeps"]'), null)
    assert.ok(aEl.querySelector('[data-line="agy-prestaged"]'))
    assert.ok(hEl.querySelector('[data-line="tokens-reclaimed"]'), 'Hermes card unaffected')
    await ui.click([...hEl.querySelectorAll('button')].find((b) => b.textContent === 'Tokens'))
    assert.ok(hEl.querySelector('[data-sweeper-layer="hermes_compacted"]'))
    await ui.click([...hEl.querySelectorAll('button')].find((b) => b.textContent === 'Events'))
    assert.equal(hEl.querySelector('[data-line="tokens-reclaimed"]'), null)
    assert.ok(hEl.querySelector('[data-sweeper-layer="session_rotate"]'))
  } finally {
    await ui.close()
    localStorage.clear()
  }
})

test('Antigravity outage shows Down on its own card while Hermes compression keeps reporting', async () => {
  const sw = makeSweeper()
  sw.sweeps = Array(LEN).fill(0)
  for (const k of ['prestage_handoff', 'auto_resume_transient']) sw.actions[k] = Array(LEN).fill(0)
  Object.assign(sw.summary, { agy_up: false, sweeps_in_window: 0 })
  const ui = await openPanel(sw)
  try {
    const aEl = document.querySelector('[data-chart="agy-sweeper"]')
    assert.ok(aEl, 'AGY card still shown when it ran before')
    assert.match(aEl.querySelector('[data-swkpi="status"]').textContent, /Down/)
    assert.ok(aEl.querySelector('[data-sweeper-down]'))
    const hEl = document.querySelector('[data-chart="compression"]')
    assert.match(hEl.querySelector('[data-swkpi="compacted"]').textContent, /600k tok/)
    assert.equal(hEl.querySelector('[data-sweeper-down]'), null)
  } finally {
    await ui.close()
    localStorage.clear()
  }
})

test('hosts that never ran agy-sweeper show only the Hermes compression card', async () => {
  const sw = makeSweeper()
  sw.sweeps = Array(LEN).fill(0)
  for (const k of ['prestage_handoff', 'auto_resume_transient', 'completion_nudge', 'auto_rotate_session', 'model_fallback_503']) sw.actions[k] = Array(LEN).fill(0)
  sw.tokens.agy_rotated = Array(LEN).fill(0)
  sw.tokens.agy_prestaged = Array(LEN).fill(0)
  Object.assign(sw.summary, { agy_up: false, sweeps_total: 0, agy_prestaged_tokens: 0, sweeps_in_window: 0 })
  assert.equal(P.hasAgySweeper(sw), false)
  assert.equal(P.hasAgySweeper(makeSweeper()), true)
  const ui = await openPanel(sw)
  try {
    assert.ok(document.querySelector('[data-chart="compression"]'))
    assert.equal(document.querySelector('[data-chart="agy-sweeper"]'), null)
  } finally {
    await ui.close()
    localStorage.clear()
  }
})
