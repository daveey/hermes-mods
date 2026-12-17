// node --test: Hermes Fleet Health Desktop plugin — exports, formatters, fallback state, and register/dispose lifecycle.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'
import { readModuleGraph } from '../../workspace/throughput/tests/module-graph.mjs'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const PANES_AREA = "panes";' +
    'export const PALETTE_AREA = "palette";' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=()=>{};', shortCircuit: true }
  if (spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const entry = new URL('../plugin.js', import.meta.url)
// Validate the Desktop loader's import rules, then let Node load the real files.
// The hook only substitutes the SDK and React imports.
await readModuleGraph(entry)
const m = await import(entry.href)
const plugin = m.default
const model = await import('../snapshot-model.js')
const { latencySlaChecks } = model
test('latency tables show endpoint and panel current p95, producer budget and unknowns', () => {
  const domain = { checks: [
    { id: 'endpoint_sla', name: 'GET /api/status p95', lens: 'slow', value: '850ms', threshold: '< 500ms', status: 'degraded' },
    { id: 'lane_deck_load', name: 'Lane Deck p95', lens: 'slow', value: null, threshold: '< 2s', status: 'unknown' },
    { id: 'session_panel_load', name: 'Session panel p95', lens: 'slow', value: '0ms', threshold: '< 1s', status: 'healthy' },
    { name: 'CPU', lens: 'slow', value: '90%' }, { name: 'Restart', lens: 'crashes' }
  ] }
  assert.equal(latencySlaChecks(domain).length, 3)
  const table = m.LatencySlaTable({ domain })
  const text = treeText(table)
  for (const expected of ['Current p95', 'SLA budget', '850ms', '< 500ms', '—', '< 2s', '0ms', '< 1s', 'unknown']) assert.ok(text.includes(expected), expected)
  assert.match(treeText(m.LatencySlaTable({ domain: {} })), /Latency SLA data unavailable/)
})

test('aggregate-only snapshots explicitly expose missing endpoint and side-panel SLA data', () => {
  const snapshot = { domains: { 'aurora-cp': { checks: [
    { name: 'CP GET p95 latency', lens: 'slow', value: '25ms', threshold: '< 500ms', status: 'healthy' }
  ] } } }
  const { missingLatencySlaCoverage } = model
  assert.deepEqual(missingLatencySlaCoverage(snapshot), ['Per-endpoint', 'Lane Deck', 'Session panel'])
  const text = treeText(m.LatencySlaCoverage({ snapshot }))
  assert.match(text, /Per-endpoint, Lane Deck, Session panel SLA data unavailable/)
  assert.match(text, /No p95 or SLA budget supplied/)
  assert.doesNotMatch(text, /healthy|500ms/)
  const complete = { domains: { desktop: { checks: [
    { id: 'endpoint_sla', name: 'GET /api/status p95', lens: 'slow', value: '1ms', threshold: '< 500ms' },
    { id: 'lane_deck_load', lens: 'slow', value: 0, threshold: '< 2s' },
    { id: 'session_panel_load', lens: 'slow', value: '1ms', threshold: '< 1s' }
  ] } } }
  assert.deepEqual(missingLatencySlaCoverage(complete), [])
  assert.equal(m.LatencySlaCoverage({ snapshot: complete }), null)
  assert.deepEqual(missingLatencySlaCoverage(null), ['Per-endpoint', 'Lane Deck', 'Session panel'])
})

test('aggregate endpoint labels and incomplete healthy rows never imply SLA coverage', () => {
  const snapshot = { domains: { desktop: { checks: [
    { name: 'All endpoints p95 latency', lens: 'slow', status: 'healthy', value: '5ms', threshold: '< 1s' },
    { id: 'lane_deck_load', lens: 'slow', status: 'healthy' },
    { id: 'session_panel_load', lens: 'slow', status: 'healthy', value: '1ms' }
  ] } } }
  assert.deepEqual(model.missingLatencySlaCoverage(snapshot), ['Per-endpoint', 'Lane Deck', 'Session panel'])
  const render = node => node == null || typeof node !== 'object' ? node :
    typeof node.type === 'function' ? render(node.type(node.props)) :
      { ...node, props: { ...node.props, children: [node.props?.children].flat(Infinity).map(render) } }
  const section = render(m.LatencySlaSection({ snapshot }))
  assert.match(treeText(section), /Per-endpoint, Lane Deck, Session panel SLA data unavailable/)
  const rows = treeNodes(section).filter(n => n.type === 'tr')
  for (const id of ['lane_deck_load', 'session_panel_load']) {
    const row = rows.find(n => treeText(n).includes(id))
    assert.match(treeText(row), /unknown/)
    assert.doesNotMatch(treeText(row), /healthy/)
  }
})

const attritionFixture = () => ({ available: true, window: '24h', gross_tokens: 1000,
  direct_waste_tokens: 250, direct_waste_pct: 25,
  buckets: ['waste', 'in_flight', 'interactive', 'shipped'].map((kind, i) => ({ id: kind, label: kind, kind, tokens: [250, 150, 100, 500][i] })),
  cache_miss_tax: { eligible_input_tokens: 500, cache_read_tokens: 300, tokens: 100, pct: 10, target_hit_pct: 80 } })

test('token formatter uses compact units and unknowns', () => {
  for (const [n, text] of [[5.2e9, '5.20B'], [344.9e6, '344.9M'], [18700, '18.7k'], [0, '0'], [null, '—']]) assert.equal(model.fmtTokens(n), text)
})

test('attrition collapsed summary, boundaries, and unavailable fallback', () => {
  for (const [pct, status] of [[0, 'healthy'], [24.99, 'healthy'], [25, 'degraded'], [44.99, 'degraded'], [45, 'critical'], [100, 'critical']]) {
    const panel = m.TokenAttritionPanel({ attrition: { ...attritionFixture(), direct_waste_pct: pct } })
    assert.equal(panel.props['data-status'], status)
    assert.equal(treeNodes(panel).filter(n => n.type === 'table').length, 0)
    assert.equal(treeNodes(panel).find(n => n.type === 'button').props['aria-expanded'], false)
  }
  assert.match(treeText(m.TokenAttritionPanel({ attrition: attritionFixture() })), /1.0k spent · 25% wasted \(250\) · 50% shipped · 60% cache hit/)
  assert.equal(m.TokenAttritionPanel({}), null)
  const unknown = m.TokenAttritionPanel({ attrition: { available: false, reason: 'warming' }, expanded: ['panel:attrition'] })
  assert.equal(unknown.props['data-status'], 'unknown')
  assert.match(treeText(unknown), /Unavailable · warming/)
  assert.equal(treeNodes(unknown).filter(n => n.type === 'button' || n.type === 'table').length, 0)
  assert.equal(m.TokenAttritionPanel({ attrition: { ...attritionFixture(), gross_tokens: 0 } }).props['data-status'], 'unknown')
})

test('attrition disclosure persists, waterfall is MECE and toolbar includes present panel', () => {
  const old = globalThis.localStorage
  const saved = new Map()
  globalThis.localStorage = { getItem: k => saved.get(k), setItem: (k, v) => saved.set(k, v) }
  try {
    const store = m.createStore({})
    store.$snapshot.set({ status: 'healthy', domains: {}, token_attrition: attritionFixture() })
    const panel = () => { const n = treeNodes(m.HealthDashboardPane({ store })).find(n => n.type === m.TokenAttritionPanel); return n.type(n.props) }
    const button = label => treeNodes(m.HealthDashboardPane({ store })).find(n => n.type === 'button' && treeText(n) === label)
    treeNodes(panel()).find(n => n.type === 'button').props.onClick()
    assert.ok(m.createStore({}).$expanded.get().includes('panel:attrition'))
    const nodes = treeNodes(panel())
    assert.deepEqual(nodes.filter(n => n.type === 'th' && n.props.scope === 'col').map(treeText), ['Bucket', 'Tokens', '% Gross', 'Remaining', 'Uncached'])
    assert.deepEqual(nodes.find(n => n.type === 'tbody').props.children.map(r => r.props.children.slice(1).map(treeText)), [
      ['250', '25%', '750', '—'], ['150', '15%', '600', '—'], ['100', '10%', '500', '—'], ['500', '50%', '0', '—']
    ])
    assert.match(treeText(panel()), /Orthogonal Prompt-Cache Tax · 100 \(10% of gross\) vs 80% target/)
    assert.deepEqual(nodes.find(n => n.props?.className === 'hh-attrition-bar').props.children.map(n => n.props.style.width), ['25%', '15%', '10%', '50%'])
    treeNodes(panel()).find(n => n.type === 'button').props.onClick()
    assert.equal(treeNodes(panel()).filter(n => n.type === 'table').length, 0)
    button('Expand All').props.onClick()
    assert.ok(store.$expanded.get().includes('panel:attrition'))
    button('Collapse All').props.onClick()
    assert.ok(!store.$expanded.get().includes('panel:attrition'))
    store.$snapshot.set({ status: 'healthy', domains: {} })
    button('Expand All').props.onClick()
    assert.ok(!store.$expanded.get().includes('panel:attrition'))
    assert.equal(panel(), null)
  } finally { globalThis.localStorage = old }
})

const host = globalThis.__host
const tick = () => new Promise(r => setTimeout(r, 10))

test('module exports and titlebar constants match contract', () => {
  assert.equal(plugin.id, 'health')
  assert.equal(plugin.version, '1.2.0')
  assert.equal(typeof plugin.register, 'function')
  assert.equal(m.TITLEBAR_AREA, 'titleBar.tools.right')
  assert.equal(m.TITLEBAR_ORDER, 58)
  assert.equal(m.TITLEBAR_SPAN, 5)
  assert.equal(m.POLL_MS, 15_000)
  assert.equal(m.HEALTH_PANE_ID, 'health:health-dashboard')
  assert.equal(m.CANONICAL_DOMAIN_ORDER.length, 8)
})

test('pickHubConnectionId selects hermes-hub, else remote hub, else null', () => {
  assert.equal(m.pickHubConnectionId([{ id: 'local', kind: 'local' }, { id: 'hermes-hub', kind: 'ssh' }]), 'hermes-hub')
  assert.equal(m.pickHubConnectionId([{ id: 'ec2-1', kind: 'ssh', label: 'Primary Hub' }]), 'ec2-1')
  assert.equal(m.pickHubConnectionId([{ id: 'local', kind: 'local', label: 'hub' }]), null)
  assert.equal(m.pickHubConnectionId(null), null)
})

test('downsampleUptimeStrip picks worst status per pair and chipSummary formats readouts', () => {
  const strip24 = [
    'healthy', 'healthy',
    'healthy', 'degraded',
    'degraded', 'critical',
    ...Array(18).fill('healthy')
  ]
  const slots = m.downsampleUptimeStrip(strip24, 12)
  assert.equal(slots.length, 12)
  assert.equal(slots[0], 'healthy')
  assert.equal(slots[1], 'degraded')
  assert.equal(slots[2], 'critical')

  assert.equal(m.chipSummary({ status: 'healthy', incidents: [], uptime_strip: strip24 }).label, 'Health · OK')
  assert.equal(
    m.chipSummary({
      status: 'critical',
      incidents: [{ severity: 'critical' }, { severity: 'critical' }, { severity: 'degraded' }],
      uptime_strip: strip24
    }).label,
    'Health · 2 crit'
  )
  assert.equal(
    m.chipSummary({
      status: 'degraded',
      incidents: [{ severity: 'warning' }, { severity: 'degraded' }],
      uptime_strip: strip24
    }).label,
    'Health · 2 warn'
  )
  assert.equal(m.chipSummary(null, 'ECONNREFUSED').label, 'Health · Offline')
})

test('sortIncidents, orderedDomains, sparklineGeometry, and formatAge helpers', () => {
  const sorted = m.sortIncidents([
    { id: '1', severity: 'degraded', component: 'Z' },
    { id: '2', severity: 'critical', component: 'B' },
    { id: '3', severity: 'critical', component: 'A' }
  ])
  assert.deepEqual(sorted.map(x => x.id), ['3', '2', '1'])

  const snap = m.buildFallbackSnapshot('bridge down', '1h')
  assert.equal(snap.schema_version, 'hermes-health/v1')
  assert.equal(snap.status, 'critical')
  assert.equal(snap.incidents[0].component, 'TelemetryBridgeUnreachable')
  assert.equal(m.orderedDomains(snap).length, 8)
  assert.equal(m.orderedDomains(snap, { unhealthyOnly: true }).length, 8)

  const geom = m.sparklineGeometry([10, 20, 30], { width: 240, height: 52, pad: 4, threshold: 25 })
  assert.equal(geom.coords.length, 3)
  assert.ok(geom.linePath.startsWith('M4,'))
  assert.ok(geom.thresholdY != null)

  const now = Date.UTC(2026, 5, 1, 12, 0, 0)
  assert.equal(m.formatAge(now - 45_000, now), '45s')
  assert.equal(m.formatAge(now - 15 * 60_000, now), '15m')
  assert.equal(m.formatAge(now - 3 * 3600_000, now), '3h 0m')
})

const treeNodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(treeNodes)]
const treeText = node => node == null ? '' : typeof node !== 'object' ? String(node) : [node.props?.children].flat(Infinity).map(treeText).join('')

