// Net Product Value / Mtok, Product vs Hermes/Meta Overhead separation,
// and Fleet Concurrency Guidance rendering in Desktop throughput plugin.
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const END = 1_800_000_000 - (1_800_000_000 % 60)

test('modern chip prefers ceremony including zero and exposes three-way counts plus 1h waste', async () => {
  for (const ceremony of [25, 0]) {
    localStorage.clear()
    const sp = makeSplitSeries()
    sp.product_summary = { ...sp.product_summary, product_cards: 20, platform_cards: 10, ceremony_cards: 10, ceremony_ratio_pct: ceremony }
    sp.value_summary = { ...sp.value_summary, waste_token_share_pct: 12.5 }
    const ctx = { rest: async (path) => path.startsWith('/v1/series') ? { ...sp, range: /range=([^&]+)/.exec(path)?.[1] || '6h' } : {} }
    const ui = await mount(React.createElement(P.Throughput, { ctx, placement: 'titlebar' }))
    try {
      const chip = ui.container.querySelector('[data-slot="throughput-chip"]')
      assert.match(chip.querySelector('[data-chip-overhead]').textContent, new RegExp(`ceremony ${ceremony}%`))
      assert.doesNotMatch(chip.textContent, /meta/)
      assert.match(chip.title, /product \/ platform \/ ceremony: 20 \/ 10 \/ 10 cards/)
      assert.match(chip.title, /classified run share 13% \(CP whole runs intersecting 1h; includes support roles, not avoidable waste\)/)
    } finally { await ui.close(); localStorage.clear() }
  }
})

function makeSplitSeries(over = {}) {
  const n = 60
  const arr = (v) => new Array(n).fill(v)
  const rec = (v) => new Array(15).fill(v)
  return {
    now: END, since: END - 3600, bucket_s: 60, range: '1h', local: 'hub', recent_minutes: 15,
    gateways: ['hub', 'worker-1'],
    series: {
      tokens_io: { hub: arr(2000), 'worker-1': null },
      tokens_cache: { hub: arr(200), 'worker-1': null },
      sess_in: { hub: arr(1), 'worker-1': null },
      sess_out: { hub: arr(1), 'worker-1': null },
      // Raw cards include 10/min total (1 product + 9 meta overhead)
      cards_in: { hub: arr(10), 'worker-1': arr(0) },
      cards_out: { hub: arr(10), 'worker-1': arr(0) }
    },
    recent: {
      tokens_io: { hub: rec(2000), 'worker-1': null },
      tokens_cache: { hub: rec(200), 'worker-1': null },
      sess_in: { hub: rec(1), 'worker-1': null },
      sess_out: { hub: rec(1), 'worker-1': null },
      cards_in: { hub: rec(10), 'worker-1': rec(0) },
      cards_out: { hub: rec(10), 'worker-1': rec(0) }
    },
    product_cards_in: { hub: arr(1), 'worker-1': arr(0) },
    product_cards_out: { hub: arr(1), 'worker-1': arr(0) },
    overhead_cards_in: { hub: arr(9), 'worker-1': arr(0) },
    overhead_cards_out: { hub: arr(9), 'worker-1': arr(0) },
    recent_product_cards_in: { hub: rec(1), 'worker-1': rec(0) },
    recent_product_cards_out: { hub: rec(1), 'worker-1': rec(0) },
    recent_overhead_cards_in: { hub: rec(9), 'worker-1': rec(0) },
    recent_overhead_cards_out: { hub: rec(9), 'worker-1': rec(0) },
    product_summary: {
      product_cards: 45,
      overhead_cards: 336,
      total_cards: 381,
      overhead_ratio_pct: 88.2,
      product_cards_per_min: 0.75,
      overhead_cards_per_min: 5.6,
      net_value: 18.0,
      val_per_mtok: 4.5
    },
    value_summary: {
      has_data: true,
      window_min: 60,
      gross: 20,
      lost: 2,
      net: 18,
      net_product_value: 18,
      rate_per_min: 0.3,
      rate_per_hour: 18,
      val_per_mtok: 4.5,
      product_cards: 45,
      overhead_cards: 336,
      overhead_ratio_pct: 88.2,
      spark: [0, 0.1, 0.15, 0.2, 0.25, 0.2, 0.3, 0.25, 0.28, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3]
    },
    concurrency_guidance: {
      recommended_max_in_progress: 4,
      raw_target: 4,
      min_slots: 2,
      base_slots: 6,
      max_slots: 16,
      state: 'cap_high_overhead',
      reason: 'meta/overhead ratio 88% >= 75% — capping at 4 slots',
      pool_llm_headroom: { headroom_pct: 72.0, healthy_routes: 2, cooled_down_routes: 0, total_routes: 2, source: 'llm_pacing_v2' },
      val_per_mtok: 4.5,
      overhead_ratio_pct: 88.2,
      hysteresis_applied: true
    },
    ...over
  }
}

