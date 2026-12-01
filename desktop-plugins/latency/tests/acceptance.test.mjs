// Real Chromium + React/Radix, fixture HTTP API. No production samples are fabricated.
import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { chromium } from '@playwright/test'
import { fileURLToPath } from 'node:url'
import { readFile, mkdir } from 'node:fs/promises'
const root = fileURLToPath(new URL('.', import.meta.url))
const spark = Array.from({ length: 8 }, (_, i) => ({ day: `2026-11-${20+i}`, p50: 100+i*10, p90: 300+i*10, n: 10 }))
function fixture(range = '7d') {
  const rows = [
    { id: 'turn_first', label: 'Turn: first reply', group: 'Using Hermes', n: 80, p50: 140, p90: 340, target_p90: 100, status: 'bad', spark, series: spark, hours: [], slowest: [{ id: 'slow-1', start: 1795800000, dur_ms: 400, attrs: { session: 'session-1' }, link: { kind: 'session', id: 'session-1', gateway: 'hermes-hub', profile: 'default' } }], turn_trace: { trace_id: 'a'.repeat(32), end_to_end_ms: 340 }, components: [{ name: 'model', n: 80, p50: 9000, p90: 30000, total_ms: 600000, share: 0.6 }, { name: 'tools', n: 80, p50: 2000, p90: 20000, total_ms: 400000, share: 0.4 }, { name: 'tool:terminal', n: 40, p50: 3000, p90: 15000, total_ms: 300000, share: 0.3 }, { name: 'tool:read_file', n: 20, p50: 200, p90: 900, total_ms: 10000, share: 0.01 }], stages: [{ name: 'Send → hub', dur_ms: 20 }, { name: 'Hub → admitted', dur_ms: null }, { name: 'Admitted → first token', dur_ms: 300 }, { name: 'First token → painted', dur_ms: 20 }] },
    { id: 'ui.session_switch', label: 'Switch session', group: 'Using Hermes', n: 0, p50: null, p90: null, target_p90: 250, status: 'none', spark: [], series: [], hours: [], slowest: [] },
    { id: 'card_queue', label: 'Card waits for worker', group: 'Cards & workers', n: 3, p50: 100, p90: 200, target_p90: 300, status: 'ok', spark: [{ p50: 0, p90: 0 }], series: [{ day: '2026-11-27', p50: 0, p90: 0 }], slowest: [] },
    { id: 'ci_core', label: 'Core CI', group: 'Ship', n: 3, p50: 100, p90: 400, target_p90: 300, status: 'warn', spark, series: spark, slowest: [] }
  ]
  // Deliberately disagree with the row list: the chip MUST use the server count.
  return { range, at: 1795800000, groups: ['Using Hermes', 'Cards & workers', 'Ship'].map(label => ({ label, rows: rows.filter(r => r.group === label) })), chip: { over_target_count: 12, spark, worst: Array.from({ length: 5 }, (_, i) => ({ ...rows[0], id: 'worst-'+i, label: 'Worst metric '+i })) } }
}

