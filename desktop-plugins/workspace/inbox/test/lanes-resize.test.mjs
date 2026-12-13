import assert from 'node:assert/strict'
import { test } from 'node:test'
import { m, render, slot } from '../test-support/attention-inbox.mjs'

test('Lanes exposes a keyboard separator only while expanded and persists its height', () => {
  const values = new Map()
  const ctx = { rest: async () => ({}), storage: { get: (k, d) => values.get(k) ?? d, set: (k, v) => values.set(k, v) } }
  const store = m.createStore(ctx)
  try {
    store.$loopsData.set({ loops: [{ lane: 'sample', title: 'Sample' }] })
    let tree = render(m.LanesSidebarSection({ store }))
    const divider = slot(tree, 'lanes-section-resize')[0]
    assert.ok(divider, 'expanded Lanes has a resize separator')
    assert.equal(divider.props.role, 'separator')
    assert.equal(divider.props.tabIndex, 0)
    assert.equal(divider.props['aria-orientation'], 'horizontal')
    store.setLanesHeight(460)
    const restored = m.createStore(ctx)
    assert.equal(restored.$lanesHeight.get(), 460)
    restored.dispose()
    store.setLanesHeight(NaN)
    assert.equal(store.$lanesHeight.get(), 460)
    store.$lanesOpen.set(false)
    tree = render(m.LanesSidebarSection({ store }))
    assert.equal(slot(tree, 'lanes-section-resize').length, 0)
    assert.equal(slot(tree, 'lanes-section-list').length, 0)
  } finally { store.dispose() }
})
