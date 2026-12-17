import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep } from '../test-support/attention-inbox.mjs'

function setup() {
  const calls = []
  const pending = []
  let hold = false
  const ctx = {
    storage: { get: (k, f) => f, set() {} },
    rest: async path => {
      calls.push(path)
      if (hold && path.startsWith('/loops')) await new Promise(resolve => pending.push(resolve))
      if (path.startsWith('/loops/view')) return { lane: 'alpha', telemetry: { cards: [] } }
      if (path.startsWith('/loops')) return { available: true, loops: [], workers: [] }
      return { items: [], asks: [], asks_ok: true }
    }
  }
  const store = m.createStore(ctx)
  store.$selectedLoopLane.set('alpha')
  store.$selectedLoopCampaign.set('campaign-a')
  return { store, calls, pending, hold: value => { hold = value } }
}
const notify = (store, topic) => store.onAuroraChanged({ payload: { topic, entity_id: 'entity-a' } })
const counts = calls => [calls.filter(p => p.startsWith('/items')).length, calls.filter(p => p === '/loops' || p.startsWith('/loops?')).length, calls.filter(p => p.startsWith('/loops/view')).length]

test('health-only lease suppresses redundant loop polls, expires closed, and retains 60s safety', async () => {
  const realNow = Date.now
  let now = 100_000
  Date.now = () => now
  const { store, calls } = setup()
  const health = healthy => store.onAuroraChanged({ connectionId: 'local', payload: { topic: 'health', healthy } })
  try {
    assert.equal(store.shouldPollLoops(), true, 'no push proof: preserve fallback')
    health(true)
    assert.equal(store.shouldPollLoops(), false)
    now += 24_999
    assert.equal(store.shouldPollLoops(), false)
    now += 1
    assert.equal(store.shouldPollLoops(), true, '25s lease expires even without unhealthy event')
    health(true)
    health(false)
    assert.equal(store.shouldPollLoops(), true, 'disconnect resumes fallback immediately')
    for (let i = 0; i < 5; i++) {
      now += 10_000
      health(true)
      assert.equal(store.shouldPollLoops(), false)
    }
    now += 10_000
    health(true)
    assert.equal(store.shouldPollLoops(), true, 'healthy stream retains 60s safety poll')
    host.activeConnectionId = () => 'other'
    assert.equal(store.shouldPollLoops(), true, 'route change cannot inherit prior route lease')
    await sleep(450)
    assert.deepEqual(calls, [], 'health messages never enqueue reads')
  } finally { store.dispose(); Date.now = realNow }
})

test('health lease requires the current gateway source; foreign and unknown health cannot suppress fallback', () => {
  host.activeConnectionId = () => 'cp-b'
  const { store } = setup()
  store.$loopsGateway.set('cp-b')
  const health = (connectionId, healthy = true) => store.onAuroraChanged({ connectionId, payload: { topic: 'health', healthy } })
  try {
    for (const source of ['cp-a', undefined, '']) {
      health(source)
      assert.equal(store.shouldPollLoops(), true, `unverified source ${source} preserves polling`)
    }
    health('cp-b')
    assert.equal(store.shouldPollLoops(), false, 'matching source establishes lease')
    health('cp-a', false)
    assert.equal(store.shouldPollLoops(), false, 'foreign disconnect cannot revoke matching lease')
    health('cp-b', false)
    assert.equal(store.shouldPollLoops(), true)
    host.activeConnectionId = () => 'cp-a'
    store.$loopsGateway.set('cp-a')
    health('cp-b')
    assert.equal(store.shouldPollLoops(), true, 'old route heartbeat cannot renew new route')
    health('cp-a')
    assert.equal(store.shouldPollLoops(), false)
  } finally { store.dispose() }
})

