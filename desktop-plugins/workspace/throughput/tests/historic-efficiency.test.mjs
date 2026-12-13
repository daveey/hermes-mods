import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()

const END = 1764700000
const BUCKET_S = 300
const LEN = 24 // 2h of 5m buckets (or 6h shape)

test('objective scorecard metrics preserve zero and unknown values without sampled/cache denominators', async () => {
  const s = { ...makeSeries(), waste_token_share_pct: 40, merged_prs_per_mtok: 2 }
  const v = { ...makeValue(s), waste_token_share_pct: 0, merged_prs_per_mtok: 0 }
  const view = { range: '6h', unit: 'm', cache: true }
  const sc = P.computeWindowScorecard(s, v, s.gateways, view)
  assert.equal(sc.wasteTokenSharePct, 0)
  assert.equal(sc.mergedPrsPerMtok, 0)
  const ui = await mount(React.createElement(P.Scorecard, { scorecard: sc }))
  try {
    assert.match(ui.container.querySelector('[data-kpi="waste"]').textContent, /Classified run token share %↓0%CP whole runs intersecting 6h/)
    assert.match(ui.container.querySelector('[data-kpi="merged-prs"]').textContent, /Merged PRs \/ Mtok↑0/)
    assert.equal(ui.container.querySelector('[data-kpi="waste"] .is-pos').textContent, '↓')
    assert.equal(ui.container.querySelector('[data-kpi="merged-prs"] .is-pos').textContent, '↑')
  } finally { await ui.close() }
  const unavailable = { ...v, waste_token_share_pct: null, merged_prs_per_mtok: NaN }
  assert.equal(P.computeWindowScorecard(s, unavailable, s.gateways, view).wasteTokenSharePct, null)
  assert.equal(P.computeWindowScorecard(s, unavailable, s.gateways, view).mergedPrsPerMtok, null)
  assert.equal(P.computeWindowScorecard(s, v, ['hub'], view).wasteTokenSharePct, null)
  assert.equal(P.computeWindowScorecard(s, null, s.gateways, view).wasteTokenSharePct, 40)
  assert.equal(P.computeWindowScorecard(makeSeries(), null, s.gateways, view).mergedPrsPerMtok, null)
})

function makeSeries(overrides = {}) {
  const since = END - LEN * BUCKET_S
  // First half: 1M tok/bucket, 1 prod card, 1 meta card.
  // Second half: 1M tok/bucket, 3 prod cards, 1 meta card (higher efficiency!).
  const hubTok = Array.from({ length: LEN }, () => 1_000_000)
  const w1Tok = Array.from({ length: LEN }, () => 500_000)
  const hubProd = Array.from({ length: LEN }, (_, i) => (i < LEN / 2 ? 1 : 3))
  const w1Prod = Array.from({ length: LEN }, (_, i) => (i < LEN / 2 ? 1 : 2))
  const hubOver = Array.from({ length: LEN }, () => 1)
  const w1Over = Array.from({ length: LEN }, () => 0)
  return {
    now: END,
    since,
    bucket_s: BUCKET_S,
    range: '6h',
    local: 'hub',
    gateways: ['hub', 'worker-a1', 'unreported'],
    series: {
      tokens_io: { hub: hubTok, 'worker-a1': w1Tok, unreported: null },
      tokens_cache: { hub: null, 'worker-a1': null, unreported: null },
      sess_in: { hub: Array(LEN).fill(1), 'worker-a1': Array(LEN).fill(1), unreported: null },
      sess_out: { hub: Array(LEN).fill(1), 'worker-a1': Array(LEN).fill(1), unreported: null },
      cards_in: { hub: Array(LEN).fill(2), 'worker-a1': Array(LEN).fill(1), unreported: Array(LEN).fill(0) },
      cards_out: { hub: hubProd.map((v, i) => v + hubOver[i]), 'worker-a1': w1Prod, unreported: Array(LEN).fill(0) }
    },
    product_cards_in: { hub: hubProd, 'worker-a1': w1Prod, unreported: Array(LEN).fill(0) },
    product_cards_out: { hub: hubProd, 'worker-a1': w1Prod, unreported: Array(LEN).fill(0) },
    overhead_cards_in: { hub: hubOver, 'worker-a1': w1Over, unreported: Array(LEN).fill(0) },
    overhead_cards_out: { hub: hubOver, 'worker-a1': w1Over, unreported: Array(LEN).fill(0) },
    recent: {
      tokens_io: { hub: Array(15).fill(200_000), 'worker-a1': Array(15).fill(100_000), unreported: null },
      cards_out: { hub: Array(15).fill(1), 'worker-a1': Array(15).fill(1), unreported: Array(15).fill(0) }
    },
    recent_product_cards_out: { hub: Array(15).fill(1), 'worker-a1': Array(15).fill(1), unreported: Array(15).fill(0) },
    product_summary: { product_cards: 84, overhead_cards: 24, overhead_ratio_pct: 22.2 },
    value_summary: { has_data: true, rate_per_min: 0.5, val_per_mtok: 2.5, spark: Array(24).fill(0.5) },
    ...overrides
  }
}

