import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, all, SAMPLE_VIEW } from './helpers/loops-ui.mjs'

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
      store.$loopsGateway.set('')
      await store.setLaneThrottle('sample', { mode: 'pause', renderedGateway: '' })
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
