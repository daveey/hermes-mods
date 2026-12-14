import assert from 'node:assert/strict'
import { test } from 'node:test'
import { m, render, slot } from '../test-support/attention-inbox.mjs'
const { normalizeLaneOrganization } = await import('../client-lane-order.js')

const fixture = () => {
  const values = new Map()
  const ctx = { rest: async () => ({}), storage: { get: (k,d) => values.get(k) ?? d, set: (k,v) => values.set(k, structuredClone(v)) } }
  return { values, ctx, store: m.createStore(ctx) }
}
const names = store => slot(render(m.LanesSidebarSection({ store })), 'lane-table-row').map(n => n.props['data-lane'])

test('metrics, API order and new lane names cannot shuffle saved sidebar order', () => {
  const { store, ctx } = fixture()
  try {
    store.$loopsData.set({ loops: [{ lane: 'beta', running: 9 }, { lane: 'alpha' }, { lane: 'gamma' }] })
    store.reconcileSidebarLanes(['beta', 'alpha', 'gamma'])
    assert.deepEqual(names(store), ['alpha','beta','gamma'])
    store.moveSidebarLane('gamma', '', 'alpha')
    for (let i = 0; i < 6; i++) {
      store.$loopsData.set({ loops: [{ lane: 'alpha', running: i * 4, needs_you: i, tokens_per_min: i * 999 }, { lane: 'gamma', running: 6 - i }, { lane: 'beta', blocked: i, ready: 40 - i }].reverse() })
      assert.deepEqual(names(store), ['gamma','alpha','beta'])
    }
    store.reconcileSidebarLanes(['zeta','aardvark','beta','gamma','alpha'])
    assert.deepEqual(store.$laneOrganization.get().lanes, ['gamma','alpha','beta','aardvark','zeta'])
    const restored = m.createStore(ctx)
    assert.deepEqual(restored.$laneOrganization.get(), store.$laneOrganization.get())
    restored.dispose()
  } finally { store.dispose() }
})

test('section lifecycle retains absent lanes, exact identities and ordering', () => {
  const { store, ctx } = fixture()
  try {
    store.reconcileSidebarLanes(['alpha','beta','gamma'])
    const longId = 'a'.repeat(257)
    store.reconcileSidebarLanes([longId])
    store.moveSidebarLane(longId, '', 'alpha')
    assert.equal(store.$laneOrganization.get().lanes[0], longId)
    store.addSidebarSection('Work')
    store.moveSidebarLane(longId, 'section-1')
    store.moveSidebarLane(longId, '', null)
    store.addSidebarSection('Later')
    store.moveSidebarLane('beta','section-1')
    store.moveSidebarLane('alpha','section-1','beta')
    store.updateSidebarSection('section-1',{ collapsed: true, name: 'Focus' })
    store.moveSidebarSection('section-2','section-1')
    store.reconcileSidebarLanes([])
    store.reconcileSidebarLanes(['gamma'])
    assert.deepEqual(store.$laneOrganization.get().sections.map(s => s.id), ['section-2','section-1'])
    assert.deepEqual(store.$laneOrganization.get().sections[1], { id:'section-1', name:'Focus', collapsed:true, lanes:['alpha','beta'] })
    const restored = m.createStore(ctx)
    assert.deepEqual(restored.$laneOrganization.get(), store.$laneOrganization.get())
    restored.dispose()
    store.removeSidebarSection('section-1')
    assert.deepEqual(store.$laneOrganization.get().lanes,['gamma',longId,'alpha','beta'])
    const before = store.$laneOrganization.get()
    store.moveSidebarLane('gamma', 'missing')
    store.moveSidebarLane('intruder', '')
    store.moveSidebarLane('gamma', '', 'missing')
    store.moveSidebarSection('section-2','missing')
    assert.deepEqual(store.$laneOrganization.get(), before)
  } finally { store.dispose() }
})

test('malformed preferences are sanitized and never create duplicate lanes or sections', () => {
  assert.deepEqual(normalizeLaneOrganization(null), {version:1, sections:[],lanes:[]})
  const got = normalizeLaneOrganization({ version:1, lanes:['a','b',null,'','c','c'], sections:[
    { id:'one', name:'  Focus\u0000 ', collapsed:'false', lanes:['b','b',42,'a'] },
    { id:'one', name:'Duplicate', lanes:['c'] }, null, {id:'bad',name:'   ',lanes:['c']}
  ] })
  assert.deepEqual(got, {version:1,sections:[{id:'one',name:'Focus',collapsed:false,lanes:['b','a']}],lanes:['c']})
})

test('collapsed sections hide their lanes without discarding them and preserve divider', () => {
  const {store} = fixture()
  try {
    store.$loopsData.set({loops:[{lane:'alpha'},{lane:'beta'}]})
    store.reconcileSidebarLanes(['alpha','beta'])
    store.addSidebarSection('Focus')
    store.moveSidebarLane('alpha','section-1')
    store.updateSidebarSection('section-1',{collapsed:true})
    assert.deepEqual(names(store),['beta'])
    const tree = render(m.LanesSidebarSection({store}))
    assert.equal(slot(tree,'lanes-section-resize').length,1)
    assert.equal(slot(tree,'lane-group').length,1)
    assert.equal(slot(tree,'lane-list').length,1)
    assert.equal(slot(tree,'lane-group-header').length,1)
    store.updateSidebarSection('section-1',{collapsed:false})
    assert.deepEqual(names(store),['beta','alpha'])
  } finally {store.dispose()}
})