function makeValue(series) {
  // Offset value since by +60s just like value_series.py does, to verify timestamp alignment!
  const since = series.since + 60
  const hubPos = Array.from({ length: LEN }, (_, i) => (i < LEN / 2 ? 1.5 : 4.5))
  const w1Pos = Array.from({ length: LEN }, (_, i) => (i < LEN / 2 ? 0.5 : 1.5))
  const negZero = Array(LEN).fill(0)
  const net = hubPos.map((v, i) => v + w1Pos[i])
  const cum = []
  let acc = 0
  for (const v of net) { acc += v; cum.push(acc) }
  return {
    now: series.now + 60,
    since,
    bucket_s: BUCKET_S,
    range: '6h',
    rolling_min: 60,
    gateways: ['hub', 'worker-a1', 'unreported'],
    pos: { hub: hubPos, 'worker-a1': w1Pos, unreported: negZero },
    neg: { hub: negZero, 'worker-a1': negZero, unreported: negZero },
    net,
    net_rate_per_min: Array(LEN).fill(0.5),
    cum,
    ticks: [
      { id: 'ev-1', t: series.since + 5 * BUCKET_S, delta: 4.5, raw_score: 4.5, kind: 'settled', item_id: 'card:c1', gw: 'hub', title: 'Ship historic efficiency panel', rationale: 'Directly improves fleet visibility' },
      { id: 'ev-2', t: series.since + 18 * BUCKET_S, delta: -1.5, raw_score: 1.5, kind: 'rework', item_id: 'card:c2', gw: 'worker-a1', title: 'Retry flaky build', rationale: 'Rework penalty' }
    ],
    summary: { gross: acc, lost: 0, net: acc, rate_per_min: 0.5, val_per_mtok: 2.67, scored_items: 12, avg_score: 4.1, product_cards: 84, overhead_cards: 24, overhead_ratio_pct: 22.2 }
  }
}

function makeModels(series) {
  return {
    ...series,
    by: 'model',
    models: ['gpt-5.1-sol', 'claude-sonnet-5-5'],
    series: {
      tokens_io: { 'gpt-5.1-sol': Array(LEN).fill(1_000_000), 'claude-sonnet-5-5': Array(LEN).fill(500_000) },
      tokens_cache: { 'gpt-5.1-sol': null, 'claude-sonnet-5-5': null }
    },
    recent: {
      tokens_io: { 'gpt-5.1-sol': Array(15).fill(200_000), 'claude-sonnet-5-5': Array(15).fill(100_000) }
    }
  }
}