function makeValuePayload(over = {}) {
  const n = 60
  const zeros = () => new Array(n).fill(0)
  const posHub = zeros(); posHub[50] = 10
  const net = zeros(); net[50] = 10
  const rate = zeros(); for (let i = 50; i < n; i++) rate[i] = 0.67
  const cum = zeros(); for (let i = 50; i < n; i++) cum[i] = 10
  return {
    now: END, since: END - 3600, bucket_s: 60, range: '1h', rolling_min: 15, local: 'hub',
    gateways: ['hub', 'worker-1'],
    pos: { hub: posHub, 'worker-1': zeros() },
    neg: { hub: zeros(), 'worker-1': zeros() },
    net,
    net_rate_per_min: rate,
    cum,
    ticks: [
      { id: 'settled:card:t_p1', t: END - 10 * 60 + 5, delta: 10, raw_score: 10, kind: 'settled', item_id: 'card:t_p1', item_kind: 'card', gw: 'hub', title: 'BabyBear checkout', rationale: 'Shipped end-to-end' }
    ],
    summary: {
      gross: 10, lost: 0, net: 10, net_product_value: 10, rate_per_min: 0.67, rate_per_hour: 40, window_min: 15,
      tokens_io: 2_000_000, val_per_mtok: 5.0, pending_scores: 0, scored_items: 45, overhead_items: 336,
      product_cards: 45, overhead_cards: 336, overhead_ratio_pct: 88.2,
      avg_score: 6.1, inflight_items: 1, inflight_value: 5, calibration_count: 2
    },
    ...over
  }
}

test('chipNumbers uses product_cards_out instead of inflated raw cards_out and exposes valPerMtok + overheadRatioPct', () => {
  const p = makeSplitSeries()
  const n = P.chipNumbers(p, { unit: 'm', range: '1h', cache: false, by: 'gateway' })
  assert.equal(n.hasProductSplit, true)
  assert.equal(n.cards, 1) // 1 product card/m, NOT 10 total cards/m!
  assert.equal(n.overheadCards, 9)
  assert.equal(n.valPerMtok, 4.5)
  assert.equal(n.overheadRatioPct, 88.2)
  assert.deepEqual(n.cardsSpark, new Array(24).fill(1))

  // Unclassified series (no product_cards_out) keeps hasProductSplit=false so raw cards_out is not mislabeled "prod cards",
  // while still surfacing product_summary.overhead_ratio_pct in the chip.
  const bare = { ...p }
  delete bare.product_cards_out
  delete bare.overhead_cards_out
  delete bare.recent_product_cards_out
  delete bare.recent_overhead_cards_out
  const nb = P.chipNumbers(bare, { unit: 'm', range: '1h', cache: false, by: 'gateway' })
  assert.equal(nb.hasProductSplit, false)
  assert.equal(nb.cards, 10)
  assert.equal(nb.overheadRatioPct, 88.2)
})

