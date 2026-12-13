// Value Throughput UI: signed formatting, applySnapshot value cache, ValueChart tick line,
// Flow <-> Cumul toggle, click-to-override calibration bar, and titlebar chip integration.
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, button, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const END = 1_800_000_000 - (1_800_000_000 % 60)

test('breakdowns lazily loads fixed 24h sinks, renders fleet lane efficiency, and overrides a sink without scored ticks', async () => {
  localStorage.clear()
  const calls = [], posts = []
  const sink = { card_id: 't_sink', item_id: 'card:t_sink', title: 'Wedged build', lane: 'example', total_tokens: 4_000_000, run_count: 7, failed_runs: 6, net_value: -2, status: 'running' }
  const lane = { lane: 'example', tokens: 4_000_000, waste_token_share_pct: 80, merged_prs: 0, net_value: -2, val_per_mtok: -0.5 }
  const ctx = { rest: async (path, opts) => {
    calls.push(path)
    if (path === '/v1/value/override') { posts.push(opts.body); return { ok: true } }
    const range = /range=([^&]+)/.exec(path)?.[1] || '6h'
    if (path.startsWith('/v1/value')) return { ...valuePayload(), range, ticks: [], waste_token_share_pct: 80, merged_prs_per_mtok: 0, by_lane: [lane], top_token_sinks: range === '24h' ? [sink] : [{ ...sink, card_id: 'wrong_window' }] }
    if (path.startsWith('/v1/series')) return { ...seriesPayload(), range }
    if (path.startsWith('/v1/throttle')) return { percent: 0, mode: 'manual', pools: [] }
    return {}
  } }
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.click(ui.container.querySelector('[data-slot="throughput-chip"]'))
    assert.equal(calls.filter(p => p === '/v1/value?range=24h').length, 0)
    await ui.click(document.querySelector('[data-tab="breakdowns"]'))
    assert.equal(calls.filter(p => p === '/v1/value?range=24h').length, 1)
    const lanes = document.querySelector('[data-table="lanes"]')
    assert.deepEqual([...lanes.querySelectorAll('th')].map(el => el.textContent), ['Lane', 'Run tokens', 'Classified %', 'Merged PRs', 'Net Val', 'Val/Mtok'])
    assert.match(lanes.textContent, /Fleet · 6h/)
    assert.match(lanes.querySelector('[data-lane-row="example"]').textContent, /80%0-2.0-0.50/)
    const sinks = document.querySelector('[data-table="token-sinks"]')
    assert.deepEqual([...sinks.querySelectorAll('th')].map(el => el.textContent), ['Card', 'Lane', 'Tokens', 'Runs', 'Net Val', 'Status'])
    assert.equal(sinks.querySelector('[data-sink-row="wrong_window"]'), null)
    assert.match(sinks.textContent, /Wedged buildexample4.0M7.0-2.0running/)
    await ui.click(sinks.querySelector('[data-sink-row="t_sink"] button'))
    const form = document.querySelector('[data-table="events"] form')
    assert.ok(form, 'sink opens inspector even with no scored events')
    assert.match(form.textContent, /card:t_sink/)
    const input = form.querySelector('input[type="number"]')
    assert.equal(input.value, '', 'net delta must not be mistaken for a raw 0–10 score')
    assert.equal(document.activeElement, input)
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, '0')
      input.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await ui.click(form.querySelector('button[type="submit"]'))
    assert.equal(posts.length, 1)
    assert.equal(posts[0].item_id, 'card:t_sink')
    assert.equal(posts[0].score, 0)
    assert.equal(posts[0].gateway, undefined, 'never invent gateway attribution from lane')
    assert.equal(document.querySelector('[data-table="events"] form'), null)
  } finally { await ui.close(); localStorage.clear() }
})

test('breakdowns keeps old-backend and missing-ledger states explicit, never showing non-24h sinks', async () => {
  const ui = await mount(React.createElement(P.BreakdownsView, {
    payload: seriesPayload(), valuePayload: valuePayload(), sinkPayload: { range: '6h', top_token_sinks: [{ card_id: 'wrong' }] },
    view: { range: '1h', unit: 'm', cache: false }, filter: { solo: null, hidden: [] }, colors: {}, modelColors: {}, setFilter: () => {}
  }))
  try {
    assert.match(ui.container.querySelector('[data-table="lanes"]').textContent, /unavailable/)
    assert.match(ui.container.querySelector('[data-table="token-sinks"]').textContent, /unavailable/)
    assert.equal(ui.container.querySelector('[data-sink-row]'), null)
  } finally { await ui.close() }
})