test('score is separate from worst-domain severity and all critical reasons stay visible', () => {
  const snap = { status: 'critical', score: 79, domains: { a: { status: 'critical' }, b: { status: 'healthy' } },
    incidents: [{ severity: 'critical', domain: 'a', component: 'VetterInferenceFailures', detail: 'inference failed' },
      { severity: 'critical', component: 'WorkerClaimBounceStorm', detail: 'claims bounced' }] }
  const store = m.createStore({})
  store.$snapshot.set(snap)
  const nodes = treeNodes(m.HealthDashboardPane({ store }))
  const verdict = nodes.find(n => n.props?.className === 'hh-verdict')
  assert.equal(verdict.props['data-status'], 'critical')
  const badge = nodes.find(n => n.props?.className === 'hh-verdict-badge hh-mono')
  assert.equal(badge.props.children, 79)
  assert.equal(badge.props.style.color, 'var(--hh-warn)')
  assert.match(treeText(nodes.find(n => n.props?.['data-slot'] === 'health-score-explanation')), /Score averages domain health; severity follows the worst domain/)
  assert.equal(treeText(nodes.find(n => n.props?.['data-slot'] === 'health-critical-reasons')), '2 critical incidents · 1 critical domains: VetterInferenceFailures · WorkerClaimBounceStorm')
  assert.equal(m.chipSummary(snap).status, 'critical')
  assert.match(m.chipSummary(snap).title, /Score 79\/100/)
  assert.match(m.chipSummary(snap).title, /severity follows the worst domain/)
  store.$snapshot.set({ ...snap, incidents: [], domains: { a: { name: 'Domain A', status: 'critical', checks: [{ name: 'BrokenCheck', status: 'critical' }] } } })
  const noIncidents = m.HealthDashboardPane({ store })
  assert.match(treeText(noIncidents), /0 critical incidents · 1 critical domains: Domain A: BrokenCheck/)
  assert.doesNotMatch(treeText(noIncidents), /All monitored domains and telemetry sources are operating within healthy thresholds/)
})