test('Ledger browser acceptance and Desktop span batching', { timeout: 90000 }, async () => {
  const server = await createServer({ root, configFile: false, resolve: { alias: { '@hermes/plugin-sdk': root+'sdk.js', react: root+'node_modules/react', 'react-dom': root+'node_modules/react-dom' }, dedupe: ['react', 'react-dom'] }, server: { port: 0, host: '127.0.0.1', fs: { allow: [root+'..'] } } })
  await server.listen()
  let browser
  try { browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] }) }
  catch (error) { await server.close(); throw error }
  const page = await browser.newPage({ viewport: { width: 900, height: 800 } })
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  const requests = []
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url())
    requests.push(url.pathname+url.search)
    return route.fulfill({ json: fixture(url.searchParams.get('range') || '7d') })
  })
  try {
    await page.goto(server.resolvedUrls.local[0])
    const cardRoutes = await page.evaluate(async moduleUrl => {
      const { openSample } = await import(moduleUrl)
      const calls = []
      const hook = (...args) => calls.push(args)
      window.__hermesKanbanOpenTask = hook
      const sample = { link: { kind: 'card', id: 'card-1', board: 'work', gateway: 'hermes-hub', profile: 'other-profile' } }
      let refused = false
      try { await openSample({}, sample) } catch { refused = true }
      const oldCalls = calls.length
      hook.supportsQualifiedOwners = true
      await openSample({}, sample)
      delete window.__hermesKanbanOpenTask
      return { refused, oldCalls, calls }
    }, '/@fs/'+fileURLToPath(new URL('../plugin.js', import.meta.url)))
    assert.deepEqual(cardRoutes, { refused: true, oldCalls: 0, calls: [['card-1', 'work', 'hermes-hub', 'other-profile']] })
    await page.getByTestId('latency-count').filter({ hasText: '12' }).waitFor()
    assert.equal(await page.locator('.lat-chip svg path').count(), 2)
    const chip = page.getByRole('button', { name: 'Latency', exact: true })
    await chip.hover()
    const pop = page.getByTestId('latency-popover')
    await pop.waitFor()
    assert.equal(await pop.locator('.lat-pop-row').count(), 5)
    const p = await pop.boundingBox(), c = await chip.boundingBox()
    assert(p.y + p.height <= c.y, 'hover popover must open upward')
    assert(p.x >= 0 && p.x+p.width <= 900 && p.y >= 0, 'popover stays in window')
    await page.mouse.move(1, 1)
    await pop.waitFor({ state: 'hidden' })
    await chip.focus()
    await pop.waitFor()
    await chip.click()
    await page.getByTestId('ledger-panel').waitFor()
    const row = page.locator('[data-metric="turn_first"]')
    await row.click()
    await page.getByTestId('metric-detail').waitFor()
    assert.equal(await row.getAttribute('aria-expanded'), 'true')
    assert.equal(await page.getByTestId('target-line').count(), 1)
    assert.equal(await page.getByLabel('Stage split').count(), 1)
    assert.equal(await page.locator('.lat-stages [data-measured="true"]').count(), 3)
    assert.equal(await page.locator('.lat-stages [data-measured="false"]').count(), 1)
    assert.equal(await page.locator('.lat-stages [data-measured="false"]').getAttribute('title'), 'Hub → admitted: unmeasured')
    assert.match(await page.getByTestId('metric-detail').innerText(), /Latest traced turn · 340ms end to end/)
    assert.match(await page.locator('.lat-legend').filter({ hasText: 'Hub → admitted' }).innerText(), /Hub → admitted unmeasured/)
    const turn = await page.evaluate(() => {
      const event = { name: 'turn.send', trace_id: 'a'.repeat(32), root_span_id: 'b'.repeat(16), parent_span_id: 'c'.repeat(16), start_ms: Date.now(), duration_ms: 123.5, body: 'PRIVATE', query: 'PRIVATE' }
      return { spans: window.latency.makeTurnSpans(event), zeroTrace: window.latency.makeTurnSpans({ ...event, trace_id: '0'.repeat(32) }), zeroRoot: window.latency.makeTurnSpans({ ...event, root_span_id: '0'.repeat(16) }) }
    })
    assert.equal(turn.spans.length, 2)
    const [rootSpan, painted] = turn.spans
    assert.equal(rootSpan.name, 'turn.send')
    assert.equal(painted.name, 'turn.painted')
    assert.equal(rootSpan.trace_id, 'a'.repeat(32))
    assert.equal(painted.trace_id, rootSpan.trace_id)
    assert.equal(rootSpan.span_id, 'b'.repeat(16))
    assert.equal(rootSpan.parent_span_id, undefined)
    assert.equal(painted.parent_span_id, rootSpan.span_id)
    assert.notEqual(painted.span_id, rootSpan.span_id)
    assert.equal(painted.start_time_unix_nano, rootSpan.end_time_unix_nano)
    assert.equal(painted.end_time_unix_nano, rootSpan.end_time_unix_nano)
    assert.equal(BigInt(rootSpan.end_time_unix_nano)-BigInt(rootSpan.start_time_unix_nano), 123500000n)
    assert.deepEqual(turn.zeroTrace, [])
    assert.deepEqual(turn.zeroRoot, [])
    assert(!JSON.stringify(turn).includes('PRIVATE'))
    const parts = page.getByTestId('metric-components')
    assert.deepEqual(await parts.locator('.lat-part[data-part]').evaluateAll(rows => rows.map(r => r.dataset.part)), ['model', 'tools', 'tool:terminal', 'tool:read_file'])
    assert.match(await parts.locator('[data-part="model"]').innerText(), /Model responses\s+9s\s+30s\s+60%/)
    assert.match(await parts.locator('[data-part="tool:terminal"]').innerText(), /terminal · 50% of turns/)
    // Examples are not listed: no session sample links in the detail.
    assert.doesNotMatch(await page.getByTestId('metric-detail').innerText(), /Slowest|session-1/)
    await page.evaluate(async moduleUrl => { const { openSample } = await import(moduleUrl); await openSample({}, { link: { kind: 'session', id: 'session-1', gateway: 'hermes-hub', profile: 'default' } }) }, '/@fs/'+fileURLToPath(new URL('../plugin.js', import.meta.url)))
    assert.deepEqual(await page.evaluate(() => window.opened[0]), ['session-1', { route: { connectionId: 'hermes-hub', mode: 'remote', profile: 'default', targetProfile: 'default' } }])
    const empty = page.locator('[data-metric="ui.session_switch"]')
    assert.match(await empty.innerText(), /not measured yet/)
    assert.equal(await empty.locator('svg').count(), 0)
    for (const range of ['10m', '24h', '30d', '90d', '7d', '1h']) {
      await Promise.all([page.waitForResponse(r => r.url().includes('range='+range)), page.getByRole('button', { name: range, exact: true }).click()])
    }
    assert(requests.some(p => p.includes('range=90d')))
    const sparse = page.locator('[data-metric="card_queue"]')
    assert.equal(await sparse.locator('circle[data-observation]').count(), 2)
    await sparse.click()
    assert.equal(await page.locator('.lat-chart circle[data-observation]').count(), 2)
    await row.click()
    await page.setViewportSize({ width: 664, height: 800 })
    assert(await page.locator('.lat-dialog').evaluate(e => Math.round(e.getBoundingClientRect().width)) === 640)
    assert(await page.locator('.lat-dialog').evaluate(e => e.scrollWidth <= e.clientWidth), 'no horizontal overflow in 640px panel')
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no window overflow')
    const evidence = process.env.LATENCY_EVIDENCE_DIR || root+'evidence'
    await mkdir(evidence, { recursive: true })
    await page.screenshot({ path: evidence+'/ledger-fixture.png' })
    await page.getByRole('button', { name: 'Close', exact: true }).click()

    // Test production transport implementation in the browser, including Web Crypto.
    const result = await page.evaluate(async () => {
      let clock = Date.now(), sent = [], offline = true
      const storage = new Map()
      const ctx = { storage: { get: (k, d) => storage.get(k) ?? d, set: (k, v) => storage.set(k, v) }, rest: async (path, req) => { if (offline) throw Error('offline'); sent.push({ path, ...req }); return { ok: true } } }
      const q = window.latency.spanQueue(ctx, () => clock)
      for (const name of window.latency.UI_METRICS) q.add({ name, start_ms: clock, duration_ms: 25, session_id: 'safe-session', card_id: 'card-1', body: 'PRIVATE', query: 'PRIVATE', host: 'desktop', gateway: 'gateway-1' })
      await q.flush()
      const buffered = q.size()
      clock += 3599000
      offline = false
      await q.flush()
      const drained = q.size()
      q.add({ name: 'ui.session_switch', start_ms: clock, duration_ms: 1 })
      clock += 3600001
      await q.flush()
      return { buffered, drained, expired: q.size(), sent }
    })
    assert.equal(result.buffered, 5)
    assert.equal(result.drained, 0)
    assert.equal(result.expired, 0)
    assert.equal(result.sent.length, 1)
    assert.equal(result.sent[0].path, '/v1/spans')
    assert.equal(result.sent[0].method, 'POST')
    for (const span of result.sent[0].body.spans) {
      assert.match(span.trace_id, /^[a-f0-9]{32}$/)
      assert.match(span.span_id, /^[a-f0-9]{16}$/)
      assert.equal(span.attributes['service.name'], 'hermes-desktop')
      assert.equal(BigInt(span.end_time_unix_nano)-BigInt(span.start_time_unix_nano), 25000000n)
    }
    assert(!JSON.stringify(result.sent).includes('PRIVATE'))
    assert.deepEqual(errors, [])
  } finally { await browser.close(); await server.close() }
})