function valuePayload(over = {}) {
  const n = 60
  const zeros = () => new Array(n).fill(0)
  const posHub = zeros(); posHub[45] = 8; posHub[55] = 4
  const negHub = zeros(); negHub[50] = 3
  const net = zeros(); net[45] = 8; net[50] = -3; net[55] = 4
  const rate = zeros(); for (let i = 45; i < n; i++) rate[i] = i < 50 ? 0.53 : i < 55 ? 0.33 : 0.6
  const cum = zeros(); let a = 0; for (let i = 0; i < n; i++) { a += net[i]; cum[i] = a }
  return {
    now: END, since: END - 3600, bucket_s: 60, range: '1h', rolling_min: 15, local: 'hub',
    gateways: ['hub', 'worker-1'],
    pos: { hub: posHub, 'worker-1': zeros() },
    neg: { hub: negHub, 'worker-1': zeros() },
    net,
    net_rate_per_min: rate,
    cum,
    ticks: [
      { id: 'settled:card:t_1', t: END - 15 * 60 + 10, delta: 8, raw_score: 8, kind: 'settled', item_id: 'card:t_1', item_kind: 'card', gw: 'hub', title: 'Build value ledger', rationale: 'Major subsystem delivered' },
      { id: 'clawback:card:t_2', t: END - 10 * 60 + 10, delta: -3, raw_score: 3, kind: 'regression_clawback', item_id: 'card:t_2', item_kind: 'card', gw: 'hub', title: 'Fix cache regression', rationale: 'Self-regression discovered' },
      { id: 'settled:session:s_1', t: END - 5 * 60 + 10, delta: 4, raw_score: 4, kind: 'settled', item_id: 'session:s_1', item_kind: 'session', gw: 'hub', title: 'Debug flaky test', rationale: 'Root-cause fix' }
    ],
    summary: {
      gross: 12, lost: 3, net: 9, rate_per_min: 0.6, rate_per_hour: 36, window_min: 15,
      tokens_io: 2_000_000, val_per_mtok: 4.5, pending_scores: 1, scored_items: 3,
      avg_score: 5.7, inflight_items: 2, inflight_value: 11, calibration_count: 1
    },
    ...over
  }
}

function seriesPayload(withValue = true) {
  const n = 60
  const arr = (v) => new Array(n).fill(v)
  const rec = (v) => new Array(15).fill(v)
  return {
    now: END, since: END - 3600, bucket_s: 60, range: '1h', local: 'hub', recent_minutes: 15,
    gateways: ['hub', 'worker-1'],
    series: {
      tokens_io: { hub: arr(1000), 'worker-1': null },
      tokens_cache: { hub: arr(100), 'worker-1': null },
      sess_in: { hub: arr(1), 'worker-1': null },
      sess_out: { hub: arr(1), 'worker-1': null },
      cards_in: { hub: arr(1), 'worker-1': arr(0) },
      cards_out: { hub: arr(1), 'worker-1': arr(0) }
    },
    recent: {
      tokens_io: { hub: rec(1000), 'worker-1': null },
      tokens_cache: { hub: rec(100), 'worker-1': null },
      sess_in: { hub: rec(1), 'worker-1': null },
      sess_out: { hub: rec(1), 'worker-1': null },
      cards_in: { hub: rec(1), 'worker-1': rec(0) },
      cards_out: { hub: rec(1), 'worker-1': rec(0) }
    },
    ...(withValue ? {
      value_summary: {
        has_data: true, window_min: 60, gross: 12, lost: 3, net: 9,
        rate_per_min: 0.6, rate_per_hour: 36, val_per_mtok: 4.5,
        spark: [0, 0.1, 0.2, 0.4, 0.5, 0.3, 0.6, -0.1, 0.2, 0.4, 0.5, 0.5, 0.55, 0.58, 0.6]
      }
    } : {})
  }
}

test('fmtSigned and valueRateInUnit scale cleanly across /s /m /h', () => {
  assert.equal(P.fmtSigned(0.6), '+0.60')
  assert.equal(P.fmtSigned(-3.5), '-3.5')
  assert.equal(P.fmtSigned(0), '0')
  assert.equal(P.fmtSigned(null), '\u2013')
  assert.equal(P.valueRateInUnit(0.6, 'm'), 0.6)
  assert.equal(P.valueRateInUnit(0.6, 'h'), 36)
  assert.equal(P.valueRateInUnit(6, 's'), 0.1)
})