test('lane health sorts worst lane or MQ status first without mutating the snapshot', () => {
  const lanes = [
    { lane: 'healthy', status: 'healthy', merge_queue: { status: 'idle' } },
    { lane: 'unknown', status: 'unknown' },
    { lane: 'warning', status: 'degraded' },
    { lane: 'z-critical', status: 'critical' },
    { lane: 'a-queue', status: 'healthy', merge_queue: { status: 'critical' } }
  ]
  const before = JSON.stringify(lanes)
  assert.deepEqual(m.orderedLanes({ lanes }).map(l => l.lane), ['a-queue', 'z-critical', 'warning', 'unknown', 'healthy'])
  assert.deepEqual(m.orderedLanes({ lanes }, { unhealthyOnly: true }).map(l => l.lane), ['a-queue', 'z-critical', 'warning', 'unknown'])
  assert.equal(JSON.stringify(lanes), before)
  for (const lanes of [undefined, null, {}, [null, 3, {}, { lane: '' }]]) assert.deepEqual(m.orderedLanes({ lanes }), [])
})

test('MQ ages are durations in seconds, preserving zero and rejecting missing/invalid values', () => {
  for (const [value, text] of [[0, '0s'], [59.9, '59s'], [60, '1m'], [3600, '1h 0m'], [90000, '1d 1h'], [null, '—'], [undefined, '—'], [-1, '—'], [Infinity, '—'], ['60', '—']]) {
    assert.equal(m.formatQueueAge(value), text)
  }
})