test('titlebar chip foregrounds val/Mtok and product cards while showing meta overhead % separately', async () => {
  localStorage.clear()
  const sp = makeSplitSeries()
  const vp = makeValuePayload()
  const ctx = {
    rest: async (path) => {
      const m = /range=([^&]+)/.exec(path)
      const range = m ? m[1] : '6h'
      if (path.startsWith('/v1/series')) return { ...sp, range }
      if (path.startsWith('/v1/value')) return { ...vp, range }
      if (path.startsWith('/v1/throttle')) {
        return {
          percent: 0, mode: 'manual', cap_per_s: null, pools: [],
          concurrency_guidance: sp.concurrency_guidance
        }
      }
      if (path.startsWith('/v1/budget')) return { pools: {}, history: {} }
      return {}
    }
  }
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.flush()
    const chip = ui.container.querySelector('[data-slot="throughput-chip"]')
    assert.ok(chip, 'chip rendered')
    // Headline cards shows product rate (1.0 prod cards/m), not inflated 10 cards/m!
    assert.equal(chip.querySelector('[data-chip-cards]')?.textContent, '1.0 prod cards/m')
    // Net Product Value / Mtok foregrounded in chip!
    const vmtok = chip.querySelector('[data-chip-val-mtok]')
    assert.ok(vmtok, 'val/Mtok foregrounded in chip')
    assert.match(vmtok.textContent, /\+4\.5\/Mtok/)
    assert.ok(vmtok.classList.contains('is-pos'))
    // Hermes/Meta overhead displayed separately as explicit ratio with warn styling at 88%!
    const ov = chip.querySelector('[data-chip-overhead]')
    assert.ok(ov, 'meta overhead ratio displayed separately')
    assert.match(ov.textContent, /meta 88%/)
    assert.ok(ov.classList.contains('is-warn'))

    // Open expanded panel and verify Scorecard, EfficiencyChart, ValueChart meta ratio, Product Cards chart, and ConcurrencyGuidance (in Controls tab).
    await ui.click(chip)
    await ui.flush()

    assert.ok(document.querySelector('[data-slot="scorecard"]'), 'Historic window scorecard rendered on Overview')
    assert.ok(document.querySelector('[data-chart="efficiency"]'), 'Historic Efficiency chart rendered on Overview')

    // ValueChart shows meta % badge and product vs meta breakdown in footer.
    const valOv = document.querySelector('[data-value-overhead]')
    assert.ok(valOv, 'ValueChart shows overhead ratio badge')
    assert.match(valOv.textContent, /meta 88%/)
    assert.match(document.querySelector('[data-chart="value"] .hermes-tp-vfoot')?.textContent || '', /45 product · 336 meta \(88%\)/)

    // Product Cards chart plots product_cards_out (1.0/m) instead of raw 10/m, with separate meta overhead badge.
    const cardsChart = document.querySelector('[data-chart="cards"]')
    assert.ok(cardsChart, 'cards chart rendered')
    assert.equal(cardsChart.querySelector('h3')?.textContent, 'Product Cards')
    assert.equal(cardsChart.querySelector('[data-now="product_cards_out"]')?.textContent, '1.0')
    assert.match(cardsChart.querySelector('[data-cards-overhead]')?.textContent || '', /meta 88% \(336 ov \/ 45 prod\)/)

    // Hovering the Product Cards plot displays the separated meta overhead rate in the tooltip.
    const plot = cardsChart.querySelector('.hermes-tp-plot')
    plot.getBoundingClientRect = () => ({ left: 0, top: 0, width: 620, height: 120, right: 620, bottom: 120 })
    await ui.event(plot, 'mousemove', { clientX: 310, clientY: 60 })
    const tipOv = cardsChart.querySelector('[data-tip-overhead]')
    assert.ok(tipOv, 'meta overhead row rendered in Product Cards tooltip')
    assert.match(tipOv.textContent, /meta overhead 9\.0/)

    // Switch to Controls tab to inspect Fleet Concurrency Guidance.
    await ui.click(document.querySelector('[data-tab="controls"]'))
    await ui.flush()
    const cg = document.querySelector('[data-slot="concurrency-guidance"]')
    assert.ok(cg, 'Fleet Concurrency Guidance rendered in Controls tab')
    assert.equal(cg.dataset.concurrencyState, 'cap_high_overhead')
    assert.equal(cg.querySelector('[data-concurrency-target]')?.textContent, 'max_in_progress 4')
    assert.ok(cg.querySelector('[data-concurrency-hysteresis]'), 'hysteresis damping badge shown')
    assert.match(cg.querySelector('[data-concurrency-headroom]')?.textContent || '', /pool-llm headroom: 72% \(2\/2 healthy\)/)
    assert.match(cg.querySelector('[data-concurrency-val-mtok]')?.textContent || '', /val\/Mtok: \+4\.5/)
    assert.match(cg.querySelector('[data-concurrency-overhead]')?.textContent || '', /meta: 88%/)
    assert.match(cg.querySelector('[data-concurrency-reason]')?.textContent || '', /capping at 4 slots/)
  } finally {
    await ui.close()
  }
})

test('ConcurrencyGuidance renders expand and contract_negative_value states cleanly', async () => {
  const expandUi = await mount(React.createElement(P.ConcurrencyGuidance, {
    guidance: {
      recommended_max_in_progress: 12,
      min_slots: 2,
      max_slots: 16,
      state: 'expand',
      reason: 'healthy headroom (80%) + positive value (+5.20 val/Mtok) — expanding toward 12',
      pool_llm_headroom: { headroom_pct: 80.0, healthy_routes: 3, total_routes: 3 },
      val_per_mtok: 5.2,
      overhead_ratio_pct: 15.0,
      hysteresis_applied: false
    }
  }))
  try {
    const el = expandUi.container.querySelector('[data-slot="concurrency-guidance"]')
    assert.equal(el.dataset.concurrencyState, 'expand')
    assert.ok(el.classList.contains('is-pos'))
    assert.equal(el.querySelector('[data-concurrency-target]')?.textContent, 'max_in_progress 12')
    assert.equal(el.querySelector('[data-concurrency-badge]')?.textContent, 'Expand')
  } finally {
    await expandUi.close()
  }

  const negUi = await mount(React.createElement(P.ConcurrencyGuidance, {
    guidance: {
      recommended_max_in_progress: 2,
      min_slots: 2,
      max_slots: 16,
      state: 'contract_negative_value',
      reason: 'non-positive net product value (-1.80 val/Mtok) — contracting to defensive floor (2)',
      pool_llm_headroom: { headroom_pct: 85.0, healthy_routes: 2, total_routes: 2 },
      val_per_mtok: -1.8,
      overhead_ratio_pct: 20.0,
      hysteresis_applied: false
    }
  }))
  try {
    const el = negUi.container.querySelector('[data-slot="concurrency-guidance"]')
    assert.equal(el.dataset.concurrencyState, 'contract_negative_value')
    assert.ok(el.classList.contains('is-neg'))
    assert.equal(el.querySelector('[data-concurrency-val-mtok]')?.classList.contains('is-neg'), true)
  } finally {
    await negUi.close()
  }
})
