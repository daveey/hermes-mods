import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, text, slot } from './helpers/loops-ui.mjs'

const card = { id: 'child', status: 'blocked', panel_bucket: 'waiting', transitively_stuck: true }
const view = { telemetry: {
  cards: [card, { id: 'healthy', status: 'blocked', panel_bucket: 'waiting', transitively_stuck: false }],
  dagNodes: [{ key: 'child', deps: ['middle', 'root'] }, { key: 'middle', deps: ['root', 'child'] }, { key: 'root' }],
  rootBlockers: [{ nodeKey: 'root', cardId: 't_root', transitiveUnblocks: 143 }]
} }

test('strict CP waiting evidence shows root ID and published blast radius, cycles dedupe', () => {
  const badge = m.waitingGraphBadge(card, view)
  assert.equal(badge.state, 'stuck')
  assert.equal(badge.label, 'Waiting · behind stuck root: t_root · blast radius 143')
  assert.equal(m.waitingGraphBadge({ ...card, transitively_stuck: false }, view).state, 'active')
  for (const value of [undefined, null, 'true', 1]) assert.equal(m.waitingGraphBadge({ ...card, transitively_stuck: value }, view), null)
  assert.equal(m.waitingGraphBadge({ ...card, effectively_deferred: true }, view), null)
  assert.equal(m.waitingGraphBadge({ ...card, panel_bucket: 'running' }, view), null)
  assert.match(m.waitingGraphBadge(card, {}).label, /root unavailable/)
  const tree = render(m.WaitingGraphBadge({ card, view }))
  assert.equal(slot(tree, 'waiting-graph-badge')[0].props['data-waiting-state'], 'stuck')
  assert.match(text(tree), /t_root.*143/)
})

test('explorer and in-flight feeds paint distinct active and stuck waiting badges', () => {
  const store = m.createStore({ rest: async () => ({}) })
  try {
    store.$loopsMode.set('detail')
    store.$selectedLoopLane.set('test')
    store.$loopViewByLane.set({ test: view })
    store.$selectedLoopTab.set('explorer')
    let tree = render(m.LoopsPage({ store }))
    assert.equal(slot(tree, 'waiting-graph-badge').length, 2)
    assert.match(text(tree), /t_root.*143/)
    store.$selectedLoopTab.set('progress')
    tree = render(m.LoopsPage({ store }))
    assert.equal(slot(tree, 'waiting-graph-badge').length, 2)
  } finally { store.dispose() }
})
