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
  assert.equal(m.HEALTH_PANE_ID, 'health:dashboard')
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

test('register/dispose lifecycle wires chip, main pane, palette command, and polling fallback', async () => {
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  const revealed = []
  host.undismissPane = id => revealed.push(['undismiss', id])
  host.revealPane = id => revealed.push(['reveal', id])

  const regs = []
  const disposers = []
  const intervals = []
  const restCalls = []
  let failNext = false

  let paneDisposed = 0
  const ctx = {
    register: r => {
      regs.push(r)
      return () => { if (r.area === 'panes') paneDisposed++ }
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
  assert.equal(paneReg.data.id, 'health:dashboard')
  assert.equal(paneReg.data.placement, 'main')
  assert.equal(paneReg.data.dock, undefined, 'never sets dock.enforce')
  assert.equal(paneDisposed, 0)

  chipReg.data.onSelect()
  assert.equal(paneDisposed, 1, 'second click on titlebar chip collapses/disposes the pane')

  // Palette action re-opens it
  paletteReg.data.handler()
  assert.equal(regs.filter(r => r.area === 'panes').length, 2, 're-opening mounts pane again')
  paletteReg.data.onSelect()
  await tick()
  assert.deepEqual(revealed.slice(0, 2), [['undismiss', 'health:dashboard'], ['reveal', 'health:dashboard']])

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