test('computeHistoricEfficiency aligns offset value buckets and computes rolling val/Mtok, cards/Mtok, and product %', () => {
  const s = makeSeries()
  const v = makeValue(s)
  const view = { range: '6h', unit: 'm', cache: false, by: 'gateway' }
  const eff = P.computeHistoricEfficiency(s, v, s.gateways, view)
  assert.ok(eff)
  assert.equal(eff.len, LEN)
  assert.equal(eff.hasValue, true)
  assert.equal(eff.hasProductSplit, true)
  // First bucket: 2.0 val / 1.5 Mtok = 1.333 val/Mtok; 2 prod cards / (2 prod + 1 over) = 66.7%
  assert.ok(Math.abs(eff.valPerMtok[0] - (2 / 1.5)) < 0.01)
  assert.ok(Math.abs(eff.productSharePct[0] - 66.67) < 0.1)
  // Last bucket (12-bucket rolling window over 2nd half): 6.0 val / 1.5 Mtok = 4.0 val/Mtok; 5 prod / 6 total = 83.3%
  assert.ok(Math.abs(eff.valPerMtok[LEN - 1] - 4.0) < 0.01)
  assert.ok(Math.abs(eff.productSharePct[LEN - 1] - 83.33) < 0.1)
})

test('computeWindowScorecard computes whole-window KPIs and positive half-over-half efficiency trend', () => {
  const s = makeSeries()
  const v = makeValue(s)
  const view = { range: '6h', unit: 'm', cache: false, by: 'gateway' }
  const sc = P.computeWindowScorecard(s, v, s.gateways, view)
  assert.ok(sc)
  assert.equal(sc.totalTokIo, LEN * 1_500_000)
  assert.equal(sc.totalProdCards, 12 * 2 + 12 * 5) // 84
  assert.equal(sc.totalOverCards, 24)
  assert.ok(sc.effDeltaPct > 100, `expected strong positive efficiency trend, got ${sc.effDeltaPct}`)
  assert.ok(sc.prodDeltaPct > 100, `expected strong positive output trend, got ${sc.prodDeltaPct}`)
  assert.ok(sc.metaDeltaPts < 0, `expected meta overhead % to drop in 2nd half, got ${sc.metaDeltaPts}`)
})

test('computeGatewayBreakdown and computeModelBreakdown rank by spend and compute per-gateway val/Mtok', () => {
  const s = makeSeries()
  const v = makeValue(s)
  const m = makeModels(s)
  const view = { range: '6h', unit: 'm', cache: false, by: 'gateway' }
  const gRows = P.computeGatewayBreakdown(s, v, view)
  assert.deepEqual(gRows.map((r) => r.gw), ['hub', 'worker-a1', 'unreported'])
  assert.ok(Math.abs(gRows[0].tokenSharePct - 66.67) < 0.1)
  assert.ok(Math.abs(gRows[0].valPerMtok - 3.0) < 0.01) // (12*1.5 + 12*4.5) / 24 = 3.0
  assert.equal(gRows[2].tokens, null)
  assert.equal(gRows[2].valPerMtok, null)

  const mRows = P.computeModelBreakdown(m, view)
  assert.deepEqual(mRows.map((r) => r.model), ['gpt-5.1-sol', 'claude-sonnet-5-5'])
  assert.ok(Math.abs(mRows[0].sharePct - 66.67) < 0.1)
})

test('controlsBadge surfaces active raise, held pool, tight pool, or limit mode cleanly', () => {
  const now = 1_700_000_000
  assert.equal(P.controlsBadge(null, now), null)
  assert.deepEqual(P.controlsBadge({ percent: 0, mode: 'manual', cap_per_s: null, pacing: { state: 'off' }, pools: [] }, now), null)
  assert.deepEqual(P.controlsBadge({ percent: 0, mode: 'auto', burst: { active: true, factor: 2, until: now + 3600 }, pools: [] }, now), { text: 'Raise 2×', tone: 'pos' })
  assert.deepEqual(P.controlsBadge({ percent: 100, mode: 'manual', cap_per_s: 0, pools: [] }, now), { text: 'Holding', tone: 'neg' })
  assert.deepEqual(P.controlsBadge({ percent: 0, mode: 'auto', pacing: { state: 'on', budget_seen: true }, pools: [] }, now), { text: 'Budget', tone: 'neutral' })
})