test('applySnapshot caches pushed value views and invalidates omitted value_keys', () => {
  const set = [], inv = []
  const client = {
    setQueryData: (k, v) => set.push([k, v]),
    invalidateQueries: (o) => inv.push(o.queryKey)
  }
  const vp = valuePayload()
  const ok = P.applySnapshot(client, {
    series_keys: [],
    value_keys: ['1h', '6h'],
    value: { '1h': vp }
  })
  assert.equal(ok, true)
  assert.deepEqual(set.map(([k]) => k), [['throughput', 'value', '1h']])
  assert.deepEqual(inv, [['throughput', 'value', '6h'], ['throughput', 'value-item']])
})

test('ValueChart renders tick line, Flow/Cumul toggle, and click-to-override calibration', async () => {
  const overrides = []
  const vp = valuePayload()
  const ui = await mount(React.createElement(P.ValueChart, {
    value: vp,
    view: { unit: 'm', range: '1h', cache: false, by: 'gateway' },
    gws: ['hub', 'worker-1'],
    colors: { hub: '#7aa2ff', 'worker-1': '#3ddc97' },
    onOverride: async (body) => { overrides.push(body); return true }
  }))
  try {
    assert.ok(ui.container.querySelector('[data-chart="value"]'), 'value chart section rendered')
    assert.equal(ui.container.querySelector('[data-now="value"]')?.textContent, '+0.60')
    assert.ok(ui.container.querySelector('[data-value-eff]')?.textContent.includes('+4.5 val/Mtok'))
    assert.equal(ui.container.querySelectorAll('[data-tick]').length, 3, 'three event ticks on zero axis')
    assert.ok(ui.container.querySelector('[data-line="net-rate"]'), 'rolling net velocity line drawn in flow mode')

    // Switch to Cumul equity curve mode.
    await ui.click(button('Cumul'))
    assert.ok(ui.container.querySelector('[data-line="cum"]'), 'cumulative equity line drawn in cumul mode')

    // Click a tick to open inline override bar and submit a calibrated score.
    const tick = ui.container.querySelector('[data-tick="settled:card:t_1"]')
    assert.ok(tick, 'tick element present')
    await ui.click(tick)
    const form = ui.container.querySelector('[data-value-override]')
    assert.ok(form, 'override form opened')
    const scoreInput = form.querySelector('.hermes-tp-vscore')
    const reasonInput = form.querySelector('.hermes-tp-vreason')
    await React.act(async () => {
      const setVal = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
      setVal.call(scoreInput, '9.5')
      scoreInput.dispatchEvent(new window.Event('input', { bubbles: true }))
      setVal.call(reasonInput, 'Critical architecture win')
      reasonInput.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await React.act(async () => {
      form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))
    })
    await ui.flush()
    assert.equal(overrides.length, 1)
    assert.equal(overrides[0].item_id, 'card:t_1')
    assert.equal(overrides[0].score, 9.5)
    assert.equal(overrides[0].reason, 'Critical architecture win')
    assert.ok(ui.container.querySelector('[data-value-override]') === null, 'form closed after save')
  } finally {
    await ui.close()
  }
})

test('Throughput chip shows val/m when value_summary has data and renders ValueChart in popover', async () => {
  localStorage.clear()
  const vp = valuePayload()
  const sp = seriesPayload(true)
  const ctx = {
    rest: async (path) => {
      const m = /range=([^&]+)/.exec(path)
      const range = m ? m[1] : '6h'
      if (path.startsWith('/v1/series')) return { ...sp, range }
      if (path.startsWith('/v1/value')) return { ...vp, range }
      if (path.startsWith('/v1/throttle')) return { percent: 0, mode: 'manual', cap_per_s: null, pools: [] }
      if (path.startsWith('/v1/budget')) return { pools: {}, history: {} }
      return {}
    }
  }
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.flush()
    const chip = ui.container.querySelector('[data-slot="throughput-chip"]')
    assert.ok(chip, 'chip rendered')
    assert.ok(chip.querySelector('svg[data-spark="tokens"]'), 'tokens sparkline rendered alongside value')
    assert.ok(chip.querySelector('svg[data-spark="cards"]'), 'cards sparkline rendered alongside value')
    assert.ok(chip.querySelector('svg[data-spark="value"]'), 'value sparkline rendered alongside tokens and cards')
    assert.match(chip.textContent, /tok\/m.*cards\/m.*\+0\.60 val\/m/, `expected tok/m, cards/m, and val/m in chip, got: ${chip.textContent}`)
    await ui.click(chip)
    await ui.flush()
    const chart = document.querySelector('[data-chart="value"]')
    assert.ok(chart, 'ValueChart rendered inside Throughput popover')
  } finally {
    await ui.close()
  }
})

