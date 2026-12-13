// node --test: Hermes Fleet Health Desktop plugin — exports, formatters, fallback state, and register/dispose lifecycle.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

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

const m = await import('../plugin.js')
const plugin = m.default
const host = globalThis.__host
const tick = () => new Promise(r => setTimeout(r, 10))

test('module exports and titlebar constants match contract', () => {
  assert.equal(plugin.id, 'health')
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
    incidents: [{ severity: 'critical', component: 'VetterInferenceFailures', detail: 'inference failed' },
      { severity: 'critical', component: 'WorkerClaimBounceStorm', detail: 'claims bounced' }] }
  const store = m.createStore({})
  store.$snapshot.set(snap)
  const nodes = treeNodes(m.HealthDashboardPane({ store }))
  const verdict = nodes.find(n => n.props?.className === 'hh-verdict')
  assert.equal(verdict.props['data-status'], 'critical')
  const badge = nodes.find(n => n.props?.className === 'hh-verdict-badge hh-mono')
  assert.equal(badge.props.children, 79)
  assert.equal(badge.props.style.color, 'var(--foreground)')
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
  const nodes = treeNodes(m.LaneHealthTable({ snapshot }))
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
    assert.match(treeText(m.LaneHealthTable({ snapshot })), /Lane telemetry unavailable/)
  }
  assert.match(treeText(m.LaneHealthTable({ snapshot: { lanes: [snapshot.lanes[1]] }, unhealthyOnly: true })), /No unhealthy lanes/)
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
  assert.match(treeText(m.LaneHealthTable(laneElement.props)), /exampleCRITICAL1\/234561mDEGRADED/)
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
