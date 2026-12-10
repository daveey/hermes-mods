import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin } from './sdk-mock.mjs'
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