test('lane table renders all snapshot fields, distinct MQ status, details and unknowns', () => {
  const snapshot = { lanes: [
    { lane: '<example>', status: 'critical', running: 2, max_concurrency: 4, ready: 3, blocked: 5, open_asks: 1,
      detail: 'paused', merge_queue: { depth: 7, oldest_age_seconds: 3661, status: 'degraded', detail: 'queue held' } },
    { lane: 'empty', status: 'healthy', running: 0, max_concurrency: null, ready: 0, blocked: 0, open_asks: 0,
      merge_queue: { depth: 0, oldest_age_seconds: 0, status: 'idle' } },
    { lane: 'missing', status: 'healthy' }
  ] }
  const expanded = ['panel:lanes']
  const nodes = treeNodes(m.LaneHealthTable({ snapshot, expanded }))
  assert.deepEqual(nodes.filter(n => n.type === 'th' && n.props.scope === 'col').map(treeText),
    ['Lane', 'Status', 'Run/max', 'Ready', 'Blocked', 'Asks', 'MQ depth', 'Oldest MQ age', 'MQ status'])
  const rows = nodes.filter(n => n.type === 'tr' && n.props['data-lane'])
  assert.deepEqual(rows.map(n => n.props['data-lane']), ['<example>', 'missing', 'empty'])
  assert.deepEqual(treeNodes(rows[0]).filter(n => n.type === 'td').map(treeText),
    ['CRITICAL', '2/4', '3', '5', '1', '7', '1h 1m', 'DEGRADED'])
  assert.ok(treeNodes(rows[0]).some(n => n.props?.title === 'queue held'))
  assert.ok(treeNodes(rows[0]).some(n => n.props?.title === 'paused'))
  assert.deepEqual(treeNodes(rows[1]).filter(n => n.type === 'td').map(treeText),
    ['HEALTHY', '—/—', '—', '—', '—', '—', '—', 'UNKNOWN'])
  assert.deepEqual(treeNodes(rows[2]).filter(n => n.type === 'td').map(treeText),
    ['HEALTHY', '0/—', '0', '0', '0', '0', '0s', 'IDLE'])
  assert.equal(nodes.some(n => n.props?.dangerouslySetInnerHTML), false)
  for (const snapshot of [{}, { lanes: [] }, m.buildFallbackSnapshot('offline')]) {
    assert.match(treeText(m.LaneHealthTable({ snapshot, expanded })), /Lane telemetry unavailable/)
  }
  assert.match(treeText(m.LaneHealthTable({ snapshot: { lanes: [snapshot.lanes[1]] }, unhealthyOnly: true, expanded })), /No unhealthy lanes/)
})

