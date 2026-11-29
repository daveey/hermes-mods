// Replaces obsolete raw-source projections with canonical ownership controls.
import { canonicalTest, assert, publication, card } from './canonical-support.mjs'
canonicalTest('canonical membership, ordering and text are backend owned', async ({ plugin, scope }) => {
  const object = publication(1, { cards: { a: card({ title: 'Scope: do not parse', lifecycle: 'custom', detail: 'exact detail' }), b: card({ key: 'other', linked: false }) } })
  const rows = plugin.canonicalChips({ object }, scope)
  assert.deepEqual(rows.map(r => r.kind), ['card', 'process'])
  assert.equal(rows[0].label, 'Scope: do not parse')
  assert.equal(rows[0].detail, 'exact detail')
  assert.equal(rows[0].state, 'custom')
})
canonicalTest('status and commands cannot fabricate canonical process state', async ({ plugin, scope }) => {
  const object = publication(1, { session: { processes: [{ id: 'p', status: 'running', command: 'make test' }], subagents: [] } })
  assert.equal(plugin.canonicalChips({ object }, scope)[0].state, 'unknown')
})