const candidate = (id, score = 6) => ({ item_id: `card:${id}`, kind: 'card', title: `Ship ${id}`, gateway: 'hub', settled_value: score, rationale: 'Working feature' })

test('Overview calibration fetches only on demand, posts zero + reason, advances and completes at 12', async () => {
  localStorage.clear()
  const calls = [], posts = []
  const vp = valuePayload()
  vp.summary.calibration_count = 10
  const ctx = { rest: async (path, opts) => {
    calls.push(path)
    if (path.startsWith('/v1/value/calibration-candidates')) return { calibration_count: 10, candidates: [candidate('t_a'), candidate('t_b')] }
    if (path === '/v1/value/override') { posts.push(opts.body); return { ok: true } }
    const range = /range=([^&]+)/.exec(path)?.[1] || '6h'
    if (path.startsWith('/v1/value')) return { ...vp, range }
    if (path.startsWith('/v1/series')) return { ...seriesPayload(), range }
    if (path.startsWith('/v1/throttle')) return { percent: 0, mode: 'manual', pools: [] }
    return {}
  } }
  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.click(ui.container.querySelector('[data-slot="throughput-chip"]'))
    assert.ok(document.querySelector('#hermes-tp-panel-overview [data-calibrate-pill]'))
    assert.equal(calls.filter(p => p.includes('calibration-candidates')).length, 0)
    await ui.click(button('Calibrate (10/12)'))
    assert.equal(calls.filter(p => p.includes('calibration-candidates')).length, 1)
    assert.equal(document.querySelectorAll('[aria-label="Rate value 0 to 10"] button').length, 11)
    const reason = document.querySelector('[aria-label="Calibration reason"]')
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(reason, '  Useful anchor  ')
      reason.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await ui.click(button('Rate 0'))
    assert.deepEqual(posts[0], { item_id: 'card:t_a', score: 0, reason: 'Useful anchor', title: 'Ship t_a', gateway: 'hub' })
    assert.equal(document.querySelector('[data-calibration-item]').getAttribute('data-calibration-item'), 'card:t_b')
    assert.equal(document.querySelector('[aria-label="Calibration reason"]').value, '')
    assert.ok(button('Calibrate (11/12)'))
    await ui.click(button('Rate 10'))
    assert.equal(posts[1].score, 10)
    assert.equal(document.querySelector('[data-calibrate-pill]'), null)
    assert.match(document.querySelector('[data-calibration-strip]').textContent, /Calibration complete/)
    await ui.click(button('Close calibration'))
    assert.equal(document.querySelector('[data-calibration]'), null)
  } finally { await ui.close() }
})

