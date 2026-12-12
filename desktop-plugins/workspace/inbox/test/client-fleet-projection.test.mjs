import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, render, text, slot, FLEET_BODY } from './helpers/loops-ui.mjs'

const { projectFleet, createFleetReader, EMPTY_FLEET } = await import('../client-fleet-projection.js')
const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } }
const withGateway = (patch) => ({ ...FLEET_BODY, gateways: { ...FLEET_BODY.gateways, ...patch } })

test('projects canonical fleet-capacity/v1 fields without any slot arithmetic', () => {
  const f = projectFleet(FLEET_BODY)
  assert.equal(f.available, true)
  assert.deepEqual(f.totals, { busy: 12, schedulable: 20, free: 8, online: 24, unmatchedReady: 2 })
  assert.deepEqual(f.workers.map(w => [w.name, w.busy, w.schedulable, w.waiting, w.troubleReason]),
    [['worker-a2', 12, 16, 5, null], ['worker-a3', 0, 4, 0, 'draining']])
})

test('non-canonical, incomplete or non-ready fleets are unavailable, never inferred', () => {
  assert.equal(projectFleet(null).available, false)
  assert.equal(projectFleet(withGateway({ capacity_schema: undefined })).reason, 'capacity_schema_unsupported')
  assert.equal(projectFleet(withGateway({ state: 'stale', reason: 'fleet_capacity_stale' })).reason, 'fleet_capacity_stale')
  assert.equal(projectFleet(withGateway({ total_busy_slots: 'x' })).reason, 'capacity_incomplete')
  assert.deepEqual(projectFleet(withGateway({ machines: [{ name: 'w', slots: 4, running: [] }] })).workers, [])
})

test('reader coalesces, rate-limits and reports failure as unavailable', async () => {
  let calls = 0, t = 0
  const $fleet = atom(EMPTY_FLEET)
  const ctx = { api: async () => { calls++; if (calls === 2) throw new Error('boom'); return FLEET_BODY } }
  const read = createFleetReader(ctx, $fleet, { now: () => t })
  await Promise.all([read(), read()])
  assert.equal(calls, 1)
  assert.equal($fleet.get().available, true)
  await read()
  assert.equal(calls, 1, 'repeat inside the minimum gap is served from the store')
  t = 60_000
  await read()
  assert.equal(calls, 2)
  assert.deepEqual([$fleet.get().available, $fleet.get().reason], [false, 'fleet_read_failed'])
})

test('worker strip shows unavailable instead of lane or loop worker data', async () => {
  const store = m.createStore({ rest: async () => ({ available: true, loops: [], workers: [{ name: 'legacy', active: 1, max: 9 }] }) })
  await store.fetchLoops()
  const t = text(slot(render(m.LoopsPage({ store })), 'portfolio-worker-fleet')[0])
  assert.match(t, /unavailable/)
  assert.doesNotMatch(t, /legacy/)
})

test('a synchronous bridge failure does not wedge later reads', async () => {
  let t = 0
  const $fleet = atom(EMPTY_FLEET)
  const ctx = {}
  const read = createFleetReader(ctx, $fleet, { now: () => t })
  await read()
  assert.equal($fleet.get().reason, 'fleet_read_failed')
  ctx.api = async () => FLEET_BODY
  t = 60_000
  await read()
  assert.equal($fleet.get().available, true)
})

test('a failing Loops read does not block the independent fleet read', async () => {
  const calls = []
  const store = m.createStore({
    api: async req => { calls.push(req.path); return withGateway({ total_busy_slots: 0 }) },
    rest: async () => { throw new Error('loops down') }
  })
  await store.fetchLoops()
  await store.refreshFleet()
  assert.ok(calls.some(p => p.startsWith('/api/plugins/runners/v1/fleet')))
  assert.equal(store.$loopsFleet.get().available, true)
})

test('a hub resolved after a spoke read is not suppressed by the rate limit', async () => {
  const seen = []
  const $fleet = atom(EMPTY_FLEET)
  globalThis.window = { hermesDesktop: { connections: [] } }
  try {
    const read = createFleetReader({ api: async r => { seen.push(r.connectionId); return FLEET_BODY } }, $fleet, { now: () => 0 })
    await read('spoke')
    window.hermesDesktop.connections = [{ id: 'my-hub', label: 'Hermes hub' }]
    await read('spoke')
    assert.deepEqual(seen, ['spoke', 'my-hub'])
  } finally { delete globalThis.window }
})

test('switching fallback connections is not suppressed and joins only same-target reads', async () => {
  const seen = []
  const $fleet = atom(EMPTY_FLEET)
  const read = createFleetReader({ api: async r => { seen.push(r.connectionId); return FLEET_BODY } }, $fleet, { now: () => 0 })
  await Promise.all([read('a'), read('a')])
  await read('b')
  assert.deepEqual(seen, ['a', 'b'])
})