test('register/dispose lifecycle wires chip, main pane, palette command, and polling fallback', async () => {
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  const revealed = []
  // Match production contribution registration: ctx.register namespaces r.id,
  // and paneVisibility returns false for an unknown (even plausible) ID.
  const panes = new Map([['other:notes', { visible: true, dismissed: false }]])
  host.paneVisibility = id => ({ get: () => panes.get(id)?.visible ?? false })
  host.undismissPane = id => {
    revealed.push(['undismiss', id])
    if (panes.has(id)) panes.get(id).dismissed = false
  }
  host.revealPane = id => {
    revealed.push(['reveal', id])
    if (panes.has(id) && !panes.get(id).dismissed) panes.get(id).visible = true
  }

  const regs = []
  const disposers = []
  const intervals = []
  const restCalls = []
  let failNext = false

  let paneDisposed = 0
  const ctx = {
    register: r => {
      regs.push(r)
      const id = `${plugin.id}:${r.id}`
      if (r.area === 'panes') panes.set(id, { visible: false, dismissed: true })
      return () => { if (r.area === 'panes') { paneDisposed++; panes.delete(id) } }
    },
    onDispose: fn => disposers.push(fn),
    setInterval: (fn, ms) => intervals.push({ fn, ms }),
    rest: async (path, opts) => {
      restCalls.push({ path, opts })
      if (failNext) throw new Error('bridge timeout')
      return {
        schema_version: 'hermes-health/v1',
        status: 'healthy',
        score: 99,
        window: '24h',
        uptime_strip: Array(24).fill('healthy'),
        lenses: { crashes: {}, stuck: {}, slow: {} },
        incidents: [],
        lanes: [{ lane: 'example', status: 'critical', running: 1, max_concurrency: 2, ready: 3, blocked: 4, open_asks: 5,
          merge_queue: { depth: 6, oldest_age_seconds: 90, status: 'degraded' } }],
        domains: { 'aurora-cp': { id: 'aurora-cp', name: 'Aurora CP', status: 'healthy', checks: [] } }
      }
    }
  }

  plugin.register(ctx)
  await tick()

  assert.equal(restCalls.length, 1)
  assert.equal(restCalls[0].path, '/snapshot?window=24h')
  assert.equal(restCalls[0].opts.connectionId, 'hermes-hub')
  assert.equal(intervals.length, 1)
  assert.equal(intervals[0].ms, 15_000)

  const chipReg = regs.find(r => r.area === 'titleBar.tools.right')
  const paletteReg = regs.find(r => r.area === 'palette')

  assert.ok(chipReg, 'registers titlebar chip')
  assert.equal(chipReg.order, 58)
  assert.equal(chipReg.data.span, 5)

  assert.equal(regs.filter(r => r.area === 'panes').length, 0, 'pane stays hidden until toggled open')

  assert.ok(paletteReg, 'registers command palette action')
  assert.equal(paletteReg.data.title, 'Toggle Hermes Fleet Health')

  // First click on chip mounts & reveals the main pane; second click collapses/disposes it
  chipReg.data.onSelect()
  const paneReg = regs.find(r => r.area === 'panes')
  assert.ok(paneReg, 'registers health-dashboard pane on first toggle')
  assert.equal(paneReg.id, 'health-dashboard')
  assert.equal(paneReg.data.id, `${plugin.id}:${paneReg.id}`)
  assert.equal(host.paneVisibility('health:dashboard').get(), false)
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), true)
  assert.equal(paneReg.data.placement, 'main')
  assert.equal(paneReg.data.dock, undefined, 'never sets dock.enforce')
  assert.equal(paneDisposed, 0)
  const paneElement = paneReg.render()
  const laneElement = treeNodes(paneElement.type(paneElement.props)).find(n => n.type === m.LaneHealthTable)
  assert.ok(laneElement, 'registered dashboard includes the lane table')
  assert.equal(laneElement.props.unhealthyOnly, false)
  const lanes = m.LaneHealthTable(laneElement.props)
  button(lanes, '▸ Lane & Merge Queue Health').props.onClick()
  assert.match(treeText(renderLanes(paneElement.props.store)), /exampleCRITICAL1\/234561mDEGRADED/)
  paneElement.props.store.$unhealthyOnly.set(true)
  assert.equal(treeNodes(paneElement.type(paneElement.props)).find(n => n.type === m.LaneHealthTable).props.unhealthyOnly, true)

  chipReg.data.onSelect()
  assert.equal(paneDisposed, 1, 'second click on titlebar chip collapses/disposes the pane')

  // Palette action re-opens it
  paletteReg.data.handler()
  assert.equal(regs.filter(r => r.area === 'panes').length, 2, 're-opening mounts pane again')
  paletteReg.data.onSelect()
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), false, 'palette second invocation hides')
  await tick()
  assert.deepEqual(revealed.slice(0, 2), [['undismiss', m.HEALTH_PANE_ID], ['reveal', m.HEALTH_PANE_ID]])

  // Manual host dismissal leaves the contribution registered; next click must
  // undismiss/reveal it rather than dispose it or add another contribution.
  chipReg.data.onSelect()
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), true, 'chip reopens after palette hide')
  const countBeforeDismiss = regs.filter(r => r.area === 'panes').length
  panes.get(m.HEALTH_PANE_ID).visible = false
  panes.get(m.HEALTH_PANE_ID).dismissed = true
  chipReg.data.onSelect()
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), true)
  assert.equal(regs.filter(r => r.area === 'panes').length, countBeforeDismiss)
  const currentPane = regs.filter(r => r.area === 'panes').at(-1).render()
  const close = treeNodes(currentPane.type(currentPane.props)).find(n => n.props?.['data-slot'] === 'health-close-btn')
  close.props.onClick()
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), false)
  chipReg.data.onSelect()
  assert.equal(host.paneVisibility(m.HEALTH_PANE_ID).get(), true)
  assert.deepEqual(panes.get('other:notes'), { visible: true, dismissed: false })

  // Fallback snapshot when initial fetch fails
  failNext = true
  const store2 = m.createStore(ctx)
  await store2.refresh('1h')
  assert.equal(store2.$snapshot.get().status, 'critical')
  assert.equal(store2.$snapshot.get().incidents[0].component, 'TelemetryBridgeUnreachable')

  // Dispose runs cleanly without throwing
  for (const fn of disposers) fn()
})