test('registered loop timer obeys health lease but keeps safety and disconnect fallback', async () => {
  const callbacks = new Map(), disposers = [], intervals = [], calls = []
  const realNow = Date.now
  let now = 100_000
  Date.now = () => now
  globalThis.window = { location: { hash: '#/loops' } }
  m.default.register({
    storage: { get: (k, f) => f, set() {} },
    rest: async path => { calls.push(path); return { items: [], asks: [], available: true, loops: [] } },
    onEvent: (type, callback) => { callbacks.set(type, callback); return () => callbacks.delete(type) },
    onDispose: callback => disposers.push(callback),
    setInterval: (fn, ms) => intervals.push({ fn, ms }), register() {}
  })
  try {
    await sleep(30)
    calls.length = 0
    const tick = intervals.find(i => i.ms === 20_000).fn
    const health = healthy => callbacks.get(m.AURORA_EVENT)({ connectionId: 'local', payload: { topic: 'health', healthy } })
    health(true)
    tick()
    await sleep(20)
    assert.deepEqual(calls, [])
    now += 60_000
    health(true)
    tick()
    await sleep(20)
    assert.equal(counts(calls)[1], 1)
    calls.length = 0
    health(false)
    tick()
    await sleep(20)
    assert.equal(counts(calls)[1], 1)
  } finally { disposers.forEach(fn => fn()); Date.now = realNow; delete globalThis.window }
})

test('CP topics and null resync invalidate portfolio and selected campaign; only cards/sessions/null force items refresh', async () => {
  const { store, calls } = setup()
  try {
    for (const topic of ['cards', 'lanes', 'workers', 'sessions', null]) {
      calls.length = 0
      for (let i = 0; i < 10; i++) notify(store, topic)
      await sleep(460)
      const expectItems = topic === null || topic === 'cards' || topic === 'sessions' ? 1 : 0
      assert.deepEqual(counts(calls), [expectItems, 1, 1], `topic ${topic}`)
      assert.ok(calls.includes('/loops?revalidate=1'), 'push requests SWR without evicting every lane view')
      assert.ok(calls.includes('/loops/view?lane=alpha&campaign=campaign-a&compact=1&refresh=1'))
    }
    calls.length = 0
    for (const topic of [undefined, 'health', 'unknown']) notify(store, topic)
    store.onAuroraChanged({})
    await sleep(460)
    assert.deepEqual(calls, [])
  } finally { store.dispose() }
})

test('hidden invalidations wait for visibility and preserve itemsDirty across telemetry events', async () => {
  globalThis.document = { hidden: true }
  const { store, calls } = setup()
  try {
    notify(store, 'cards')
    notify(store, 'workers')
    await sleep(450)
    assert.deepEqual(calls, [])
    store.$selectedLoopLane.set('beta')
    globalThis.document.hidden = false
    await store.onShow()
    await sleep(460)
    assert.ok(calls.includes('/items?refresh=1'))
    assert.ok(calls.includes('/loops/view?lane=beta&campaign=campaign-a&compact=1&refresh=1'))
    assert.equal(counts(calls)[1], 1)
  } finally { store.dispose(); delete globalThis.document }
})

test('event during push refresh gets one trailing pass; worker-only trailing burst skips redundant items refresh', async () => {
  const { store, calls, hold, pending } = setup()
  try {
    hold(true)
    notify(store, 'cards')
    await sleep(460)
    assert.deepEqual(counts(calls), [1, 1, 1], 'selected view starts before portfolio resolves')
    for (let i = 0; i < 20; i++) notify(store, 'workers')
    await sleep(460)
    assert.deepEqual(counts(calls), [1, 1, 1], 'no overlapping push passes')
    hold(false)
    pending.splice(0).forEach(resolve => resolve())
    await sleep(460)
    assert.deepEqual(counts(calls), [1, 2, 2], 'worker telemetry refreshes loops without forcing /items?refresh=1')
    notify(store, null)
    store.dispose()
    await sleep(460)
    assert.deepEqual(counts(calls), [1, 2, 2])
    notify(store, 'cards')
    await store.onShow()
    await sleep(460)
    assert.equal(counts(calls)[1], 2, 'disposed subscriber cannot schedule loops')
  } finally { store.dispose() }
})