test('a stale response cannot overwrite a newer connection and limits are per connection', async () => {
  const $fleet = atom(EMPTY_FLEET)
  let release
  const slow = new Promise(r => { release = r })
  const seen = []
  const api = async r => {
    seen.push(r.connectionId)
    if (r.connectionId === 'old') { await slow; throw new Error('late failure') }
    return FLEET_BODY
  }
  const read = createFleetReader({ api }, $fleet, { now: () => 0 })
  const first = read('old')
  await new Promise(r => setTimeout(r, 5))
  await read('new')
  release()
  await first
  assert.equal($fleet.get().available, true, 'late failure from the older read is discarded')
  await read('old') // old read started at t=0 is still inside the gap
  await read('new')
  assert.deepEqual(seen, ['old', 'new'])
})

test('A -> B -> A inside the rate limit shows A\'s own fleet', async () => {
  const $fleet = atom(EMPTY_FLEET)
  const api = async r => withGateway({ total_busy_slots: r.connectionId === 'a' ? 1 : 7 })
  const read = createFleetReader({ api }, $fleet, { now: () => 0 })
  await read('a'); await read('b'); await read('a')
  assert.equal($fleet.get().totals.busy, 1)
})

test('returning to a connection whose read is still in flight publishes its result', async () => {
  const $fleet = atom(EMPTY_FLEET)
  let release
  const slow = new Promise(r => { release = r })
  const api = async r => { if (r.connectionId === 'a') await slow; return withGateway({ total_busy_slots: r.connectionId === 'a' ? 1 : 7 }) }
  const read = createFleetReader({ api }, $fleet, { now: () => 0 })
  const a1 = read('a')
  await new Promise(r => setTimeout(r, 5))
  await read('b')
  const a2 = read('a')
  await new Promise(r => setTimeout(r, 5))
  release()
  await Promise.all([a1, a2])
  assert.equal($fleet.get().totals.busy, 1)
})

test('switching connection clears the previous connection while the new read is pending', async () => {
  const $fleet = atom(EMPTY_FLEET)
  let release
  const slow = new Promise(r => { release = r })
  const api = async r => { if (r.connectionId === 'b') await slow; return FLEET_BODY }
  const read = createFleetReader({ api }, $fleet, { now: () => 0 })
  await read('a')
  assert.equal($fleet.get().available, true)
  const b = read('b')
  await new Promise(r => setTimeout(r, 5))
  assert.equal($fleet.get().available, false)
  release(); await b
  assert.equal($fleet.get().available, true)
})

test('overlapping hub discovery cannot publish an older connection over a newer one', async () => {
  const $fleet = atom(EMPTY_FLEET)
  const gate = {}
  const p = new Promise(r => { gate.go = r })
  globalThis.window = { hermesDesktop: { connections: { list: async () => { await p; return [] } } } }
  try {
    const api = async r => withGateway({ total_busy_slots: r.connectionId === 'a' ? 12 : 7 })
    const read = createFleetReader({ api }, $fleet, { now: () => 0 })
    const a = read('a')
    const b = read('b')
    gate.go()
    await Promise.all([a, b])
    assert.equal($fleet.get().totals.busy, 7)
  } finally { delete globalThis.window }
})

test('hub removal falls back to the spoke without leaving hub capacity displayed', async () => {
  const $fleet = atom(EMPTY_FLEET)
  let release
  const slow = new Promise(r => { release = r })
  globalThis.window = { hermesDesktop: { connections: [{ id: 'my-hub', label: 'hub' }] } }
  try {
    const api = async r => { if (r.connectionId === 'spoke') await slow; return withGateway({ total_busy_slots: r.connectionId === 'spoke' ? 2 : 12 }) }
    let t = 0
    const read = createFleetReader({ api }, $fleet, { now: () => t })
    await read('spoke')
    assert.equal($fleet.get().totals.busy, 12)
    window.hermesDesktop.connections = []
    t = 60_000
    const p = read('spoke')
    await new Promise(r => setTimeout(r, 5))
    assert.equal($fleet.get().available, false)
    release(); await p
    assert.equal($fleet.get().totals.busy, 2)
  } finally { delete globalThis.window }
})

test('Loops fallback gateway is also used for the fleet read', async () => {
  const seen = []
  const store = m.createStore({
    api: async r => { seen.push(r.connectionId); return FLEET_BODY },
    rest: async () => ({ available: true, loops: [], workers: [] })
  })
  await store.fetchLoops()
  await new Promise(r => setTimeout(r, 20))
  assert.ok(seen.length >= 1)
})