test('consecutive poll failures after healthy snapshot transition to offline/critical and recover', async () => {
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  let shouldFail = false
  const ctx = {
    rest: async () => {
      if (shouldFail) throw new Error('hub unreachable')
      return {
        schema_version: 'hermes-health/v1',
        status: 'healthy',
        score: 100,
        window: '24h',
        uptime_strip: Array(24).fill('healthy'),
        lenses: { crashes: {}, stuck: {}, slow: {} },
        incidents: [],
        domains: { 'aurora-cp': { id: 'aurora-cp', name: 'Aurora CP', status: 'healthy', checks: [] } }
      }
    }
  }
  const store = m.createStore(ctx)

  // Initial healthy poll
  await store.refresh('24h')
  assert.equal(store.$snapshot.get().status, 'healthy')
  assert.equal(store.$consecutiveFailures.get(), 0)
  assert.equal(m.chipSummary(store.$snapshot.get(), store.$error.get()).label, 'Health · OK')

  // 1st failure: keeps cached snapshot, records transient error, degrades chip beacon
  shouldFail = true
  await store.refresh('24h')
  assert.equal(store.$consecutiveFailures.get(), 1)
  assert.equal(store.$snapshot.get().status, 'healthy')
  assert.equal(store.$error.get(), 'hub unreachable')
  const warnChip = m.chipSummary(store.$snapshot.get(), store.$error.get())
  assert.equal(warnChip.status, 'degraded')

  // 2nd consecutive failure: replaces stale snapshot with critical unreachable fallback
  await store.refresh('24h')
  assert.equal(store.$consecutiveFailures.get(), 2)
  assert.equal(store.$snapshot.get().status, 'critical')
  assert.equal(store.$snapshot.get().incidents[0].component, 'TelemetryBridgeUnreachable')
  const critChip = m.chipSummary(store.$snapshot.get(), store.$error.get())
  assert.equal(critChip.status, 'critical')
  assert.equal(critChip.label, 'Health · Offline')

  // Recovery resets consecutiveFailures and clears error
  shouldFail = false
  await store.refresh('24h')
  assert.equal(store.$consecutiveFailures.get(), 0)
  assert.equal(store.$error.get(), null)
  assert.equal(store.$snapshot.get().status, 'healthy')
  assert.equal(m.chipSummary(store.$snapshot.get(), store.$error.get()).label, 'Health · OK')
})

const pane = store => m.HealthDashboardPane({ store })
const bySlot = (tree, slot) => treeNodes(tree).find(n => n.props?.['data-slot'] === slot)
const button = (tree, label) => treeNodes(tree).find(n => n.type === 'button' && treeText(n) === label)
const mockStorage = (t, descriptor) => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, ...descriptor })
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous)
    else delete globalThis.localStorage
  })
}

test('health preferences validate and round-trip settings through the actual controls', async t => {
  const storage = new Map([
    ['unrelated', 'keep'],
    [m.PREFS_KEY, 'broken JSON']
  ])
  mockStorage(t, { value: {
    getItem: key => storage.get(key),
    setItem: (key, value) => storage.set(key, value)
  } })
  assert.equal(m.createStore({}).$window.get(), '24h')

  storage.set(m.PREFS_KEY, JSON.stringify({
    window: ['7d'], lens: 'bogus', unhealthyOnly: 'true',
    expanded: ['domain:test', 'domain:test', {}, 'panel:scorejunk', 'lane:', 'incident:\ninvalid', '__proto__']
  }))
  let store = m.createStore({})
  assert.equal(store.$window.get(), '24h')
  assert.equal(store.$lensFilter.get(), null)
  assert.equal(store.$unhealthyOnly.get(), false)
  assert.deepEqual(store.$expanded.get(), ['domain:test'])

  host.state.gateways = { get: () => ['hermes-hub'] }
  const requests = []
  const ctx = { rest: async path => {
    requests.push(path)
    return { schema_version: 'hermes-health/v1', window: '7d', domains: { test: { name: 'Test domain' } } }
  } }
  store = m.createStore(ctx)
  await button(pane(store), '7D').props.onClick()
  button(pane(store), 'Unhealthy Only').props.onClick()
  treeNodes(pane(store)).find(n => n.props?.className === 'hh-lens-card').props.onClick()
  button(pane(store), '▾ Test domain').props.onClick()
  button(pane(store), '▸ Score details').props.onClick()
  const reloaded = m.createStore(ctx)
  assert.equal(reloaded.$window.get(), '7d')
  assert.equal(reloaded.$lensFilter.get(), 'crashes')
  assert.equal(reloaded.$unhealthyOnly.get(), true)
  assert.deepEqual(reloaded.$expanded.get(), ['panel:score'])
  await reloaded.refresh()
  assert.deepEqual(requests, ['/snapshot?window=7d', '/snapshot?window=7d'])
  assert.equal(storage.get('unrelated'), 'keep')
})

test('storage getter and write exceptions leave preferences usable in memory', t => {
  const blocked = { get() { throw Error('disabled') } }
  mockStorage(t, blocked)
  assert.deepEqual(m.createStore({}).$expanded.get(), [])
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: () => JSON.stringify({ window: '1h' }),
    setItem: () => { throw Error('quota') }
  } })
  const store = m.createStore({})
  assert.equal(store.$window.get(), '1h')
  button(pane(store), '▸ Score details').props.onClick()
  button(pane(store), 'Unhealthy Only').props.onClick()
  assert.deepEqual(store.$expanded.get(), ['panel:score'])
  assert.equal(store.$unhealthyOnly.get(), true)
})

