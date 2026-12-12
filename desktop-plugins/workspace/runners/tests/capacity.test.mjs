import test from 'node:test'
import assert from 'node:assert/strict'
import { React, mount, hubHost, loadPlugin } from './sdk-mock.mjs'
const P = await loadPlugin()

test('canonical capacity is not recomputed from card details or throttle estimates', () => {
  const machine = { name: 'worker-a1', state: 'active', slots: 8, running: [],
    slots_source: 'fleet-capacity/v1', busy_slots: 3, schedulable_slots: 5,
    free_schedulable_slots: 2, waiting: 7 }
  const view = { at: Date.now(), gateways: { state: 'ready', capacity_schema: 'fleet-capacity/v1',
    machines: [machine], total_busy_slots: 9, online_worker_slots: 16 },
    ci: { state: 'not_configured', machines: [] } }
  const throttle = { slots: { machines: [{ name: 'worker-a1', allowed: 1 }] } }
  const summary = P.summarize(view, throttle)
  assert.equal(summary.gBusy, 9)
  assert.equal(summary.gSlots, 16)
  assert.equal(summary.workers.busy, 3)
  assert.equal(summary.workers.usable, 5)
  assert.equal(P.slotLimit(machine, { allowed: 1 }), null)
  const group = P.pipGroups(view, throttle)[0]
  assert.ok(group)
  assert.equal(group.pips.filter(p => p === 'busy').length, 3)
  assert.equal(group.pips.filter(p => p === 'free').length, 2)
  assert.equal(group.pips.filter(p => p === 'thr').length, 3)
})

test('canonical panel preserves unavailable capacity without throughput estimates', async () => {
  const now = Date.now()
  for (const state of ['active', 'draining', 'lost']) {
    const machine = { name: 'worker-a1', state, slots: 8, running: [],
      slots_source: 'fleet-capacity/v1', busy_slots: 3, schedulable_slots: 5,
      free_schedulable_slots: 2 }
    const view = { at: now, gateways: { at: now, state: 'ready', capacity_schema: 'fleet-capacity/v1',
      machines: [machine], total_busy_slots: 3, online_worker_slots: 8 },
      ci: { state: 'not_configured', machines: [] } }
    const ui = await mount(React.createElement(P.Panel, { view, now }))
    try {
      const row = ui.container.querySelector('[data-machine="worker-a1"]')
      assert.equal(row.querySelectorAll('.hermes-fleet-slot').length, 8)
      assert.equal(row.querySelectorAll('.hermes-fleet-slot.is-throttled').length, 3)
      assert.equal(row.querySelectorAll('.hermes-fleet-slot.is-unknown.is-throttled').length, 3)
      assert.match(row.querySelector('.hermes-fleet-slot.is-throttled').title, /unavailable.*canonical fleet/i)
      assert.equal(row.querySelector('.hermes-fleet-count').textContent, '3/8')
    } finally { await ui.close() }
  }
})

test('offline canonical occupancy stays lost when card details are unavailable', async () => {
  const now = Date.now()
  const machine = { name: 'worker-lost', state: 'lost', slots: 2, running: [],
    slots_source: 'fleet-capacity/v1', busy_slots: 2, schedulable_slots: 0,
    free_schedulable_slots: 0 }
  const view = { at: now, gateways: { at: now, state: 'ready', capacity_schema: 'fleet-capacity/v1',
    machines: [machine], total_busy_slots: 2, online_worker_slots: 0 },
    ci: { state: 'not_configured', machines: [] } }
  const ui = await mount(React.createElement(P.Panel, { view, now }))
  try {
    const row = ui.container.querySelector('[data-machine="worker-lost"]')
    assert.ok(row)
    assert.equal(row.querySelectorAll('.hermes-fleet-slot.is-lost').length, 2)
    assert.equal(row.querySelectorAll('.hermes-fleet-slot.is-busy').length, 0)
  } finally { await ui.close() }
})

test('CI follows only the explicitly declared owner profile on the primary hub', async () => {
  const calls = []
  const transport = P.createTransport({ rest: async (path, options) => {
    calls.push([path, options.connectionId])
    const owner = path.includes('profile=ci-owner')
    return { contract_version: 1, gateways: { state: 'ready', machines: [], marker: owner ? 'wrong' : 'canonical' },
      ci: owner ? { state: 'ready', machines: [] } :
        { state: 'unavailable', reason: 'owner_profile_mismatch', owner_profile: 'ci-owner', machines: [] } }
  } }, hubHost('primary'))
  const view = await transport.poll()
  assert.deepEqual(calls, [['/v1/fleet?profile=default', 'primary'], ['/v1/fleet?profile=ci-owner', 'primary']])
  assert.equal(view.ci.state, 'ready')
  assert.equal(view.ci.route.targetProfile, 'ci-owner')
  assert.equal(view.gateways.marker, 'canonical')
})

test('stale banner age reflects the frozen producer, not the fresh fetch', async () => {
  const now = Date.now()
  const view = { at: now, gateways: { at: now, state: 'stale', machines: [],
    snapshot_at: new Date(now - 3600000).toISOString() }, ci: { state: 'not_configured', machines: [] } }
  const ui = await mount(React.createElement(P.Panel, { view, now }))
  try { assert.match(ui.container.textContent, /1h/) } finally { await ui.close() }
})