test('chat proposal Add / target controls, failures and collecting panel row', { timeout: 90000 }, async () => {
  const server = await createServer({ root, configFile: false, resolve: { alias: { '@hermes/plugin-sdk': root+'sdk.js', react: root+'node_modules/react', 'react-dom': root+'node_modules/react-dom' }, dedupe: ['react', 'react-dom'] }, server: { port: 0, host: '127.0.0.1', fs: { allow: [root+'..'] } } })
  await server.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
    const page = await browser.newPage({ viewport: { width: 664, height: 800 } })
    const errors = [], added = []
    page.on('pageerror', e => errors.push(e.message))
    let fail = true
    await page.route('**/api/**', async route => {
      if (route.request().method() === 'POST') {
        if (fail) { fail = false; return route.fulfill({ status: 503, json: { detail: 'retry' } }) }
        const d = route.request().postDataJSON().definition
        added.push(d)
        return route.fulfill({ json: { added: true, definition: { ...d, instrumentation_card: d.kind === 'span' ? { id: 'instrument-1', board: 'default', gateway: 'hermes-hub', profile: 'default' } : undefined } } })
      }
      const data = fixture()
      for (const d of added) data.groups[1].rows.push({ ...d, n: d.kind === 'derived' ? 30 : 0, p50: d.kind === 'derived' ? 10000 : null, p90: d.kind === 'derived' ? 10000 : null, status: d.kind === 'derived' ? 'ok' : 'none', collection_label: d.kind === 'span' ? 'collecting from today' : null, spark, series: spark, slowest: [] })
      return route.fulfill({ json: data })
    })
    await page.goto(server.resolvedUrls.local[0])
    await page.waitForFunction(() => !!window.renderWatch)
    const definition = { id: 'watch.derived', label: 'Decision requested → unblocked', group: 'Cards & workers', kind: 'derived', source: 'kanban', start: 'decision_requested', end: 'unblocked', unit: 'ms', target_p90: 60000 }
    const encode = d => Buffer.from(JSON.stringify(d)).toString('base64url')
    const encoded = encode(definition)
    await page.evaluate(d => window.renderWatch(d, true), encoded)
    const card = page.getByTestId('watch-proposal')
    await card.waitFor()
    assert.equal(added.length, 0, 'render is inert')
    assert(await card.getByRole('button', { name: 'Add', exact: true }).isDisabled(), 'streaming is inert')
    assert.match(await card.innerText(), /Start[\s\S]*decision_requested[\s\S]*End[\s\S]*unblocked[\s\S]*Target p90[\s\S]*History[\s\S]*30 days/)
    await page.evaluate(d => window.renderWatch(d), encoded)
    await card.getByRole('button', { name: 'Change target' }).click()
    await card.getByLabel('Target p90 (ms)').fill('0')
    assert(await card.getByRole('button', { name: 'Add', exact: true }).isDisabled())
    await card.getByLabel('Target p90 (ms)').fill('1500')
    await card.getByRole('button', { name: 'Add', exact: true }).click()
    await card.getByRole('alert').waitFor()
    await card.getByRole('button', { name: 'Add', exact: true }).click()
    await card.getByRole('status').waitFor()
    assert.equal(added.length, 1)
    assert.equal(added[0].target_p90, 1500)
    await page.evaluate(d => window.renderWatch(d), encode({ ...definition, id: 'watch.span', label: 'Submit → unblocked', kind: 'span', source: 'spans', start: 'decision.submit' }))
    await card.getByRole('button', { name: 'Add', exact: true }).click()
    await card.getByRole('status').waitFor()
    assert.match(await card.innerText(), /collecting from today/)
    await card.getByRole('button', { name: 'Instrumentation: instrument-1' }).waitFor()
    await page.getByRole('button', { name: 'Latency', exact: true }).click()
    await page.locator('[data-metric="watch.span"]').waitFor()
    assert.match(await page.locator('[data-metric="watch.span"]').innerText(), /collecting from today/)
    await page.locator('[data-metric="watch.derived"]').click()
    await page.getByTestId('metric-detail').waitFor()
    assert.equal(await page.getByTestId('target-line').count(), 1)
    const evidence = process.env.LATENCY_EVIDENCE_DIR || root+'evidence'
    await mkdir(evidence, { recursive: true })
    await page.screenshot({ path: evidence+'/watch-fixture.png' })
    assert.deepEqual(errors, [])
  } finally { if (browser) await browser.close(); await server.close() }
})