test('inline parity disclosures expand together and preserve real mitigation identity and safe links', () => {
  const store = m.createStore({})
  store.$snapshot.set({
    status: 'critical', score: 95, window: '24h',
    domains: { example: { name: 'Example', score: 48, status: 'critical',
      headline: { label: 'Claims', value: 0 }, checks: [{ name: 'Domain check' }] } },
    incidents: [
      { id: 'repair', domain: 'example', severity: 'critical', title: 'Repair incident',
        detail: `See ([https://example.test/run;id=42(step(2))]), http://example.test/docs. "https://example.test/(guide)" https://[::1]/read. https://example.test/o'clock https://example.test/run) https://example.test/run] https://example.test/run} {https://example.test/wrapped} https://example.test/?q=o'clock 'https://example.test/o'clock' https://u'at@example.test/private javascript:alert(1) file:///tmp/x data:text/html,x javascript:https://example.test/trap javascript:"https://example.test/trap" https://u:p@example.test/private https://@example.test/private https:///bad <img src=x>`,
        mitigation: { owner: 'Hermes', state: 'queued', title: 'Repair queue', card_id: 'card-123' } },
      { id: 'unknown', severity: 'degraded', title: 'Unknown incident', repair_card_id: 'legacy-456' }
    ],
    lanes: [{ lane: 'merge', status: 'healthy', cb_tripped: true, paused: true, throttled: true,
      detail: 'Control detail at https://example.test/lane',
      merge_queue: { status: 'idle', blocked_or_failing: true, detail: 'Held detail' } }]
  })
  const collapsed = pane(store)
  for (const label of ['Score details', 'Active Incidents', 'Example']) {
    assert.equal(button(collapsed, `▸ ${label}`).props['aria-expanded'], false)
  }
  assert.match(treeText(bySlot(collapsed, 'health-critical-reasons')), /Repair incident/)
  assert.doesNotMatch(treeText(collapsed), /Domain check/)
  button(collapsed, 'Expand All').props.onClick()
  const expanded = pane(store)
  assert.equal(button(expanded, '▾ Example').props['aria-expanded'], true)
  assert.match(treeText(expanded), /Domain check/)
  const found = treeNodes(expanded)
  assert.deepEqual(found.filter(n => n.type === 'a').map(n => n.props.href),
    ['https://example.test/run;id=42(step(2))', 'http://example.test/docs', 'https://example.test/(guide)', 'https://[::1]/read',
      "https://example.test/o'clock", 'https://example.test/run)', 'https://example.test/run]',
      'https://example.test/run}', 'https://example.test/wrapped', "https://example.test/?q=o'clock",
      "https://example.test/o'clock"])
  assert.ok(found.filter(n => n.type === 'a').every(n => n.props.rel === 'noopener noreferrer' && n.props.target === '_blank'))
  assert.ok(found.every(n => !n.props?.dangerouslySetInnerHTML))
  assert.match(treeText(expanded), /Owner: HermesState: queuedMitigation: Repair queue/)
  assert.match(treeText(expanded), /Owner: UnknownState: UnknownMitigation: Unknown/)
  assert.ok(found.some(n => n.props?.label === 'Copy card-123' && n.props.text === 'card-123'))
  assert.ok(found.some(n => n.props?.label === 'Copy legacy-456' && n.props.text === 'legacy-456'))
  assert.equal(found.some(n => n.type === 'button' && /reset/i.test(treeText(n))), false)

  const laneElement = found.find(n => n.type === m.LaneHealthTable)
  const lanes = laneElement.type(laneElement.props)
  assert.match(treeText(lanes), /HEALTHYCBPAUSEDTHROT/)
  assert.match(treeText(lanes), /IDLEHELD/)
  assert.match(treeText(lanes), /Held detail/)
  assert.equal(treeNodes(lanes).find(n => n.type === 'a').props.href, 'https://example.test/lane')
  button(lanes, '▾ merge').props.onClick()
  assert.equal(store.$expanded.get().includes('lane:merge'), false)
  button(pane(store), 'Expand All').props.onClick()
  button(pane(store), 'Collapse All').props.onClick()
  assert.deepEqual(store.$expanded.get(), [])
  assert.equal(button(renderLanes(store), '▸ Lane & Merge Queue Health').props['aria-expanded'], false)
})

const renderLanes = store => {
  const lanePanel = treeNodes(pane(store)).find(n => n.type === m.LaneHealthTable)
  return lanePanel.type(lanePanel.props)
}

test('lane panel keeps its fleet summary when collapsed and restores its saved disclosure', t => {
  const storage = new Map()
  mockStorage(t, { value: {
    getItem: key => storage.get(key),
    setItem: (key, value) => storage.set(key, value)
  } })
  const snapshot = { lanes: [
    { lane: 'critical MQ', status: 'healthy', merge_queue: { status: 'critical' }, running: 2, blocked: 3 },
    { lane: 'paused', status: 'healthy', paused: true, running: 0, blocked: 4 },
    { lane: 'healthy', status: 'healthy', merge_queue: { status: 'idle' }, running: 5, blocked: 0 }
  ] }
  const store = m.createStore({})
  store.$snapshot.set(snapshot)
  const collapsed = renderLanes(store)
  assert.match(treeText(collapsed), /3 lanes · 1 critical · 1 degraded · 7 running · 7 blocked/)
  assert.equal(treeNodes(collapsed).some(n => n.type === 'table'), false)
  button(collapsed, '▸ Lane & Merge Queue Health').props.onClick()
  const reloaded = m.createStore({})
  reloaded.$snapshot.set(snapshot)
  assert.equal(button(renderLanes(reloaded), '▾ Lane & Merge Queue Health').props['aria-expanded'], true)
  assert.equal(treeNodes(renderLanes(reloaded)).some(n => n.type === 'table'), true)
})