test('push waits out older poll snapshots and makes a fresh read; dispose cancels queued reads', async () => {
  for (const dispose of [false, true]) {
    const { store, calls, hold, pending } = setup()
    try {
      hold(true)
      const older = Promise.all([store.fetchLoops({ silent: true }), store.fetchLoopView('alpha', { campaign: 'campaign-a', silent: true })])
      notify(store, 'sessions')
      await sleep(460)
      assert.deepEqual(counts(calls), [1, 1, 1])
      if (dispose) store.dispose()
      hold(false)
      pending.splice(0).forEach(resolve => resolve())
      await older
      await sleep(80)
      assert.deepEqual(counts(calls), dispose ? [1, 1, 1] : [1, 2, 2])
    } finally { store.dispose() }
  }
})

test('plugin subscription delivers Aurora events and unregisters on disposal without changing fallback polls', async () => {
  const callbacks = new Map()
  const disposers = []
  const intervals = []
  const calls = []
  m.default.register({
    storage: { get: (k, f) => f, set() {} },
    rest: async path => { calls.push(path); return { items: [], asks: [], available: true, loops: [] } },
    onEvent: (type, callback) => { callbacks.set(type, callback); return () => callbacks.delete(type) },
    onDispose: callback => disposers.push(callback),
    setInterval: (fn, ms) => intervals.push({ fn, ms }),
    register() {}
  })
  try {
    await sleep(20)
    calls.length = 0
    assert.equal(typeof callbacks.get(m.AURORA_EVENT), 'function')
    callbacks.get(m.AURORA_EVENT)({ payload: { topic: 'lanes', entity_id: 'alpha' } })
    await sleep(460)
    assert.deepEqual(counts(calls), [0, 1, 0])
    calls.length = 0
    callbacks.get(m.AURORA_EVENT)({ payload: { topic: 'cards', entity_id: 't_1' } })
    await sleep(460)
    assert.equal(counts(calls)[0], 1)
    assert.ok(calls.includes('/items?refresh=1'))
    assert.deepEqual(intervals.map(i => i.ms), [300_000, 20_000])
  } finally { disposers.forEach(fn => fn()) }
  assert.equal(callbacks.size, 0)
})

test('push requests fresh items after an older items read completes', async () => {
  const calls = [], pending = []
  let hold = true
  const store = m.createStore({
    storage: { get: (k, f) => f, set() {} },
    rest: async path => {
      calls.push(path)
      if (path.startsWith('/items')) {
        if (hold) await new Promise(resolve => pending.push(resolve))
        return { items: [], asks: [], asks_ok: true }
      }
      return { available: true, loops: [], workers: [] }
    }
  })
  try {
    const older = store.refresh()
    notify(store, 'cards')
    await sleep(460)
    assert.equal(calls.filter(p => p.startsWith('/items')).length, 1)
    hold = false
    pending.splice(0).forEach(resolve => resolve())
    await older
    await sleep(80)
    assert.ok(calls.includes('/items?refresh=1'), 'post-event read bypasses backend SWR')
  } finally { store.dispose() }
})

test('dispose fences publication from an already running push read', async () => {
  for (const detail of [false, true]) {
    let release
    const store = m.createStore({
      storage: { get: (k, f) => f, set() {} },
      rest: async path => {
        if (path.startsWith(detail ? '/loops/view' : '/loops?')) {
          await new Promise(resolve => { release = resolve })
          return detail ? { lane: 'alpha', marker: 'late' } : { available: true, loops: [{ lane: 'late' }] }
        }
        return path.startsWith('/loops') ? { available: true, loops: [] } : { items: [], asks: [], asks_ok: true }
      }
    })
    store.$selectedLoopLane.set('alpha')
    notify(store, 'cards')
    await sleep(460)
    assert.equal(typeof release, 'function')
    store.dispose()
    release()
    await sleep(40)
    assert.ok(!store.$loopsData.get().loops.some(x => x.lane === 'late'))
    assert.notEqual(store.$loopViewByLane.get()?.alpha?.marker, 'late')
  }
})