test('redesigned panel: Overview scorecard + EfficiencyChart, Breakdowns tables + override, Controls hides empty card slots', async () => {
  localStorage.clear()
  const s = makeSeries()
  const v = makeValue(s)
  const m = makeModels(s)
  const overrides = []
  const ctx = {
    rest: async (path, opts) => {
      if (path === '/v1/value/override' && opts?.method === 'POST') { overrides.push(opts.body); return { ok: true } }
      if (path.startsWith('/v1/series') && path.includes('by=model')) return m
      if (path.startsWith('/v1/series')) return s
      if (path.startsWith('/v1/value')) return v
      if (path.startsWith('/v1/throttle')) {
        return {
          percent: 0, mode: 'manual', cap_per_s: null, rate_per_s: 2000,
          pacing: { state: 'off', publisher: 'hub', budget_seen: true },
          slot_gate: { allowed: null, running: 0 },
          pools: [{ provider: 'anthropic', total: 10, usable: 4, rate_per_s: 500, remaining_tokens: 1e7 }]
        }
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

    // Overview tab: 4 KPI scorecard cards + EfficiencyChart + ValueChart + Tokens + Cards + Sessions.
    const sc = document.querySelector('[data-slot="scorecard"]')
    assert.ok(sc, 'Scorecard rendered')
    assert.equal(sc.querySelectorAll('[data-kpi]').length, 6)
    assert.match(sc.querySelector('[data-trend="efficiency"]')?.textContent || '', /↑ \+/)
    const effChart = document.querySelector('[data-chart="efficiency"]')
    assert.ok(effChart, 'Historic Efficiency chart rendered')
    assert.ok(effChart.querySelector('[data-line="val-per-mtok"]'), 'val/Mtok line drawn')
    assert.ok(effChart.querySelector('[data-line="product-share"]'), 'Product % overlay drawn')

    // Toggle to cards/Mtok mode and hide Product % overlay.
    await ui.click(effChart.querySelector('[data-toggle-signal]'))
    assert.equal(effChart.querySelector('[data-line="product-share"]'), null)
    const cardsModeBtn = [...effChart.querySelectorAll('button')].find((b) => b.textContent === 'cards/Mtok')
    await ui.click(cardsModeBtn)
    assert.ok(effChart.querySelector('[data-line="cards-per-mtok"]'))

    // Breakdowns tab: auto-loads model table, renders Gateway table + Recent Scored Events + click-to-override.
    await ui.click(document.querySelector('[data-tab="breakdowns"]'))
    await ui.flush()
    assert.ok(document.querySelector('[data-table="gateways"] [data-gw-row="hub"]'), 'Gateway row rendered')
    assert.ok(document.querySelector('[data-table="models"] [data-model-row="gpt-5.1-sol"]'), 'Model row rendered')
    const evRow = document.querySelector('[data-table="events"] [data-event-row="ev-1"]')
    assert.ok(evRow, 'Recent scored event row rendered')
    await ui.click(evRow)
    await ui.click(document.querySelector('[data-table="events"] button[type="submit"]'))
    await ui.flush()
    assert.equal(overrides.length, 1)
    assert.equal(overrides[0].item_id, 'card:c1')

    // Controls tab: hides the useless "Card slots: 0 running here · no slot limit" tile!
    await ui.click(document.querySelector('[data-tab="controls"]'))
    await ui.flush()
    assert.ok(document.querySelector('[data-tile="rate"]'))
    assert.ok(document.querySelector('[data-tile="limit"]'))
    assert.equal(document.querySelector('[data-tile="slots"]'), null, 'useless 0 / no slot limit tile is hidden')
  } finally {
    await ui.close()
    localStorage.clear()
  }
})