test('calibration handles load failure, empty queue, save failure and duplicate clicks without advancing', async () => {
  let loads = 0, posts = 0, finish
  const ui = await mount(React.createElement(P.CalibrationQueue, {
    count: 0,
    loadCandidates: async () => {
      loads++
      if (loads === 1) throw Error('offline')
      return { calibration_count: 0, candidates: loads === 2 ? [] : [candidate('t_retry')] }
    },
    onOverride: () => { posts++; return new Promise(resolve => { finish = resolve }) }
  }))
  try {
    await ui.click(button('Calibrate (0/12)'))
    assert.match(document.querySelector('[role="alert"]').textContent, /offline/)
    await ui.click(button('Reload candidates'))
    assert.match(document.querySelector('[data-calibration-strip]').textContent, /No more unrated candidates/)
    await ui.click(button('Reload candidates'))
    const rate = button('Rate 5')
    await React.act(async () => {
      rate.dispatchEvent(new MouseEvent('click', { bubbles: true }))
      rate.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    assert.equal(posts, 1)
    assert.ok(button('Rate 0').disabled)
    await React.act(async () => finish(false))
    assert.match(document.querySelector('[role="alert"]').textContent, /not saved/)
    assert.equal(document.querySelector('[data-calibration-item]').getAttribute('data-calibration-item'), 'card:t_retry')
    assert.ok(button('Calibrate (0/12)'))
    await ui.click(button('Rate 5'))
    await React.act(async () => finish(true))
    assert.equal(posts, 2)
    assert.ok(button('Calibrate (1/12)'))
  } finally { await ui.close() }
})

test('calibration is absent at 12 anchors and never fetches', async () => {
  const ui = await mount(React.createElement(P.CalibrationQueue, { count: 12, loadCandidates: () => { throw Error('must not fetch') }, onOverride: async () => true }))
  try { assert.equal(document.querySelector('[data-calibration]'), null) }
  finally { await ui.close() }
})

test('sessionValueSummary formats settled, estimated, negative, delegated, and unscored states', () => {
  assert.equal(P.sessionValueSummary(null).text, 'val \u2013')
  assert.equal(P.sessionValueSummary({ item: { status: 'settled', settled_value: 7 }, net_delta: 7, linked_cards: [] }).text, 'val 7.0/10')
  assert.equal(P.sessionValueSummary({ item: { status: 'estimated', est_value: 5 }, net_delta: 0, linked_cards: [] }).text, 'est 5.0/10')
  const neg = P.sessionValueSummary({ item: { status: 'settled', settled_value: 2 }, net_delta: -3, linked_cards: [] })
  assert.equal(neg.tone, 'neg')
  assert.equal(neg.text, 'val -3.0')
  const del = P.sessionValueSummary({
    item: { status: 'delegated', settled_value: 0, scorer_model: 'deterministic' },
    linked_cards: [{ item_id: 'card:t_1' }, { item_id: 'card:t_2' }],
    linked_net_delta: 9.5,
    linked_est_total: 0
  })
  assert.equal(del.tone, 'pos')
  assert.equal(del.text, 'val +9.5 \u00b7 2 cards')
  const delPending = P.sessionValueSummary({
    item: { status: 'delegated', settled_value: 0, scorer_model: 'deterministic' },
    linked_cards: [{ item_id: 'card:t_1', status: 'pending' }],
    linked_net_delta: 0,
    linked_est_total: 0,
    linked_pending_count: 1
  })
  assert.equal(delPending.text, 'val \u2013 \u00b7 1 card')
  const delZero = P.sessionValueSummary({
    item: { status: 'delegated', settled_value: 0, scorer_model: 'deterministic' },
    linked_cards: [{ item_id: 'card:t_1', status: 'settled', settled_value: 0 }],
    linked_net_delta: 0,
    linked_est_total: 0,
    linked_pending_count: 0
  })
  assert.equal(delZero.text, 'val 0 \u00b7 1 card')
})

test('SessionValuePill renders active session value, switches to linked card, and posts override', async () => {
  const posts = []
  const ctx = {
    rest: async (path, opts) => {
      if (path.startsWith('/v1/value/item')) {
        return {
          item_id: 'session:s_live',
          kind: 'session',
          found: true,
          item: { item_id: 'session:s_live', status: 'delegated', settled_value: 0, scorer_model: 'deterministic', rationale: 'Delegated to Kanban cards' },
          net_delta: 0,
          events: [],
          linked_cards: [
            { item_id: 'card:t_abc12345', task_id: 't_abc12345', title: 'Ship feature X', status: 'settled', settled_value: 6, est_value: 6, net_delta: 6, rationale: 'Clean PR' }
          ],
          linked_net_delta: 6,
          linked_est_total: 0
        }
      }
      if (path === '/v1/value/override') {
        posts.push(opts.body)
        return { item: { item_id: opts.body.item_id, settled_value: opts.body.score }, delta: 2 }
      }
      return {}
    }
  }
  const ui = await mount(React.createElement(P.SessionValuePill, { ctx, sessionId: 's_live' }))
  try {
    await ui.flush()
    const pill = ui.container.querySelector('[data-session-value-pill]')
    assert.ok(pill, 'session value pill rendered')
    assert.equal(pill.textContent, 'val +6.0 \u00b7 1 card')
    await ui.click(pill)
    const pop = document.querySelector('[data-slot="session-value-popover"]')
    assert.ok(pop, 'editor popover opened')
    // Single delegated card is auto-selected; quick-pick score 8 and submit.
    await ui.click(button('8'))
    const reason = pop.querySelector('.hermes-tp-vreason')
    await React.act(async () => {
      const setVal = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
      setVal.call(reason, 'Harder than it looked')
      reason.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await React.act(async () => {
      pop.querySelector('form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))
    })
    await ui.flush()
    assert.equal(posts.length, 1)
    assert.equal(posts[0].item_id, 'card:t_abc12345')
    assert.equal(posts[0].score, 8)
    assert.equal(posts[0].reason, 'Harder than it looked')
    assert.ok(document.querySelector('[data-slot="session-value-popover"]') === null, 'popover closed after save')
  } finally {
    await ui.close()
  }
})

test('cardValueBadge and SessionValuePill handle large delegated sessions cleanly without overflow or false 0 draft', async () => {
  assert.deepEqual(P.cardValueBadge({ status: 'settled', settled_value: 6, net_delta: 4.5 }), { text: '+4.5', tone: 'pos' })
  assert.deepEqual(P.cardValueBadge({ status: 'estimated', est_value: 7, net_delta: -2.4 }), { text: '-2.4 \u00b7 est 7.0', tone: 'neg' })
  assert.deepEqual(P.cardValueBadge({ status: 'estimated', est_value: 6, net_delta: 0 }), { text: 'est 6.0', tone: 'est' })
  assert.deepEqual(P.cardValueBadge({ status: 'pending', net_delta: 0 }), { text: '\u2013', tone: 'muted' })

  const linked = [
    ...Array.from({ length: 5 }, (_, i) => ({
      item_id: `card:t_prod_${i}`,
      task_id: `t_prod_${i}`,
      title: `Ship product slice ${i}`,
      status: i < 3 ? 'settled' : 'estimated',
      settled_value: i < 3 ? 6 : null,
      est_value: 6,
      net_delta: i < 3 ? 6 : (i === 3 ? -2.1 : 0),
      is_overhead: false
    })),
    ...Array.from({ length: 4 }, (_, i) => ({
      item_id: `card:t_meta_${i}`,
      task_id: `t_meta_${i}`,
      title: `scout: friction audit ${i}`,
      status: 'settled',
      settled_value: 0,
      est_value: 0,
      net_delta: 0,
      scorer_model: 'deterministic',
      is_overhead: true
    }))
  ]

  const ctx = {
    rest: async (path) => {
      if (path.startsWith('/v1/value/item')) {
        return {
          item_id: 'session:s_lane',
          kind: 'session',
          found: true,
          item: { item_id: 'session:s_lane', status: 'delegated', settled_value: 0, scorer_model: 'deterministic', rationale: 'Delegated' },
          net_delta: 0,
          events: [],
          linked_cards: linked,
          linked_net_delta: 15.9,
          linked_est_total: 12,
          linked_pending_count: 1
        }
      }
      return {}
    }
  }

  const ui = await mount(React.createElement(P.SessionValuePill, { ctx, sessionId: 's_lane' }))
  try {
    await ui.flush()
    const pill = ui.container.querySelector('[data-session-value-pill]')
    assert.equal(pill.textContent, 'val +16 \u00b7 9 cards')
    await ui.click(pill)

    const pop = document.querySelector('[data-slot="session-value-popover"]')
    assert.ok(pop, 'popover opened')
    assert.match(pop.style.maxHeight, /440px/, 'popover has bounded maxHeight so 200-card lane sessions never overflow viewport')

    // Delegated multi-card session must NOT pre-fill scoreDraft = '0' or highlight quick-score 0!
    const scoreInput = pop.querySelector('.hermes-tp-vscore')
    assert.equal(scoreInput.value, '')
    const quickZero = [...pop.querySelectorAll('.hermes-tp-svquick button')].find((b) => b.textContent === '0')
    assert.ok(!quickZero.classList.contains('is-on'), 'quick-score 0 not falsely highlighted on delegated session')

    // Meta cards collapsed by default (5 product cards shown) and expand on toggle.
    const targets = pop.querySelector('.hermes-tp-svtargets')
    assert.ok(targets.classList.contains('is-list'), 'scrollable list layout enabled')
    assert.equal(targets.getAttribute('data-card-targets'), '5')
    assert.ok(pop.textContent.includes('Ship product slice 0'), 'card titles shown')
    assert.ok(pop.textContent.includes('-2.1 \u00b7 est 6.0'), 'in-flight negative drag + est clearly labeled')

    const toggleMeta = pop.querySelector('[data-toggle-meta-cards]')
    assert.ok(toggleMeta, 'meta collapse toggle rendered')
    await ui.click(toggleMeta)
    assert.equal(targets.getAttribute('data-card-targets'), '9')
  } finally {
    await ui.close()
  }
})
