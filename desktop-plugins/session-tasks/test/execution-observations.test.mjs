// Consumer-side projector parity moved to core; retain negative authority controls here.
import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('clock movement cannot expire or classify canonical work', async ({ cache, scope, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication(1, { computed_at: 1, next_change_at: 2 })] })
  const el = await mount(); const original = Date.now
  try { Date.now = () => original() + 999999999; await change(() => window.dispatchEvent(new Event('hermes:session-panel-hosting'))) }
  finally { Date.now = original }
  assert.equal(el.querySelector('details').dataset.status, 'running')
  assert.equal(el.querySelector('details').dataset.rev, '1')
})
canonicalTest('legacy raw observations cannot override canonical unknown process state', async ({ plugin, scope }) => {
  const object = publication(1, { session: { processes: [{ id: 'p', state: 'unknown', status: 'running', execution_observations: [{ state: 'running' }] }], subagents: [] } })
  assert.equal(plugin.canonicalChips({ object }, scope)[0].state, 'unknown')
  assert.equal(plugin.chipObservation, undefined)
  assert.equal(plugin.runtimeWorkChanged, undefined)
})
