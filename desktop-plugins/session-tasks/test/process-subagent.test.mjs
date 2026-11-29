import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('empty runtime with source-owned unknown header remains visibly unknown', async ({ cache, scope, mount }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication(1, { header: { ...publication().header, status: 'unknown', colour: 'grey' }, session: { mode: 'idle', turn: {}, processes: [], subagents: [] } })] })
  const el = await mount()
  assert.equal(el.querySelector('details').dataset.status, 'unknown')
})
canonicalTest('process/subagent membership and states come verbatim from canonical publication', async ({ cache, scope, mount, change }) => {
  const wire = cache.begin(scope)
  wire.receive({ type: 'snapshot', rev: 1, objects: [publication(1, { session: { mode: 'running', turn: {}, processes: [{ id: 'p', state: 'waiting', title: 'compile' }], subagents: [{ id: 's', state: 'unknown' }] } })] })
  const el = await mount()
  assert.equal(el.querySelector('[data-session-task="process"]').dataset.state, 'waiting')
  assert.equal(el.querySelector('[data-session-task="subagent"]').dataset.state, 'unknown')
  await change(() => wire.receive({ type: 'state', object: publication(2, { header: { ...publication().header, status: 'idle' }, session: { mode: 'idle', turn: {}, processes: [], subagents: [] } }) }))
  assert.equal(el.textContent, '')
})
canonicalTest('unsupported process inspection stays non-clickable without raw RPC fallback', async ({ plugin }) => {
  const chip = plugin.Chip({ chip: { kind: 'process', state: 'running', label: 'p', inspect: { id: 'p' } }, now: 1 })
  assert.equal(chip.type, 'span')
  assert.equal(chip.props.onClick, undefined)
})