test('Gateway execution timing tab renders surfaces, phases, health, fallback and stays 640px wide', { timeout: 90000 }, async () => {
  const server = await createServer({ root, configFile: false, resolve: { alias: { '@hermes/plugin-sdk': root+'sdk.js', react: root+'node_modules/react', 'react-dom': root+'node_modules/react-dom' }, dedupe: ['react', 'react-dom'] }, server: { port: 0, host: '127.0.0.1', fs: { allow: [root+'..'] } } })
  await server.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
    const page = await browser.newPage({ viewport: { width: 664, height: 800 } })
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    let gwCalls = 0
    let failNextGw = true
    const gwFixture = {
      api: 1,
      at: 1796055000,
      has_execution_timings: true,
      processes: [{ role: 'gateway', pid: 1001, alive: true, uptime_s: 3600, cpu_s: 900, accounted_cpu_s: 720, unaccounted_cpu_s: 180, cores: 1.5, accounted_pct: 80, gen2_runs: 14, gen2_wall_s: 8.2, gen2_max_wall_ms: 820, slow_callbacks: 5, slow_callback_threshold_ms: 500, has_execution_timings: true }],
      summary: { total_cores: 1.5, accounted_pct: 80, gen2_runs: 14, gen2_max_wall_ms: 820, slow_callbacks: 5, http_requests: 3200, http_response_mb: 142.5, stage_sample_count: 120 },
      categories: {
        http: { source: 'execution_timings', totals: { count: 3200, errors: 1, wall_ms_sum: 50000 }, rows: [{ key: 'GET /api/plugins/kanban/board', count: 90, errors: 0, p50_ms: 175, p90_ms: 730, p99_ms: 1400, avg_ms: 290, max_ms: 2653, wall_ms_sum: 26100, cpu_ms_sum: 12000, cpu_avg_ms: 133, ttfb_avg_ms: 260, ttfb_max_ms: 2500, queue_avg_ms: 12, queue_max_ms: 90, worker_avg_ms: 240, worker_max_ms: 2300, avg_kb: 48.2, total_mb: 4.2, source: 'execution_timings', phases: [{ name: 'live_build', count: 90, p50_ms: 110, p90_ms: 420, max_ms: 1200, avg_ms: 160, share: 0.55 }, { name: 'shadow', count: 90, p50_ms: 35, p90_ms: 90, max_ms: 210, avg_ms: 40, share: 0.14 }] }] },
        rpc: { source: 'execution_timings', totals: { count: 25, errors: 0, wall_ms_sum: 420 }, rows: [{ key: 'session.prompt', count: 25, errors: 0, p50_ms: 12, p90_ms: 45, p99_ms: 80, avg_ms: 16.8, max_ms: 82, wall_ms_sum: 420, cpu_ms_sum: 100, cpu_avg_ms: 4, queue_avg_ms: 3, queue_max_ms: 15, source: 'execution_timings' }] },
        turn_stages: { source: 'execution_timings', totals: { count: 8, errors: 0, wall_ms_sum: 14400 }, rows: [{ key: 'llm_api_call', count: 8, errors: 0, p50_ms: 1500, p90_ms: 2800, p99_ms: 3200, avg_ms: 1800, max_ms: 3200, wall_ms_sum: 14400, cpu_ms_sum: 120, cpu_avg_ms: 15, source: 'execution_timings' }] },
        api_server: { source: 'execution_timings', totals: { count: 4, errors: 0, wall_ms_sum: 200 }, rows: [{ key: 'POST /v1/chat/completions', count: 4, errors: 0, p50_ms: 40, p90_ms: 80, p99_ms: 80, avg_ms: 50, max_ms: 80, wall_ms_sum: 200, cpu_ms_sum: 20, cpu_avg_ms: 5, source: 'execution_timings' }] },
        control: { source: 'execution_timings', totals: { count: 6, errors: 0, wall_ms_sum: 24 }, rows: [{ key: 'ping', count: 6, errors: 0, p50_ms: 2, p90_ms: 5, p99_ms: 8, avg_ms: 4, max_ms: 8, wall_ms_sum: 24, cpu_ms_sum: 6, cpu_avg_ms: 1, source: 'execution_timings' }] },
      },
      loops: [{ role: 'gateway', name: 'session_panel.feed_tick', runs: 1060, skips: 800, changes: 200, errors: 0, cpu_s: 512, wall_s: 950, cpu_max_ms: 1980, cpu_avg_ms: 483, wall_avg_ms: 896, cpu_pct: 56.9 }],
      unaccounted: [{ role: 'gateway', family: 'session-state', cpu_s: 180, accounted_cpu_s: 0, unaccounted_cpu_s: 180, unaccounted_pct: 100 }],
      gc: [{ role: 'gateway', generation: 2, runs: 14, wall_s: 8.2, cpu_s: 8.1, max_wall_ms: 820, collected: 4200 }],
      slow_callbacks: [{ role: 'gateway', name: 'sync_tick', count: 5, max_ms: 620, total_s: 2.1 }],
      slow_spans: [{ category: 'http', key: 'GET /api/plugins/kanban/board', wall_ms: 2653, cpu_ms: 400, ttfb_ms: 2500, queue_ms: 90, error: false, status: 200, at: 1796054998, role: 'gateway' }],
    }
    await page.route('**/api/**', route => {
      const url = new URL(route.request().url())
      if (url.pathname.endsWith('/v1/gateway')) {
        gwCalls += 1
        if (failNextGw) {
          failNextGw = false
          return route.fulfill({ status: 404, json: { detail: 'Not found' } })
        }
        return route.fulfill({ json: gwCalls === 2 ? { ...gwFixture, has_execution_timings: false } : gwFixture })
      }
      return route.fulfill({ json: fixture(url.searchParams.get('range') || '7d') })
    })
    await page.goto(server.resolvedUrls.local[0])
    await page.getByRole('button', { name: 'Latency', exact: true }).click()
    await page.getByTestId('ledger-panel').waitFor()
    assert.equal(gwCalls, 0, 'opening Ledger view does not call /v1/gateway')
    await page.getByRole('button', { name: 'Gateway', exact: true }).click()
    await page.getByRole('alert').waitFor()
    await page.getByRole('button', { name: 'Retry', exact: true }).click()
    await page.getByTestId('gateway-view').waitFor()
    await page.getByTestId('gateway-fallback-banner').waitFor()
    assert.match(await page.getByTestId('gateway-kpis').innerText(), /1\.5 cores[\s\S]*820ms[\s\S]*3\.2k req/)
    const boardRow = page.locator('[data-gw-key="GET /api/plugins/kanban/board"]')
    await boardRow.click()
    await page.getByTestId('gateway-row-detail').waitFor()
    assert.match(await page.getByTestId('gateway-row-detail').innerText(), /live_build[\s\S]*55%/)
    await page.getByRole('button', { name: /WS RPC/ }).click()
    await page.locator('[data-gw-key="session.prompt"]').waitFor()
    await page.getByRole('button', { name: /Turns/ }).click()
    await page.locator('[data-gw-key="llm_api_call"]').waitFor()
    await page.getByRole('button', { name: /API \/ Ctrl/ }).click()
    await page.locator('[data-gw-key="POST /v1/chat/completions"]').waitFor()
    await page.locator('[data-gw-key="ping"]').waitFor()
    await page.getByRole('button', { name: /Loops & CPU/ }).click()
    await page.locator('[data-loop="session_panel.feed_tick"]').waitFor()
    await page.locator('[data-unaccounted="session-state"]').waitFor()
    await page.getByRole('button', { name: /Slow Spans/ }).click()
    await page.getByTestId('gateway-slow-spans').waitFor()
    assert(await page.locator('.lat-dialog').evaluate(e => Math.round(e.getBoundingClientRect().width)) === 640)
    assert(await page.locator('.lat-dialog').evaluate(e => e.scrollWidth <= e.clientWidth), 'no horizontal overflow in 640px gateway panel')
    const evidence = process.env.LATENCY_EVIDENCE_DIR || root+'evidence'
    await mkdir(evidence, { recursive: true })
    await page.screenshot({ path: evidence+'/gateway-fixture.png' })
    assert.deepEqual(errors, [])
  } finally { if (browser) await browser.close(); await server.close() }
})

test('runtime imports stay within the real Desktop loader contract', async () => {
  const source = await readFile(new URL('../plugin.js', import.meta.url), 'utf8')
  const imports = [...source.matchAll(/from ['"]([^'"]+)['"]/g)].map(m => m[1])
  assert(imports.every(s => ['@hermes/plugin-sdk', 'react', 'react/jsx-runtime', 'react/jsx-dev-runtime'].includes(s)))
})