test('a cached ready section whose producer snapshot is old is unavailable', () => {
  const old = new Date(Date.now() - 120_000).toISOString()
  assert.equal(projectFleet(withGateway({ snapshot_at: old })).reason, 'fleet_capacity_stale')
  assert.equal(projectFleet(withGateway({ snapshot_at: undefined })).reason, 'fleet_capacity_stale')
})

test('an accepted snapshot is retired when it crosses its freshness bound', async () => {
  const $fleet = atom(EMPTY_FLEET)
  const soon = new Date(Date.now() - 29_950).toISOString() // expires in ~50ms
  const read = createFleetReader({ api: async () => withGateway({ snapshot_at: soon }) }, $fleet)
  await read('a')
  assert.equal($fleet.get().available, true)
  await new Promise(r => setTimeout(r, 120))
  assert.deepEqual([$fleet.get().available, $fleet.get().reason], [false, 'fleet_capacity_stale'])
})

test('fleet follows the gateway that last served Loops, not the routed one, once a read picked another', async () => {
  const prev = [host.activeConnectionId, host.state.gateways]
  host.activeConnectionId = () => 'a'
  host.state.gateways = { get: () => [{ id: 'a', kind: 'ssh' }, { id: 'b', kind: 'ssh' }] }
  try {
    const seen = []
    const store = m.createStore({
      api: async r => { seen.push(r.connectionId); return FLEET_BODY },
      rest: async (_p, o) => { if (o.connectionId === 'a') throw new Error('down'); return { available: true, loops: [{ id: 1 }], workers: [] } }
    })
    await store.fetchLoops()
    await new Promise(r => setTimeout(r, 20))
    assert.equal(store.$loopsGateway.get(), 'b')
    assert.equal(seen[seen.length - 1], 'b')
  } finally { [host.activeConnectionId, host.state.gateways] = prev }
})

test('fleet returns to the primary gateway when it recovers after a fallback', async () => {
  const prev = [host.activeConnectionId, host.state.gateways]
  host.activeConnectionId = () => 'a'
  host.state.gateways = { get: () => [{ id: 'a', kind: 'ssh' }, { id: 'b', kind: 'ssh' }] }
  try {
    let aDown = true
    const seen = []
    const store = m.createStore({
      api: async r => { seen.push(r.connectionId); return withGateway({ total_busy_slots: r.connectionId === 'a' ? 1 : 2 }) },
      rest: async (_p, o) => { if (o.connectionId === 'a' && aDown) throw new Error('down'); return { available: true, loops: [{ id: 1 }], workers: [] } }
    })
    await store.fetchLoops()
    await new Promise(r => setTimeout(r, 20))
    assert.equal(store.$loopsGateway.get(), 'b')
    assert.equal(store.$loopsFleet.get().totals.busy, 2)
    aDown = false
    await store.fetchLoops({ force: true })
    await new Promise(r => setTimeout(r, 20))
    assert.equal(store.$loopsGateway.get(), 'a')
    assert.equal(store.$loopsFleet.get().totals.busy, 1)
  } finally { [host.activeConnectionId, host.state.gateways] = prev }
})

test('the Loops poll tick refreshes fleet on its own cadence, even when Loops polling is gated', async () => {
  const prev = [host.state.focusedStoredSessionId, host.state.gateways, Date.now]
  const ticks = []
  const handlers = {}
  let fleetReads = 0
  let t = Date.now()
  Date.now = () => t
  globalThis.window = { addEventListener() {}, removeEventListener() {}, location: { hash: '#/loops' }, hermesDesktop: { api: async r => { if (r.path.startsWith('/api/plugins/runners/v1/fleet')) fleetReads++; return FLEET_BODY } } }
  try {
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    m.default.register({
      storage: { get: (k, f) => f, set() {} },
      rest: async () => ({ items: [] }),
      setInterval: fn => ticks.push(fn),
      onEvent: (name, fn) => { handlers[name] = fn; return () => {} },
      register() {},
      onDispose() {}
    })
    const poll = ticks[ticks.length - 1]
    // A healthy Aurora lease on the routed gateway gates Loops safety polls to one per minute.
    handlers['plugin.session-panel.aurora']({ connectionId: 'local', payload: { topic: 'health', healthy: true } })
    poll(); await new Promise(r => setTimeout(r, 20))
    const first = fleetReads
    t += 10_000
    handlers['plugin.session-panel.aurora']({ connectionId: 'local', payload: { topic: 'health', healthy: true } })
    poll(); await new Promise(r => setTimeout(r, 20))
    assert.ok(first >= 1)
    assert.ok(fleetReads > first, 'fleet is read on the second tick although Loops polling is gated')
  } finally {
    delete globalThis.window
    ;[host.state.focusedStoredSessionId, host.state.gateways, Date.now] = prev
  }
})
