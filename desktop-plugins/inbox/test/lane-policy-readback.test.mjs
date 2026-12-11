import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, all, text, SAMPLE_VIEW } from './helpers/loops-ui.mjs'

for (const surface of ['list', 'detail']) {
  test(`${surface}: pause ack must not hide external same-epoch resume`, async () => {
    let paused = false
    const store = m.createStore({ rest: async (path, opts = {}) => {
      if (opts.method === 'POST') return { ok: true, lane: { paused: true, pause_epoch: 7 } }
      const state = { paused, pause_epoch: 7 }
      return path.startsWith('/loops/view') ? { lane_summary: state, governor: state }
        : { available: true, loops: [{ lane: 'sample', ...state }], aurora_lanes: { sample: state } }
    } })
    try {
      store.$loopsGateway.set('local')
      await store.setLaneThrottle('sample', { mode: 'pause', renderedGateway: 'local' })
      const refresh = () => surface === 'detail' ? store.fetchLoopView('sample') : store.fetchLoops({ force: true })
      await refresh()
      const row = () => surface === 'detail' ? store.$loopViewByLane.get().sample.lane_summary : store.$loopsData.get().loops[0]
      assert.equal(row().paused, false)
      paused = true
      await refresh()
      assert.equal(row().paused, false, 'delayed paused read must not undo resume')
    } finally { store.dispose() }
  })
}



test('policy acknowledgement seeds the revision cache and fences stale reads per gateway', async () => {
  let revision = 4
  const store = m.createStore({ rest: async (path, opts = {}) => {
    if (opts.method === 'PUT') return { ok: true, policy: { revision: 5, switches: { 'roles.preset': { effective: 'balanced', active: true } } } }
    if (path === '/lanes/policy/schema') return { switches: [] }
    if (path.endsWith('/role-policy')) return { revision, switches: {} }
    return { available: true, loops: [] }
  } })
  try {
    store.$loopsGateway.set('local')
    await store.fetchLanePolicy('sample')
    await store.updateLaneRolePolicy('sample', { expected_revision: 4, clear: true }, 'local')
    const key = '["local","sample"]'
    assert.equal(store.$lanePolicies.get()[key].policy.revision, 5)
    assert.equal(store.$lanePolicies.get()[key].policy.switches['roles.preset'].active, true)
    await store.fetchLanePolicy('sample', { refresh: true })
    assert.equal(store.$lanePolicies.get()[key].policy.revision, 5)
    revision = 6
    await store.fetchLanePolicy('sample', { refresh: true })
    assert.equal(store.$lanePolicies.get()[key].policy.revision, 6)
    store.$loopsGateway.set('other')
    revision = 1
    await store.fetchLanePolicy('sample')
    assert.equal(store.$lanePolicies.get()['["other","sample"]'].policy.revision, 1)
  } finally { store.dispose() }
})

for (const surface of ['list', 'detail']) {
  test(`${surface}: a confirmed cap clear carries eligibility across stale projections`, async () => {
    let stale = false
    const cleared = { max_concurrent_runs: null, available_actions: [] }
    const store = m.createStore({ rest: async (path, opts = {}) => {
      if (opts.method === 'PUT') return { ok: true, lane: cleared }
      const row = stale ? { max_concurrent_runs: 3, available_actions: ['clear_concurrency'] } : cleared
      return path.startsWith('/loops/view') ? { lane_summary: row, governor: row }
        : { available: true, loops: [{ lane: 'sample', ...row }] }
    } })
    try {
      store.$loopsGateway.set('local')
      await store.setLaneThrottle('sample', { mode: 'uncapped', renderedGateway: 'local' })
      const refresh = () => surface === 'detail' ? store.fetchLoopView('sample') : store.fetchLoops({ force: true })
      await refresh()
      stale = true
      await refresh()
      const row = surface === 'detail' ? store.$loopViewByLane.get().sample.lane_summary : store.$loopsData.get().loops[0]
      assert.equal(row.max_concurrent_runs, null)
      assert.deepEqual(row.available_actions, [])
    } finally { store.dispose() }
  })
}

test('clear action uses CP stored-cap eligibility, not effective pause zero', () => {
  const store = m.createStore({ rest: async () => ({}) })
  try {
    store.$loopsGateway.set('local')
    store.$selectedLoopLane.set('sample')
    store.$selectedLoopTab.set('progress')
    store.$loopsMode.set('detail')
    store.$throttleDrawerOpen.set(true)
    for (const eligible of [false, true]) {
      const state = { paused: true, pause_epoch: 7, max_concurrent_runs: 0,
        available_actions: eligible ? ['resume', 'clear_concurrency'] : ['resume'] }
      store.$loopsData.set({ available: true, gateway: 'local', loops: [{ lane: 'sample', ...state }] })
      store.$loopViewByLane.set({ sample: { ...SAMPLE_VIEW, lane_status: 'active', gateway: 'local', lane_summary: state } })
      const drawer = render(m.LaneDeckRightPane({ store }))
      assert.equal(all(drawer, n => n.props?.['data-action'] === 'throttle-mode-auto').length, Number(eligible))
      const detail = render(m.LoopsPage({ store }))
      assert.equal(all(detail, n => n.props?.['data-action'] === 'clear-legacy-concurrency').length, Number(eligible))
    }
  } finally { store.dispose() }
})