test('active incidents default to Top 15, remember All, and retain every fleet critical reason', t => {
  const storage = new Map()
  mockStorage(t, { value: {
    getItem: key => storage.get(key),
    setItem: (key, value) => storage.set(key, value)
  } })
  const snapshot = { incidents: Array.from({ length: 16 }, (_, i) => ({
    id: `incident-${i}`, title: `Critical reason ${i}`, severity: 'critical',
    since: new Date(Date.UTC(2026, 0, i + 1)).toISOString()
  })) }
  const incidentRows = tree => treeNodes(tree).filter(n => n.props?.['data-incident'])
  const store = m.createStore({})
  store.$snapshot.set(snapshot)
  const collapsed = pane(store)
  assert.equal(incidentRows(collapsed).length, 0)
  for (const incident of snapshot.incidents) {
    assert.ok(treeText(bySlot(collapsed, 'health-critical-reasons')).includes(incident.title))
  }
  button(collapsed, '▸ Active Incidents').props.onClick()
  assert.deepEqual(incidentRows(pane(store)).map(n => n.props['data-incident']),
    m.sortIncidents(snapshot.incidents).slice(0, 15).map(incident => incident.id))
  button(pane(store), 'All').props.onClick()
  const reloaded = m.createStore({})
  reloaded.$snapshot.set(snapshot)
  assert.equal(incidentRows(pane(reloaded)).length, 16)
  button(pane(reloaded), 'Top 15').props.onClick()
  assert.equal(incidentRows(pane(reloaded)).length, 15)
})

test('collapsed domains summarize actual failing checks and plot only recorded trend samples', () => {
  const store = m.createStore({})
  store.$snapshot.set({ domains: {
    example: { name: 'Example', status: 'degraded', unhealthy_checks: 99,
      headline: { label: 'Claims', value: 0 },
      checks: [{ name: 'Lag', status: 'critical', detail: 'Lag detail' },
        { name: 'Depth', status: 'warn' }, { name: 'Capacity', status: 'healthy' }],
      sparkline: { label: 'Queue depth', points: [1, 4, 2] } },
    empty: { status: 'healthy', sparkline: { points: [null, 'invalid'] } }
  } })
  const nodes = treeNodes(pane(store))
  const article = nodes.find(n => n.props?.['data-domain'] === 'example')
  const summary = treeNodes(article).find(n => typeof n.type === 'function')
  const content = summary.type(summary.props)
  assert.match(treeText(article), /Claims · 0/)
  assert.match(treeText(content), /2 unhealthy checks: Lag, Depth/)
  assert.doesNotMatch(treeText(content), /Lag detail|Capacity|99/)
  const miniTrend = bySlot(content, 'health-domain-mini-trend')
  assert.equal(miniTrend.props['aria-label'], 'Queue depth')
  assert.equal(treeNodes(miniTrend).find(n => n.type === 'path').props.d, 'M2,20 L40,2 L78,14')
  const empty = nodes.find(n => n.props?.['data-domain'] === 'empty')
  assert.equal(summary.type(treeNodes(empty).find(n => n.type === summary.type).props), null)
})

test('score colors use reference thresholds and history uses only valid recorded samples', () => {
  for (const [score, color] of [
    [100, 'var(--hh-ok)'], [85, 'var(--hh-ok)'], [84, 'var(--hh-warn)'], [55, 'var(--hh-warn)'],
    [54, '#fb923c'], [30, '#fb923c'], [29, 'var(--hh-crit)'], [0, 'var(--hh-crit)'],
    [null, 'var(--muted-foreground)'], ['99', 'var(--muted-foreground)'], [101, 'var(--muted-foreground)']
  ]) assert.equal(m.scoreColor(score), color)
  const store = m.createStore({})
  store.toggleExpanded('panel:score')
  const snap = { status: 'healthy', score: '99', uptime_strip: ['healthy', 'critical'],
    domains: { a: { status: 'critical', name: 'Actual critical domain', sparkline: { points: [10, 90] } } } }
  store.$snapshot.set(snap)
  assert.match(treeText(pane(store)), /Score — \/ 100/)
  assert.match(treeText(bySlot(pane(store), 'health-critical-reasons')), /Actual critical domain/)
  assert.match(treeText(pane(store)), /No recorded score history/)
  assert.equal(bySlot(pane(store), 'health-score-history'), undefined)

  store.$snapshot.set({ ...snap, score_history: [99, null, '70', 0, 120, 55] })
  const history = bySlot(pane(store), 'health-score-history')
  assert.deepEqual(treeNodes(history).filter(n => n.type === 'title').map(treeText), ['99/100', '0/100', '55/100'])
})

test('freshness distinguishes missing metadata, cached data, stale selections and offline fallback', () => {
  const store = m.createStore({})
  const freshness = () => treeText(bySlot(pane(store), 'health-freshness'))
  assert.match(freshness(), /Waiting/)
  store.$snapshot.set({ score: 80 })
  assert.match(freshness(), /unknown/)
  const now = new Date().toISOString()
  store.$snapshot.set({ score: 80, generated_at: now, cache_age_ms: 0, window: '24h' })
  assert.match(freshness(), /^Fresh/)
  store.$snapshot.set({ score: 80, generated_at: now, cache_age_ms: 1500, window: '24h' })
  assert.match(freshness(), /^Cached/)
  store.$window.set('1h')
  assert.match(freshness(), /Stale · cached snapshot \(24H\)/)
  store.$window.set('24h')
  store.$error.set('timeout')
  assert.match(freshness(), /^Stale/)
  store.$error.set(null)
  store.$snapshot.set({ generated_at: new Date(Date.now() - 60_000).toISOString(), cache_age_ms: 0 })
  assert.match(freshness(), /^Stale/)
  store.$snapshot.set({ sources: { telemetry_bridge: { ok: false } }, cache_age_ms: 0 })
  assert.match(freshness(), /offline/)
})
