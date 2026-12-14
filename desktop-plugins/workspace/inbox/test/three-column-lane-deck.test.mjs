import assert from 'node:assert/strict'
import { register } from 'node:module'
import { test } from 'node:test'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; const ls = new Set(); return { get: () => x, set: n => { x = n; for (const fn of [...ls]) fn(n) }, listen: fn => { ls.add(fn); return () => ls.delete(fn) } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes"; export const PANES_AREA = "panes";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const useValue = a => (a && typeof a.get === "function" ? a.get() : a);'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=fn=>{globalThis.__onUseEffect?.(fn)};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../view.js')
const sp = await import('../../session-panel/view.js')
const { atom, host } = await import('@hermes/plugin-sdk')

const sleep = ms => new Promise(r => setTimeout(r, ms))

const { getLaneBlockingAsks } = await import('../client-lane-model.js')
test('shared blocking-ask selector keeps sidebar and Deck counts equal across healthy and stale snapshots', () => {
  const entries = [
    { uid: 'raw', raw: { lane: ' ALPHA ' } },
    { uid: 'context', raw: { context: { lane: 'alpha' } } },
    { uid: 'matched', raw: { lane: 'beta' } },
    { uid: 'other', raw: { lane: 'beta' } },
    { uid: 'resolved', resolvedByAgent: true, raw: { lane: 'alpha' } },
    { uid: 'idea', kind: 'idea_approval', raw: { lane: 'alpha' } },
    { uid: 'raw-idea', raw: { kind: 'idea_approval', lane: 'alpha' } },
    { uid: 'unattributed', raw: {} }, null
  ]
  const matchLoopForEntry = e => e.uid === 'matched' ? { lane: ' Alpha ' } : null
  assert.deepEqual(getLaneBlockingAsks(entries, 'ALPHA', matchLoopForEntry).map(e => e.uid), ['raw', 'context', 'matched'])
  assert.equal(getLaneBlockingAsks(entries).length, 5)
  assert.deepEqual(getLaneBlockingAsks(null, 'alpha'), [])
  assert.equal(getLaneBlockingAsks(entries, 'alpha').length, 2)
  const store = m.createStore({ rest: () => new Promise(() => {}) })
  try {
    store.matchLoopForEntry = matchLoopForEntry
    store.$selectedLoopLane.set('alpha')
    store.$attention.set(entries)
    store.$loopsData.set({ loops: [{ lane: 'alpha', needs_you: 99, next_gate: { hasHumanHold: true } }] })
    for (const healthy of [true, false]) {
      store.$asksHealthy.set({ local: healthy })
      store.$asksMeta.set({ stale: !healthy })
      const rows = m.buildSidebarLaneRows({ loopsData: store.$loopsData.get(), attention: entries, matchLoopForEntry, asksHealthy: { local: healthy } })
      assert.equal(rows[0].needsYou, 3)
      const deck = render(m.LaneDeckRightPane({ store }))
      assert.match(text(slot(deck, 'lane-kpi-waiting')[0]), /Needs You3/)
      store.$laneDeckWaitingScope.set('all')
      assert.match(text(slot(render(m.LaneDeckRightPane({ store })), 'lane-kpi-waiting')[0]), /Needs You5/)
      store.$laneDeckWaitingScope.set('lane')
    }
    const rows = m.buildSidebarLaneRows({ loopsData: { lanes_without_loop: [{ lane: 'alpha' }, { lane: 'ghost', needs_you: 99 }] }, attention: entries, matchLoopForEntry })
    assert.deepEqual(rows.map(r => [r.lane, r.needsYou]), [['alpha', 3]])
  } finally { store.dispose() }
})

test('Lane Deck selection-to-committed-hydration RUM is not a background poll timer', async () => {
  const samples = [], effects = []
  host.rum = { action: (...a) => samples.push(a) }
  const store = m.createStore({ rest: () => new Promise(() => {}) })
  store.$loopsGateway.set('local')
  store.$loopsData.set({ gateway: 'local', loops: [{ lane: 'sample' }] })
  store.selectSidebarLane('sample', { openChat: false })
  globalThis.__onUseEffect = fn => effects.push(fn)
  const paint = () => { m.LaneDeckRightPane({ store }); return effects.splice(0).map(fn => fn()) }
  const cleanup = paint()
  assert.equal(samples.length, 0)
  store.$loopViewByLane.set({ sample: { lane: 'sample', gateway: 'local', active: [], telemetry: { groups: [], dagNodes: [] } } })
  paint()
  assert.equal(samples.length, 1)
  assert.equal(samples[0][0], 'lane_deck_load')
  paint(); assert.equal(samples.length, 1)
  for (const fn of cleanup) if (typeof fn === 'function') fn()
  delete globalThis.__onUseEffect; delete host.rum; store.dispose?.()
})


test('view requests explicitly select compact Deck or full explorer payloads', async () => {
  const seen = []
  const store = m.createStore({ rest: async path => { seen.push(path); return { lane: 'sample' } } })
  try {
    await store.fetchLoopView('sample', { compact: true })
    await store.fetchLoopView('sample', { compact: false, force: true })
    assert.equal(new URLSearchParams(seen[0].split('?')[1]).get('compact'), '1')
    const full = new URLSearchParams(seen[1].split('?')[1])
    assert.equal(full.get('compact'), '0')
    assert.equal(full.get('refresh'), '1')
  } finally { store.dispose() }
})

for (const writer of ['throttle', 'governor']) test(`${writer}: PUT acknowledgement releases drawer before hanging refreshes and fences stale reads`, async () => {
  const reads = []
  let cap = 12
  const store = m.createStore({ rest: (path, opts = {}) => {
    if (opts.method === 'PUT') return Promise.resolve({ ok: true, lane: {
      lane: 'sample', max_concurrent_runs: cap, max_concurrent_runs_set_by: 'human:operator',
      max_concurrent_runs_reason: 'operator_governor', max_concurrent_runs_expires_at: null, paused: false
    } })
    return new Promise(resolve => reads.push({ path, resolve }))
  } })
  const oldLane = { lane: 'sample', max_concurrent_runs: 4, max_concurrent_runs_set_by: 'repopt:watch-main' }
  store.$loopsData.set({ available: true, loops: [oldLane] })
  store.$loopViewByLane.set({ sample: { lane: 'sample', lane_summary: oldLane } })
  store.$selectedLoopLane.set('sample')
  store.$throttleDrawerOpen.set(true)
  try {
    const save = () => writer === 'throttle'
      ? store.setLaneThrottle('sample', { mode: 'uncapped' })
      : store.updateLoopGovernor('sample', { clear_max_concurrent_runs: true })
    let settled = false
    const first = save().then(() => { settled = true })
    await sleep(0)
    assert.equal(store.$loopActionBusy.get(), '', 'PUT, not the projection refresh, owns busy')
    assert.equal(settled, true, 'save returns while GETs remain unresolved')
    assert.equal(store.$localThrottleOverrides.get().sample, undefined, 'ack is committed before dropping optimism')
    assert.equal(store.$loopsData.get().loops[0].max_concurrent_runs, 12)
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs, 12)
    cap = 18
    await save()
    for (const read of reads.splice(0)) read.resolve(read.path.startsWith('/loops/view')
      ? { lane: 'sample', lane_summary: oldLane }
      : { available: true, loops: [oldLane] })
    await sleep(0)
    assert.equal(store.$loopsData.get().loops[0].max_concurrent_runs, 18, 'old list read cannot undo newer save')
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs, 18, 'old detail read cannot undo newer save')
    assert.ok(reads.every(r => !r.path.includes('refresh=1')))
    await first
  } finally {
    for (const read of reads) read.resolve({})
    store.dispose?.()
  }
})

for (const share of [undefined, 25]) test(`ack convergence respects projected fields and fences same-cap stale metadata (share=${share})`, async () => {
  const ack = { lane: 'sample', max_concurrent_runs: 12, max_concurrent_runs_set_by: 'human:operator',
    max_concurrent_runs_reason: 'new-reason', max_concurrent_runs_expires_at: 'new-TTL', max_concurrent_runs_set_at: 'new-time', paused: false,
    ...(share === undefined ? {} : { target_share_pct: share }) }
  const reads = []
  const store = m.createStore({ rest: (path, opts = {}) => opts.method === 'PUT'
    ? Promise.resolve({ ok: true, lane: ack }) : new Promise(resolve => reads.push({ path, resolve })) })
  try {
    await store.setLaneThrottle('sample', { mode: 'uncapped' })
    const settle = async row => {
      const detail = reads.findIndex(r => r.path.startsWith('/loops/view'))
      reads.splice(detail, 1)[0].resolve({ lane: 'sample', lane_summary: row })
      await sleep(0)
    }
    const { target_share_pct, max_concurrent_runs_set_at, ...projected } = ack
    await settle({ ...projected, max_concurrent_runs_reason: 'old-reason', max_concurrent_runs_expires_at: 'old-TTL' })
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs_reason, 'new-reason')
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs_expires_at, 'new-TTL')
    const matching = store.fetchLoopView('sample', { silent: true })
    await settle(projected)
    await matching
    const fresh = store.fetchLoopView('sample', { silent: true })
    await settle({ ...projected, max_concurrent_runs: 20, max_concurrent_runs_set_by: 'another-operator' })
    await fresh
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs, 20, 'summary omits share, but must still converge and accept later authoritative caps')
  } finally {
    for (const read of reads) read.resolve({})
    store.dispose?.()
  }
})

test('saving another lane preserves a converged lane newer authoritative cap on every list surface', async () => {
  const reads = []
  const a = { lane: 'a', max_concurrent_runs: 12, paused: false }
  const b = { lane: 'b', max_concurrent_runs: 8, paused: false }
  const data = row => ({ available: true, loops: [row, b], project_role_mixes: [row, b], lanes_without_loop: [row, b], aurora_lanes: { a: row, b } })
  const store = m.createStore({ rest: (path, opts = {}) => opts.method === 'PUT'
    ? Promise.resolve({ ok: true, lane: path.includes('/a/') ? a : b })
    : new Promise(resolve => reads.push({ path, resolve })) })
  const settleList = async row => {
    const idx = reads.findIndex(r => r.path === '/loops')
    assert.ok(idx >= 0)
    reads.splice(idx, 1)[0].resolve(data(row))
    await sleep(0)
  }
  try {
    store.$loopsData.set(data({ ...a, max_concurrent_runs: 4 }))
    await store.setLaneThrottle('a', { mode: 'uncapped' })
    await settleList(a)
    const newer = store.fetchLoops({ silent: true })
    await settleList({ ...a, max_concurrent_runs: 20 })
    await newer
    await store.setLaneThrottle('b', { mode: 'uncapped' })
    const state = store.$loopsData.get()
    for (const surface of ['loops', 'project_role_mixes', 'lanes_without_loop']) {
      assert.equal(state[surface].find(row => row.lane === 'a').max_concurrent_runs, 20, surface)
      assert.equal(state[surface].find(row => row.lane === 'b').max_concurrent_runs, 8, surface)
    }
    assert.equal(state.aurora_lanes.a.max_concurrent_runs, 20)
  } finally {
    for (const read of reads) read.resolve({})
    store.dispose?.()
  }
})

test('lanes are always uncapped; legacy cap modes cannot send concurrency writes', async () => {
  const writes = []
  const store = m.createStore({ rest: async (path, opts = {}) => {
    if (opts.method === 'PUT' || opts.method === 'POST') writes.push({ path, ...opts })
    return { ok: true, lane: { lane: 'sample', max_concurrent_runs: null, paused: false } }
  } })
  store.$loopsData.set({ available: true, gateway: 'local', loops: [{ lane: 'sample', max_concurrent_runs: 4, available_actions: ['clear_concurrency'],
    max_concurrent_runs_reason: 'red_main_cap [restore_cap=12]', max_concurrent_runs_set_by: 'repopt:watch-main' }] })
  store.$selectedLoopLane.set('sample')
  store.$throttleDrawerOpen.set(true)
  try {
    const tree = render(m.LaneDeckRightPane({ store }))
    const body = text(tree)
    assert.match(body, /Clear legacy concurrency limit/)
    assert.doesNotMatch(body, /Limit lane…|Change limit…|Apply limit|Override CI Guard|Cap 4→12/)
    for (const name of ['lane-throttle-cap-slider', 'lane-throttle-share-slider', 'lane-throttle-cap-input', 'lane-throttle-limit-editor']) {
      assert.equal(slot(tree, name).length, 0, name)
    }
    for (const mode of ['pin', 'pinned', 'burst', 'override_ci', 'override_ci_guard', '__proto__', 'constructor']) {
      assert.equal(await store.setLaneThrottle('sample', { mode, maxConcurrentRuns: 200 }), null)
    }
    assert.equal(writes.length, 0)
    for (const mode of ['uncapped', 'elastic', 'auto']) {
      await store.setLaneThrottle('sample', { mode, maxConcurrentRuns: 200, ttlSeconds: 7200 })
      assert.equal(writes.at(-1).path, '/lanes/sample/throttle')
      assert.deepEqual(writes.at(-1).body, { mode: 'uncapped' })
    }
    for (const mode of ['pause', 'resume']) {
      await store.setLaneThrottle('sample', { mode, maxConcurrentRuns: 0, expectedEpoch: 12, renderedGateway: store.$loopsGateway.get() || 'local' })
      assert.equal(writes.at(-1).path, `/lanes/sample/${mode}`)
      assert.equal(writes.at(-1).method, 'POST')
      assert.deepEqual(writes.at(-1).body, mode === 'resume' ? { expected_epoch: 12 } : {})
    }
    const beforeMissingEpoch = writes.length
    assert.equal(await store.setLaneThrottle('sample', { mode: 'resume', renderedGateway: 'local' }), null)
    assert.equal(writes.length, beforeMissingEpoch)
    await store.updateLoopGovernor('sample', { paused: false, expected_epoch: 8 }, null, store.$loopsGateway.get() || 'local')
    assert.equal(writes.at(-1).path, '/lanes/sample/resume')
    assert.deepEqual(writes.at(-1).body, { expected_epoch: 8 })
    const beforeLegacyWrite = writes.length
    assert.equal(await store.updateLoopGovernor('sample', { max_concurrent_runs: 8, target_share_pct: 25 }), null)
    assert.equal(writes.length, beforeLegacyWrite, 'legacy governor entry rejects cap writes')
    await store.updateLoopGovernor('sample', { clear_max_concurrent_runs: true })
    assert.deepEqual(writes.at(-1).body, { mode: 'uncapped' })
  } finally { store.dispose?.() }
})

test('throttle acknowledgement fences out-of-order detail and aurora dictionary reads', async () => {
  const ack = { lane: 'sample', max_concurrent_runs: 12, max_concurrent_runs_set_by: 'human:operator', paused: false }
  const stale = { ...ack, max_concurrent_runs: 4 }
  const reads = []
  const store = m.createStore({ rest: (path, opts = {}) => opts.method === 'PUT'
    ? Promise.resolve({ ok: true, lane: ack })
    : new Promise(resolve => reads.push({ path, resolve })) })
  store.$loopsData.set({ available: true, loops: [stale], aurora_lanes: { sample: stale } })
  store.$loopViewByLane.set({ sample: { lane: 'sample', lane_summary: stale, governor: stale } })
  try {
    await store.setLaneThrottle('sample', { mode: 'uncapped' })
    const oldView = reads.find(r => r.path.startsWith('/loops/view'))
    const newer = store.fetchLoopView('sample', { silent: true })
    reads.filter(r => r.path.startsWith('/loops/view'))[1].resolve({ lane: 'sample', lane_summary: ack, governor: ack })
    await newer
    oldView.resolve({ lane: 'sample', lane_summary: stale, governor: stale })
    reads.find(r => r.path === '/loops').resolve({ available: true, loops: [stale], aurora_lanes: { sample: stale } })
    await sleep(0)
    assert.equal(store.$loopViewByLane.get().sample.lane_summary.max_concurrent_runs, 12)
    assert.equal(store.$loopViewByLane.get().sample.governor.max_concurrent_runs, 12)
    assert.equal(store.$loopsData.get().aurora_lanes.sample.max_concurrent_runs, 12)
  } finally {
    for (const r of reads) r.resolve({})
    store.dispose?.()
  }
})

test('POST lifecycle acknowledgement releases busy state without waiting for refresh', async () => {
  const reads = []
  const writes = []
  const store = m.createStore({ rest: (path, opts = {}) => {
    if (opts.method === 'POST') {
      writes.push({ path, ...opts })
      return Promise.resolve({ ok: true, lane: { lane: 'sample', paused: path.endsWith('/pause'), pause_epoch: 7, max_concurrent_runs: null } })
    }
    return new Promise(resolve => reads.push({ path, resolve }))
  } })
  try {
    store.$loopsData.set({ loops: [{ lane: 'sample', paused: false, max_concurrent_runs: null }] })
    for (const mode of ['pause', 'resume']) {
      await store.setLaneThrottle('sample', { mode, expectedEpoch: 7, renderedGateway: 'local' })
      assert.equal(store.$loopActionBusy.get(), '')
      assert.equal(store.$localThrottleOverrides.get().sample, undefined)
      assert.equal(store.$loopsData.get().loops.find(row => row.lane === 'sample').paused, mode === 'pause')
      assert.deepEqual(writes.at(-1).body, mode === 'resume' ? { expected_epoch: 7 } : {})
    }
  } finally {
    for (const read of reads) read.resolve({})
    store.dispose?.()
  }
})

test('failed lifecycle write rolls back optimism and never falls back to capped governor', async () => {
  const writes = []
  const store = m.createStore({ rest: async (path, opts = {}) => {
    if (opts.method) { writes.push({ path, ...opts }); throw new Error('404 not found') }
    return {}
  } })
  try {
    assert.equal(await store.setLaneThrottle('sample', { mode: 'pause', renderedGateway: 'local' }), null)
    assert.equal(writes.length, 1)
    assert.equal(writes[0].path, '/lanes/sample/pause')
    assert.equal(store.$localThrottleOverrides.get().sample, undefined)
    assert.equal(store.$loopActionBusy.get(), '')
    assert.equal(store.scheduleThrottleSlider, undefined)
  } finally { store.dispose?.() }
})

function render(node) {
  if (node == null || typeof node !== 'object') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  const c = node.props?.children
  const rc = Array.isArray(c) ? c.map(render) : render(c)
  return { ...node, props: { ...node.props, children: rc } }
}

function all(node, pred, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) {
    for (const x of node) all(x, pred, out)
    return out
  }
  if (pred(node)) out.push(node)
  const c = node.props?.children
  if (Array.isArray(c)) for (const x of c) all(x, pred, out)
  else all(c, pred, out)
  return out
}

const slot = (node, name) => all(node, n => n?.props?.['data-slot'] === name)
const text = node => {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join('')
  return text(node.props?.children)
}

test('Three-Column UI: Left Lanes -> Middle Human Chat + Right Lane Deck, Governor, Meta-Ops, 7 Roles Frequencies & Session Logs', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevFocus = host.state.focusedStoredSessionId
  const prevOpenSession = host.openSession
  const prevNav = host.navigate

  const focusAtom = atom('local-repopt-babybear')
  host.state.focusedStoredSessionId = focusAtom
  const openedSessions = []
  const navCalls = []
  const restCalls = []
  const registrations = new Map()
  const disposers = []

  const fakeWin = {
    location: { hash: '#/local-repopt-babybear', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: {
      api: async ({ path }) => {
        const url = new URL(`http://localhost${path}`)
        const limitParam = url.searchParams.get('limit')
        if (limitParam !== null && Number(limitParam) > 100) {
          throw new Error('422: Input should be less than or equal to 100')
        }
        if (url.pathname === '/api/profiles/sessions') {
          assert.equal(url.searchParams.get('sources'), 'desktop,gui,local', 'includes peer-refreshed source=local desktop/gui chats while excluding cron bursts')
          return {
            sessions: [
              { id: 'local-repopt-babybear', title: 'repopt: Babybear', cwd: '/home/ubuntu/code/babybear', source: 'desktop', created_source: 'desktop', automated: false, archived: false, last_active: 200 },
              { id: 'local-bb-child', title: 'Debug iOS Pod Runtime', cwd: '/home/ubuntu/code/babybear', source: 'gui', created_source: 'gui', automated: false, archived: false, last_active: 150 },
              { id: 'local-bb-cli', title: 'CLI scratch turn', cwd: '/home/ubuntu/code/babybear', source: 'local', created_source: 'cli', automated: false, archived: false, last_active: 280 },
              { id: 'project_inbox_babybear', title: 'Baby Bear background tasks', cwd: '/home/ubuntu/code/babybear', source: 'desktop', automated: false, archived: false, last_active: 300 },
              { id: 'local-repopt-craftmax', title: 'repopt: Craftmax', cwd: '/home/ubuntu/code/craftmax', source: 'local', created_source: 'desktop', automated: false, archived: false, last_active: 190 },
              { id: 'direct-nonlane-chat', title: 'Personal Tax Notes', cwd: null, source: 'desktop', automated: false, archived: false, last_active: 180 }
            ]
          }
        }
        if (url.pathname === '/api/sessions') {
          // Simulate live hub behavior where /api/sessions returns 100 newest cron rows first
          return {
            sessions: Array.from({ length: 100 }, (_, i) => ({
              id: `local-cron-bb-${i}`,
              title: `repo-manager-babybear · run ${i}`,
              cwd: '/home/ubuntu/code/babybear',
              source: 'cron',
              automated: true,
              archived: false,
              last_active: 500 - i
            }))
          }
        }
        if (path.startsWith('/api/sessions/run-sess-accel-1/messages')) {
          return {
            messages: [
              { id: 'm1', role: 'assistant', timestamp: 1796712000, content: 'Boosted 3 critical-path gates and cut 2 redundant dependency edges.' }
            ]
          }
        }
        return {}
      }
    }
  }
  globalThis.window = fakeWin
  globalThis.document = {
    hidden: false,
    documentElement: { dataset: {} },
    head: { appendChild() {}, querySelector() { return null } },
    createElement() { return { setAttribute() {}, remove() {} } },
    addEventListener() {},
    removeEventListener() {}
  }

  host.openSession = async sid => {
    openedSessions.push(sid)
    focusAtom.set(sid)
    fakeWin.location.hash = `#/${sid}`
  }
  host.navigate = path => {
    navCalls.push(path)
    fakeWin.location.hash = `#${path}`
  }

  let nextId = 1
  const ctx = {
    storage: { get: (_k, d) => d, set() {} },
    setInterval() {},
    onDispose: fn => disposers.push(fn),
    register: spec => {
      const key = `${spec.area}:${spec.id}:${nextId++}`
      registrations.set(key, spec)
      return () => registrations.delete(key)
    },
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body || null })
      if (path.endsWith('/ensure-session')) return { session_id: path.includes('/craftmax/') ? 'local-repopt-craftmax' : 'local-repopt-babybear' }
      if (path === '/items') {
        return {
          feed: 'hub-feed',
          asks_ok: true,
          items: [],
          asks: [
            {
              id: 'ask_bb_1',
              card_id: 't_bb_pod',
              lane: 'babybear',
              title: 'Qualify iOS embedded pod cutover',
              question: 'Connect iPhone via USB and unlock Baby Bear.',
              choices: [{ id: 'phone_ready', label: 'Phone connected' }],
              recommended_choice_id: 'phone_ready'
            }
          ]
        }
      }
      if (path.startsWith('/loops?window=') || path === '/loops') {
        return {
          available: true,
          cp_available: true,
          loops: [
            {
              lane: 'babybear',
              session_id: 'local-repopt-babybear',
              title: 'babybear',
              repo_path: '/home/ubuntu/code/babybear',
              running: 6,
              ready: 3,
              max_concurrent_runs: 4,
              max_concurrent_runs_set_by: 'repopt:watch-main',
              max_concurrent_runs_reason: 'red_main_cap [restore_cap=12]',
              concurrency_capped: true,
              in_ci_mq: 2,
              settled: 458,
              total: 635,
              tokens_per_min: 4300,
              rolling_eta_days: 5.4,
              effective_role_policy: { preset: 'balanced', dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' } },
              guardian_mode: 'advise',
              guardian_state: {
                status: 'accelerating',
                active_accelerate_card_id: 't_accel_1',
                anomalies: [{ kind: 'root_blocker', card_id: 't_gate_1' }],
                suggestions: [{ id: 's1', kind: 'root_blocker', title: 'Boost t_gate_1' }],
                retro: { commits_since_retro: 18, commit_threshold: 15, friction_runs_24h: 1, friction_threshold: 4 },
                active_meta_ops: [
                  { role: 'accelerate', status: 'running', numerical_summary: { gates_boosted: 3, edges_cut: 2, ci_pr_drag: '2 MQ', eta_impact: '-1.2d' } },
                  { role: 'retro_probes', status: 'done', numerical_summary: { net_loc_delta: -340, files_audited: 9, notes_tokens_after: 2950, notes_token_budget: 4000, traps_graduated: 2 } }
                ]
              }
            },
            {
              lane: 'craftmax',
              session_id: 'local-repopt-craftmax',
              title: 'craftmax',
              repo_path: '/home/ubuntu/code/craftmax',
              running: 8,
              ready: 2,
              max_concurrent_runs: 12,
              tokens_per_min: 1900,
              settled: 189,
              total: 221
            }
          ]
        }
      }
      if (path.startsWith('/loops/view')) {
        return {
          lane: 'babybear',
          lane_summary: { live_tokens_per_min: 4850 },
          main_incident: {
            broken: true,
            main_state: 'red',
            broken_since: new Date(Date.now() - 3 * 3600_000 - 5 * 60_000).toISOString(),
            trigger_reason: 'fabric-26-3-smoke on c43376f9',
            sha: '43e32380',
            cap: 4,
            restore_cap: 12,
            fix_state: 'fixing',
            primary_fixer: {
              card_id: 't_fix_main_1',
              title: 'fix-main: restore green main CI on babybear [repopt:saturate:fix_main]',
              status: 'running',
              phase: 'working',
              worker: 'worker-a1',
              lease_health: 'ok',
              started_at: new Date(Date.now() - 25 * 60_000).toISOString(),
              runs: 7,
              consecutive_failures: 0,
              wip_branch: 'wip/t_fix_main_1',
              working_session_id: 'card_sess_t_fix_main_1',
              progress: 'gh run 48216804873 completed (failure)'
            },
            fixers: [
              { card_id: 't_fix_main_1', title: 'fix-main: restore green main CI on babybear', status: 'running' },
              { card_id: 't_fix_main_2', title: 'fix(main): secondary regression', status: 'ready' }
            ],
            queued_count: 1
          },
          pending_idea_approvals: [
            {
              spec_file: 'docs/ideas/0042-fast-pod-sync.md',
              title: 'Fast Pod Delta Sync',
              summary: 'Cuts cold pod sync latency by 65%.',
              priority: 'high',
              issue: '139',
              source: 'scout',
              sections: [
                { heading: 'Problem / Motivation', body: 'Cold pod sync currently transfers unchanged chunks on reconnect.' },
                { heading: 'Proposed Design', body: 'Use content-addressed rolling hashes over chunk manifests.' }
              ]
            }
          ],
          active: [
            { card_id: 't_run_1', title: 'Fixguarded quota authority on pool workers', status: 'running', phase: 'running', claimed_at: new Date(Date.now() - 26 * 60_000).toISOString(), runs: 3, lease: { worker_id: 'worker-a1' }, owning_session_id: 'direct-nonlane-chat', working_session_id: 'card_sess_t_run_1' }
          ],
          working_soon: [
            { card_id: 't_soon_1', title: 'BB native CI skip-baseline qualification', state: 'UNBLOCKING_SOON', downstream_fanout: 4 },
            { card_id: 't_soon_2', title: 'Shepherd merge lanes graph', state: 'READY', downstream_fanout: 1 }
          ],
          role_timeline: [
            { role: 'accelerate', level: 'med', frequency_options: ['Off', '2h', '1h', '30m'], active_count: 1, ticks_12h: [{ at: 1796712000, run_id: 'run-accel-1', session_id: 'run-sess-accel-1', status: 'running' }], last_run_at: 1796712000, next_trigger_label: '1h' },
            { role: 'scout', level: 'low', frequency_options: ['Off', '6h·10%', '2h·20%', '30m·30%'], active_count: 0, ticks_12h: [], next_trigger_label: '6h·10%' },
            { role: 'critic_promoter', level: 'low', frequency_options: ['Ask All', 'Auto <=$5', 'Auto <=$15', 'Auto <=$30'], active_count: 0, ticks_12h: [], next_trigger_label: 'Auto <=$5' },
            { role: 'builder', level: 'med', frequency_options: ['Paused', 'Floor', 'Steady', 'Burst'], active_count: 6, ticks_12h: [{ at: 1796712500, run_id: 'run-build-1', status: 'running' }], last_run_at: 1796712500, next_trigger_label: 'Steady' },
            { role: 'judge', level: 'med', frequency_options: ['Off', 'Specs', 'Risk-Tier', 'Every PR'], active_count: 0, ticks_12h: [], next_trigger_label: 'Risk-Tier' },
            { role: 'retro_probes', level: 'med', frequency_options: ['Off', '40c·4h', '25c·2h', '15c·1h'], active_count: 0, ticks_12h: [], next_trigger_label: '25c·2h' },
            { role: 'vetter', level: 'med', frequency_options: ['Conservative', 'Standard', 'Autonomous'], active_count: 0, ticks_12h: [], next_trigger_label: 'Standard' }
          ],
          telemetry: {
            burnSeries: [{ ts: '2026-12-07', remaining: 180, completed: 455 }],
            groups: [
              { id: 'SQLITE', label: 'SQLITE · SQLite -> Aurora Migration', sub: 'A2/A3, B3-B9, CI guard' },
              { id: 'WORKERS', label: 'WORKERS · Pool, Scaler & Daemon Rollout', sub: 'ASG enroll, scaler hysteresis' }
            ],
            cards: [
              { id: 't_done_1', title: 'Done SQLite card', ms: 'SQLITE', st: 'done' },
              { id: 't_done_2', title: 'Done SQLite card 2', ms: 'SQLITE', st: 'done' },
              { id: 't_run_1', title: 'Fixguarded quota authority on pool workers', ms: 'WORKERS', st: 'running', wk: 'worker-a1', rc: 3, mr: 10, sa: new Date(Date.now() - 50 * 60_000).toISOString().slice(0, 19) },
              { id: 't_ci_1', title: 'CI queued card', ms: 'WORKERS', st: 'scheduled', wait: { kind: 'github_pr_checks' }, pr: 412 }
            ]
          }
        }
      }
      if (path === '/lanes/policy/schema') return { switches: [
        { key: 'roles.preset', values: ['balanced'], ttl_values: [600] },
        ...['build', 'accelerate', 'discover', 'judge', 'retro_hygiene'].map(key => ({
          key: `roles.dials.${key}`, values: ['off', 'low', 'med', 'high', 'surge'], ttl_range: [1200, 1800]
        })),
        ...['critic_promoter', 'vetter'].map(role => ({ key: `approvals.${role}`, values: ['ask_all', 5, 15, 30], ttl_values: [3600] }))
      ] }
      if (path === '/loops/lanes/babybear/role-policy' && !opts.method) return { revision: 6, switches: {
        'roles.preset': { effective: 'balanced' },
        'roles.dials.accelerate': { effective: 'med' },
        'roles.dials.discover': { effective: 'high' },
        'approvals.critic_promoter': { effective: { limit_usd: 15 } },
        'approvals.vetter': { effective: { limit_usd: 30 } }
      } }
      if (path.startsWith('/lanes/') && ['PUT', 'POST'].includes(opts.method)) {
        return { ok: true, lane: { lane: 'babybear', max_concurrent_runs: null,
          paused: path.endsWith('/pause') } }
      }
      return { ok: true }
    }
  }

  try {
    m.default.register(ctx)
    const store = fakeWin.__inbox.store
    await store.refresh()
    await store.fetchLoops()
    await store.fetchLoopView('babybear')
    await store.fetchLanePolicy('babybear')
    await sleep(15)

    // 1. Right-column Lane Deck is registered in PANES_AREA docked right of workspace, while 178px top needs-you-drawer is suppressed over chat!
    const activeRegs = [...registrations.values()]
    const deckReg = activeRegs.find(r => r.id === 'lane-deck' && r.area === 'panes')
    assert.ok(deckReg, 'registers inbox:lane-deck in panes area')
    assert.equal(deckReg.data.placement, 'main', 'uses placement: main so revealPane never un-collapses the right TERMINAL side rail')
    assert.deepEqual(deckReg.data.dock, { pane: 'workspace', pos: 'right' }, 'omits enforce: true so enforceDockedPanes never decays workspace flex weight')
    assert.equal(deckReg.data.width, '480px')
    const drawerOnChat = activeRegs.find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.equal(drawerOnChat, undefined, 'suppresses 178px automated top drawer above human chat while Right-Column Lane Deck is open')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('local-repopt-babybear'), true, 'marks lane chat covered so session-panel top bar stays quiet')
    assert.equal(render(sp.Panel()), null, 'Session Panel returns null on lane chat when Right-Column Lane Deck covers it')

    // 2. Left sidebar Lanes: single unified lane rows (no duplicate sub-session list) + CSS hiding of lane-linked sessions in PROJECTS
    const sidebarTree = render(m.LanesSidebarSection({ store }))
    const bbRow = slot(sidebarTree, 'lane-table-row').find(r => r.props['data-lane'] === 'babybear')
    assert.equal(bbRow.props['data-active'], 'true', 'marks focused babybear lane row active in LANES')
    assert.equal(bbRow.props['data-ci-red'], 'true', 'keeps sidebar red-CI state in lockstep with Right-Column Lane Deck')
    assert.equal(text(slot(bbRow, 'lane-row-ci-red')[0]), 'CI', 'renders compact red CI badge on red-main sidebar lane')
    assert.equal(slot(bbRow, 'lane-thread-toggle').length, 0, 'does not render separate sub-session expander inside LANES')
    assert.equal(slot(sidebarTree, 'lane-child-thread').length, 0, 'does not render separate child session rows under LANES')
    assert.equal('$expandedSidebarLanes' in store, false, 'prunes dead $expandedSidebarLanes atom')
    assert.equal('toggleSidebarLaneExpanded' in store, false, 'prunes dead toggleSidebarLaneExpanded action')

    const hideCss = m.buildLaneLinkedSidebarCss(store.$laneSessionsByLane.get())
    assert.match(hideCss, /\[data-sidebar-session-id="local-repopt-babybear"\]/, 'hides repopt: Babybear from separate sidebar session lists')
    assert.doesNotMatch(hideCss, /local-bb-child/, 'keeps unrelated same-cwd chats visible')
    assert.match(hideCss, /\[data-sidebar-session-id="local-repopt-craftmax"\]/, 'hides repopt: Craftmax from separate sidebar session lists')
    assert.match(hideCss, /\[data-sessions-project\]:not\(\[data-sessions-mode\]\)/, 'excludes root [data-sessions-mode="project"] sidebar container so entering a project never blanks LANES')
    assert.doesNotMatch(hideCss, /direct-nonlane-chat/, 'keeps non-lane sessions visible in left sidebar')

    const cmRow = slot(sidebarTree, 'lane-table-row').find(r => r.props['data-lane'] === 'craftmax')
    cmRow.props.onClick()
    await sleep(10)
    assert.equal(store.$selectedLoopLane.get(), 'craftmax')
    assert.ok(openedSessions.includes('local-repopt-craftmax'), 'clicking craftmax lane opens repopt: Craftmax human chat in Middle Column')
    assert.notEqual(fakeWin.location.hash, '#/loops', 'never navigates Middle Column to #/loops on lane click')
    const afterClickSidebar = render(m.LanesSidebarSection({ store }))
    const activeCmRow = slot(afterClickSidebar, 'lane-table-row').find(r => r.props['data-lane'] === 'craftmax')
    assert.equal(activeCmRow.props['data-active'], 'true', 'highlights craftmax lane itself as active after clicking lane')

    // 3. Focusing a non-lane direct chat with 0 asks auto-collapses the Right Column; focusing repopt: Babybear re-opens & scopes to babybear
    focusAtom.set('direct-nonlane-chat')
    assert.equal(store.$laneDeckAutoHidden.get(), true, 'auto-hides Right Column on non-lane direct session with 0 asks')
    assert.equal([...registrations.values()].some(r => r.id === 'lane-deck'), false)

    focusAtom.set('local-repopt-babybear')
    assert.equal(store.$laneDeckAutoHidden.get(), false, 'auto-restores Right Column when returning to a lane session')
    assert.equal(store.$selectedLoopLane.get(), 'babybear')

    // 4. Right Column LaneDeckRightPane renders Sticky Vitals HUD, Interactive Throttle Governor, Meta-Ops numerical cards, Waiting on You, 7 Roles frequencies & logs, and Work Queues
    const deckTree = render(m.LaneDeckRightPane({ store }))
    assert.equal(text(slot(deckTree, 'lane-deck-title')[0]), 'babybear')
    assert.equal(text(slot(deckTree, 'lane-deck-status-badge')[0]), 'CI RED')
    assert.match(text(slot(deckTree, 'lane-kpi-running')[0]), /6\/4/)
    assert.match(text(slot(deckTree, 'lane-kpi-waiting')[0]), /Needs You1blocked · 1 ideas/)
    assert.match(text(slot(deckTree, 'lane-kpi-burn')[0]), /4\.9k|4\.8k/)
    assert.match(text(slot(deckTree, 'lane-kpi-ci')[0]), /MAIN RED/)

    // Red Main CI Incident Spotlight: broken status, duration, cause, active fixer, progress, and secondary queued count
    const ciIncident = slot(deckTree, 'lane-deck-ci-incident')[0]
    assert.ok(ciIncident, 'renders Main CI Broken spotlight card when lane main CI is red')
    assert.equal(ciIncident.props['data-fix-state'], 'fixing')
    assert.match(text(ciIncident), /Main CI Broken/)
    assert.match(text(slot(deckTree, 'lane-ci-incident-duration')[0]), /for 3h 5m|for 3h 4m/)
    assert.match(text(slot(deckTree, 'lane-ci-incident-cause')[0]), /fabric-26-3-smoke on c43376f9.*HEAD 43e32380/)
    assert.equal(text(slot(deckTree, 'lane-ci-incident-fix-state')[0]), 'FIXING')
    assert.equal(text(slot(deckTree, 'lane-ci-incident-worker')[0]), 'worker-a1')
    assert.match(text(slot(deckTree, 'lane-ci-incident-fixer')[0]), /Run #7/)
    assert.match(text(slot(deckTree, 'lane-ci-incident-progress')[0]), /wip\/t_fix_main_1/)
    assert.match(text(slot(deckTree, 'lane-ci-incident-progress')[0]), /gh run 48216804873 completed \(failure\)/)
    assert.match(text(slot(deckTree, 'lane-ci-incident-extra')[0]), /\+1 more fix card/)
    assert.ok(all(ciIncident, n => n?.props?.['data-action'] === 'open-ci-fixer-session').length === 1, 'renders Session button for active fixer')

    assert.deepEqual(m.normalizeLaneDeckSections(null), { meta: false, ideas: true, burndown: true, milestones: false, inflight: true, dag: false, ops: false })
    assert.deepEqual(m.normalizeLaneDeckSections({ ops: true, burndown: false, milestones: true, ideas: false, bogus: true }), { meta: false, ideas: false, burndown: false, milestones: true, inflight: true, dag: false, ops: true })
    assert.deepEqual(m.normalizeLaneDeckSections({ dag: 'yes', meta: true, inflight: false }), { meta: true, ideas: true, burndown: true, milestones: false, inflight: false, dag: false, ops: false })

    // Sections replace tabs: no tab strip; Ideas, Burndown & In Flight Right Now open by default; Meta, Milestones, Blocker DAG & Ops & Roles collapsed to one colored summary line
    assert.equal(slot(deckTree, 'lane-deck-tabs').length, 0, 'no tab strip')
    const sections = slot(deckTree, 'lane-deck-section')
    assert.deepEqual(sections.map(s => s.props['data-section']), ['meta', 'ideas', 'burndown', 'milestones', 'inflight', 'dag', 'ops'])
    assert.deepEqual(sections.map(s => s.props['data-open']), ['false', 'true', 'true', 'false', 'true', 'false', 'false'])
    assert.equal(slot(deckTree, 'lane-deck-ideas').length, 1, 'Ideas to Approve renders as its own separate section')
    assert.equal(slot(slot(deckTree, 'lane-deck-waiting')[0], 'lane-waiting-idea-card').length, 0, 'Waiting on You never mixes pending ideas with blocking cards')
    assert.equal(slot(slot(deckTree, 'lane-deck-ideas')[0], 'lane-waiting-idea-card').length, 1, 'pending ideas live exclusively in the Ideas to Approve section')
    assert.equal(slot(deckTree, 'lane-deck-burndown').length, 1, 'burndown chart body shown by default')
    assert.equal(slot(deckTree, 'lane-deck-milestones').length, 0, 'milestones body hidden while collapsed by default')
    assert.equal(slot(deckTree, 'lane-deck-inflight').length, 1, 'in-flight body shown by default')
    assert.equal(slot(deckTree, 'lane-role-row').length, 0, 'roles hidden while Ops & Roles is collapsed')
    const summaryNodes = Object.fromEntries(slot(deckTree, 'lane-deck-section-summary').map(s => [s.props['data-section'], s]))
    const summaries = Object.fromEntries(Object.entries(summaryNodes).map(([k, s]) => [k, text(s)]))
    assert.match(summaries.ideas, /1 pending/)
    assert.match(summaries.burndown, /settled|no scope yet/)
    assert.match(summaries.milestones, /2 tracks · 2\/4 done \(50%\) · 1 running · 1 CI\/Q/)
    assert.match(summaries.inflight, /1 active · 1 worker · longest 26m/)
    assert.match(summaries.ops, /\d+ soon · \d+\/7 roles active/)
    assert.doesNotMatch(summaries.ops, /running/, 'Ops & Roles omits duplicate running count shown in In Flight Right Now')
    assert.ok(summaries.dag.length > 0, 'dag summary line present')
    // Collapsed section summaries preserve the same semantic colors as their expanded views (e.g. running tasks in blue)
    const partColor = (sec, key) => all(summaryNodes[sec], n => n?.props?.['data-summary-part'] === key)[0]?.props?.style?.color
    assert.equal(partColor('inflight', 'active'), '#3b82f6', 'In Flight active count uses blue')
    assert.equal(partColor('inflight', 'workers'), '#3b82f6', 'In Flight workers count uses blue')
    assert.equal(partColor('ops', 'soon'), '#06b6d4', 'Ops & Roles soon tasks use cyan')
    assert.equal(partColor('ops', 'roles'), '#22c55e', 'Ops & Roles active roles use green')
    assert.equal(partColor('milestones', 'done'), '#22c55e', 'Milestones done count uses green')
    assert.equal(partColor('milestones', 'running'), '#3b82f6', 'Milestones running count uses blue')
    assert.equal(partColor('milestones', 'ciq'), '#f59e0b', 'Milestones CI/Q count uses amber')
    assert.equal(partColor('burndown', 'settled'), '#22c55e', 'Burndown settled count uses green')
    assert.equal(partColor('burndown', 'left'), '#f59e0b', 'Burndown remaining count uses amber')
    assert.equal(partColor('meta', 'accel'), '#3b82f6', 'Meta-Ops Accelerate RUNNING uses blue')
    assert.equal(partColor('meta', 'drag'), '#f59e0b', 'Meta-Ops drag signals use amber')
    assert.equal(partColor('ideas', 'ideas'), '#a855f7', 'Ideas to Approve count uses purple')

    // In Flight Right Now is already expanded by default; expanding Milestone Architecture Progress shows both panels
    slot(deckTree, 'lane-deck-section-toggle').find(b => b.props['data-section'] === 'milestones').props.onClick()
    assert.equal(store.$laneDeckSections.get().milestones, true)
    assert.equal(store.$laneDeckSections.get().inflight, true)
    const deckWithMilestonesInflight = render(m.LaneDeckRightPane({ store }))
    const msRows = slot(deckWithMilestonesInflight, 'lane-deck-milestone-row')
    assert.equal(msRows.length, 2, 'renders both milestone rows when expanded')
    assert.match(text(msRows[0]), /SQLITE.*2\/2.*100%/)
    assert.match(text(msRows[1]), /WORKERS.*0\/2.*▶1.*◆1.*0%/)
    // Compact layout: each milestone is a single flex row (no stacked column / card box), details live in the tooltip
    for (const row of msRows) {
      assert.notEqual(row.props.style.flexDirection, 'column', 'milestone row is one line, not a stacked card')
      assert.equal(row.props.style.border, 'none', 'milestone row has no boxed border')
      assert.equal(row.props['aria-expanded'], 'false', 'milestone row starts collapsed')
    }
    assert.match(msRows[1].props.title, /0\/2 done \(0%\)\n1 running\n1 in CI \/ queue/)
    // Clicking a milestone row expands its cards inline in the Lane Deck (never navigates the center pane to /loops)
    const navCountBeforeMsClick = navCalls.length
    msRows[1].props.onClick()
    assert.equal(navCalls.length, navCountBeforeMsClick, 'clicking a milestone row does not navigate the center panel')
    const deckWithExpandedMs = render(m.LaneDeckRightPane({ store }))
    const expandedMsBtn = slot(deckWithExpandedMs, 'lane-deck-milestone-row').find(b => b.props['data-milestone'] === 'WORKERS')
    assert.equal(expandedMsBtn.props['aria-expanded'], 'true', 'clicked milestone row marks aria-expanded=true')
    const msCardsWrap = slot(deckWithExpandedMs, 'lane-deck-milestone-cards')
    assert.equal(msCardsWrap.length, 1, 'renders inline card list inside the side panel for the expanded milestone')
    assert.equal(msCardsWrap[0].props['data-milestone'], 'WORKERS')
    const msCardRows = slot(msCardsWrap[0], 'lane-deck-milestone-card-row')
    assert.equal(msCardRows.length, 2, 'renders both cards in the expanded milestone')
    assert.equal(msCardRows[0].props['data-bucket'], 'running', 'sorts running card ahead of CI/queue card')
    assert.equal(msCardRows[1].props['data-bucket'], 'ciQueue')
    // Clicking the expanded milestone row again collapses it inline
    expandedMsBtn.props.onClick()
    const deckWithCollapsedMs = render(m.LaneDeckRightPane({ store }))
    assert.equal(slot(deckWithCollapsedMs, 'lane-deck-milestone-cards').length, 0, 'clicking again collapses inline milestone cards')
    const infRows = slot(deckWithMilestonesInflight, 'lane-deck-inflight-row')
    assert.equal(infRows.length, 1, 'renders active in-flight row by default')
    assert.match(text(infRows[0]), /WORKERS.*Fixguarded quota authority on pool workers.*worker-a1.*26m.*50m.*#3/)
    // Collapse milestones back so subsequent assertions see clean state
    slot(deckTree, 'lane-deck-section-toggle').find(b => b.props['data-section'] === 'milestones').props.onClick()

    // Meta-Ops starts collapsed to a one-line summary; expanding shows the Accelerate & Retro numerical cards
    assert.equal(slot(deckTree, 'meta-op-accelerate-metrics').length, 0, 'meta-ops details hidden while collapsed')
    assert.match(summaries.meta, /Accelerate .* · 3 boosted · 2 drag · Retro /)
    slot(deckTree, 'lane-deck-section-toggle').find(b => b.props['data-section'] === 'meta').props.onClick()
    assert.equal(store.$laneDeckSections.get().meta, true)
    const deckWithMeta = render(m.LaneDeckRightPane({ store }))
    // Meta-Operations numerical summaries (Accelerate Graph & Retro)
    const accelMetrics = text(slot(deckWithMeta, 'meta-op-accelerate-metrics')[0])
    assert.match(accelMetrics, /Gates Boosted3/)
    assert.match(accelMetrics, /Drag Signals2/)
    assert.match(accelMetrics, /-1\.2d/)
    const retroMetrics = text(slot(deckWithMeta, 'meta-op-retro-metrics')[0])
    assert.match(retroMetrics, /-340/)
    assert.match(retroMetrics, /2950\/4000/)


    // Lane controls offer legacy clearing, never a CI override cap
    slot(deckTree, 'lane-deck-throttle-btn')[0].props.onClick()
    const opsToggle = slot(deckTree, 'lane-deck-section-toggle').find(b => b.props['data-section'] === 'ops')
    opsToggle.props.onClick()
    assert.equal(store.$laneDeckSections.get().ops, true, 'clicking the Ops & Roles header expands it')
    store.$loopsData.set({ ...store.$loopsData.get(), loops: store.$loopsData.get().loops.map(row => ({ ...row, available_actions: ['clear_concurrency'] })) })
    const deckWithThrottle = render(m.LaneDeckRightPane({ store }))
    assert.equal(slot(deckWithThrottle, 'lane-deck-burndown').length, 1, 'expanding Ops keeps Burndown open (independent panels)')
    assert.equal(slot(deckWithThrottle, 'lane-deck-throttle-drawer').length, 1)
    assert.equal(all(deckWithThrottle, n => n?.props?.['data-action'] === 'throttle-override-ci').length, 0)
    const clearBtn = all(deckWithThrottle, n => n?.props?.['data-action'] === 'throttle-mode-auto')[0]
    await clearBtn.props.onClick()
    assert.ok(restCalls.some(c => c.path === '/lanes/babybear/throttle' && c.method === 'PUT' && c.body?.mode === 'uncapped'))

    // 7 Canonical Roles + clickable concrete frequency pills + Session Log Inspector + Open Wide in Middle
    const roleRows = slot(deckWithThrottle, 'lane-role-row')
    assert.equal(roleRows.length, 7, 'renders all 7 loop roles')
    const [presetTtl] = all(deckWithThrottle, n => n.props['aria-label'] === 'Role policy TTL (seconds)')
    assert.deepEqual(presetTtl.props.children.map(text), ['Always', '600s'])
    const ttlFor = role => all(roleRows.find(n => n.props['data-role'] === role),
      n => n.type === 'input' || n.type === 'select')[0]
    assert.equal(ttlFor('accelerate')?.props.min, 1200)
    assert.equal(ttlFor('accelerate').props.max, 1800)
    assert.deepEqual(ttlFor('vetter').props.children.map(text), ['Always', '3600s'])
    const accelFreq30m = all(deckWithThrottle, n => n?.props?.['data-slot'] === 'lane-role-freq-pill' && n.props['data-role'] === 'accelerate' && n.props['data-option'] === 'high')[0]
    assert.equal(text(accelFreq30m), '30m', 'keeps the label for a known schema level')
    await accelFreq30m.props.onClick()
    assert.ok(
      restCalls.some(c => c.path === '/loops/lanes/babybear/role-policy' && c.method === 'PUT' && c.body?.dials?.accelerate === 'high' && c.body.expected_revision === 6),
      'clicking 30m pill maps to accelerate=high and persists via role-policy'
    )

    // Vet & P1 review guards:
    // (a) __hermesLaneDeckCoversSession returns false for non-lane (even when owning an active lane card), worker, cross-gateway, and portfolio sessions
    assert.equal(store.matchLaneForSessionId('direct-nonlane-chat'), '', 'non-lane session owning an active lane card is never misclassified as a lane chat')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('direct-nonlane-chat'), false, 'never blanks Session Panel on non-lane session that owns an active lane card')
    assert.equal(store.matchLaneForSessionId('card_sess_t_run_1'), '', 'worker session on an active lane card is never misclassified as a lane chat')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('card_sess_t_run_1'), false, 'never blanks Session Panel on a card worker session')
    // Clicking a lane before $laneSessionsByLane is populated must fetch the repopt primary chat, never open an arbitrary card owning_session_id
    const prevByLane = store.$laneSessionsByLane.get()
    store.$laneSessionsByLane.set({})
    const openCountBefore = openedSessions.length
    store.selectSidebarLane('babybear')
    await sleep(15)
    assert.equal(openedSessions.slice(openCountBefore).includes('direct-nonlane-chat'), false, 'selectSidebarLane never hijacks a non-lane card owning_session_id as the lane chat')
    assert.equal(openedSessions.slice(openCountBefore).includes('local-repopt-babybear'), true, 'selectSidebarLane fetches and opens the standing repopt lane chat')
    store.$laneSessionsByLane.set(prevByLane)
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('local-repopt-babybear', 'other-mac-gateway'), false, 'never blanks Session Panel on cross-gateway session')
    store.$laneDeckMode.set('portfolio')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('local-repopt-babybear'), false, 'never blanks Session Panel in portfolio mode')
    store.$laneDeckMode.set('detail')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('local-repopt-babybear'), true)

    // (b) Builder dial values stay policy writes and use the CP registry verbatim.
    const beforeDialEdits = restCalls.length
    for (const value of ['off', 'surge']) {
      await store.setLaneRoleFrequency('babybear', 'builder', value, { expectedRevision: 6, renderedGateway: store.$loopsGateway.get() })
      const edit = restCalls.slice(beforeDialEdits).filter(c => c.method === 'PUT').at(-1)
      assert.deepEqual(edit.body, { dials: { build: value }, expected_revision: 6 })
    }
    assert.equal(restCalls.slice(beforeDialEdits).some(c => c.path.endsWith('/pause') || c.path.endsWith('/resume')), false)
    store.$localRoleOverrides.set({ 'babybear:accelerate': '1h' })
    await store.updateLaneRolePolicy('babybear', { preset: 'balanced' })
    assert.equal(store.$localRoleOverrides.get()?.['babybear:accelerate'], undefined, 'applying preset clears stale dial-backed local role overrides')

    // (c) Waiting on You scope toggle in "all" mode keeps "This Lane" button mounted so user is never trapped
    store.$laneDeckWaitingScope.set('all')
    const allScopeTree = render(m.LaneDeckRightPane({ store }))
    const scopeToggleBtn = all(allScopeTree, n => n?.props?.['data-action'] === 'lane-waiting-scope-toggle')[0]
    assert.ok(scopeToggleBtn && /This Lane/.test(text(scopeToggleBtn)), 'keeps This Lane button mounted while waitingScope === all')
    scopeToggleBtn.props.onClick()
    assert.equal(store.$laneDeckWaitingScope.get(), 'lane')

    // (d) A legacy zero cap offers clear and Pause. Resume uses the rendered lifecycle epoch.
    const prevLoopsSnap = store.$loopsData.get()
    const prevViews = store.$loopViewByLane.get()
    const gateway = store.$loopsGateway.get()
    const withLifecycle = (paused, pause_epoch, connection = gateway) => store.$loopViewByLane.set({
      ...prevViews, babybear: { ...prevViews.babybear, gateway: connection, lane_summary: { paused, pause_epoch } }
    })
    store.$loopsData.set({
      ...prevLoopsSnap,
      loops: prevLoopsSnap.loops.map(l => l.lane === 'babybear'
        ? { ...l, paused: false, max_concurrent_runs: 0, available_actions: ['clear_concurrency'], max_concurrent_runs_reason: 'desktop paused' }
        : l)
    })
    withLifecycle(false, 8)
    const legacyCapTree = render(m.LaneDeckRightPane({ store }))
    const byDrawerAction = (tree, action) => all(tree, n => n?.props?.['data-action'] === action)[0]
    assert.notEqual(text(slot(legacyCapTree, 'lane-deck-status-badge')[0]), 'PAUSED')
    assert.equal(text(byDrawerAction(legacyCapTree, 'throttle-mode-pause')), '⏸ Pause')
    assert.equal(text(byDrawerAction(legacyCapTree, 'throttle-mode-auto')), 'Clear legacy concurrency limit')
    const activeApproval = role => all(legacyCapTree, n => n.props['data-slot'] === 'lane-role-freq-pill' &&
      n.props['data-role'] === role && n.props['aria-pressed'] === 'true')[0]
    assert.equal(activeApproval('critic_promoter').props['data-option'], 15)
    assert.equal(activeApproval('vetter').props['data-option'], 30)

    // A newer portfolio pause wins over a cached detail resume.
    store.$loopsData.set({ ...prevLoopsSnap, gateway,
      loops: prevLoopsSnap.loops.map(l => l.lane === 'babybear' ? { ...l, paused: true, pause_epoch: 9 } : l)
    })
    assert.equal(text(byDrawerAction(render(m.LaneDeckRightPane({ store })), 'throttle-mode-pause')), '▶ Resume')
    // At the same epoch, the resumed surface wins over a delayed paused one.
    store.$loopsData.set({ ...prevLoopsSnap, gateway,
      loops: prevLoopsSnap.loops.map(l => l.lane === 'babybear' ? { ...l, paused: false, pause_epoch: 9 } : l)
    })
    withLifecycle(true, 9)
    assert.equal(text(byDrawerAction(render(m.LaneDeckRightPane({ store })), 'throttle-mode-pause')), '⏸ Pause')
    store.$loopsData.set(prevLoopsSnap)
    withLifecycle(true, 8)
    const resumeBtn = byDrawerAction(render(m.LaneDeckRightPane({ store })), 'throttle-mode-pause')
    assert.equal(text(resumeBtn), '▶ Resume')
    store.$loopsGateway.set('other-gateway')
    assert.equal(byDrawerAction(render(m.LaneDeckRightPane({ store })), 'throttle-mode-pause'), undefined)
    withLifecycle(true, 8, 'other-gateway')
    const beforeSwitchClick = restCalls.filter(c => c.method === 'PUT' || c.method === 'POST').length
    await resumeBtn.props.onClick()
    await accelFreq30m.props.onClick()
    await store.updateLoopGovernor('babybear', { paused: false, expected_epoch: 8 }, null, gateway)
    assert.equal(restCalls.filter(c => c.method === 'PUT' || c.method === 'POST').length, beforeSwitchClick)

    store.$loopsGateway.set(gateway)
    withLifecycle(true, 9)
    await resumeBtn.props.onClick()
    const resume = restCalls.find(c => c.path === '/lanes/babybear/resume' && c.method === 'POST')
    assert.deepEqual(resume.body, { expected_epoch: 8 })
    store.$loopsData.set(prevLoopsSnap)
    store.$loopViewByLane.set(prevViews)

    const accelLogsBtn = all(deckWithThrottle, n => n?.props?.['data-slot'] === 'lane-role-logs-btn' && n.props['data-role'] === 'accelerate')[0]
    await accelLogsBtn.props.onClick()
    await sleep(10)
    const deckWithLogs = render(m.LaneDeckRightPane({ store }))
    const logInspector = slot(deckWithLogs, 'lane-deck-role-logs')[0]
    assert.ok(logInspector, 'opens inline Role Session Log Inspector')
    assert.match(text(logInspector), /Boosted 3 critical-path gates/, 'renders hydrated session transcript inside Role Session Log Inspector')

    // Open Wide in Middle -> navigates to /role-log with READ-ONLY ROLE LOG banner and <- Back to Human Chat
    const wideBtn = all(logInspector, n => n?.props?.['data-action'] === 'open-role-log-wide')[0]
    wideBtn.props.onClick()
    assert.equal(fakeWin.location.hash, '#/role-log')
    const wideTree = render(m.RoleLogWidePage({ store }))
    assert.match(text(wideTree), /READ-ONLY ROLE LOG/)
    const backBtn = all(wideTree, n => n?.props?.['data-action'] === 'back-to-human-chat')[0]
    backBtn.props.onClick()
    await sleep(5)
    assert.equal(fakeWin.location.hash, '#/local-repopt-babybear', 'Back to Human Chat restores the lane human chat in Middle Column')

    // Selecting a new lane reads its CP-bound session via the compatibility endpoint.
    const loopsWithRelay = store.$loopsData.get()
    store.$loopsData.set({
      ...loopsWithRelay,
      loops: [
        ...(loopsWithRelay.loops || []),
        { lane: 'relay', title: 'relay', repo_path: '/home/ubuntu/code/relay', running: 1, max_concurrent_runs: 3, blocked: 1, ready: 1, needs_you: 1 }
      ]
    })
    const prevRest = ctx.rest
    const prevOpenCount = openedSessions.length
    ctx.rest = async (path, opts = {}) => {
      if (path === '/lanes/relay/ensure-session' && opts.method === 'POST') {
        restCalls.push({ path, method: opts.method, body: opts.body })
        return { ok: true, created: false, session_id: 'local-repopt-relay-new' }
      }
      return prevRest(path, opts)
    }
    store.selectSidebarLane('relay')
    await sleep(30)
    assert.ok(
      restCalls.some(c => c.path === '/lanes/relay/ensure-session' && c.method === 'POST' && Object.keys(c.body || {}).length === 0),
      'clicking a lane without a repopt: <Lane> session calls POST /lanes/<lane>/ensure-session'
    )
    assert.equal(openedSessions.length, prevOpenCount + 1, 'opens the newly ensured lane session in Middle Column')
    assert.equal(openedSessions[openedSessions.length - 1], 'local-repopt-relay-new')
    assert.equal(store.$laneSessionsByLane.get()?.relay?.primarySessionId, 'local-repopt-relay-new', 'caches newly ensured session in $laneSessionsByLane')
    ctx.rest = prevRest
    store.$loopsData.set(loopsWithRelay)
    store.selectSidebarLane('babybear')
    await sleep(10)

    // Ideas to Approve: standalone collapsible section (no redundant subheader or per-card IDEA APPROVAL badge), expandable details, and optimistic Approve Build
    assert.equal(slot(deckWithLogs, 'lane-deck-ideas').length, 1, 'renders Ideas to Approve as its own section')
    assert.equal(slot(deckWithLogs, 'lane-waiting-ideas-header').length, 0, 'removes redundant inner hint header now that Ideas to Approve has its own section header')
    assert.doesNotMatch(text(deckWithLogs), /IDEA APPROVAL/, 'removes wasteful per-card IDEA APPROVAL badge')
    assert.equal(slot(deckWithLogs, 'lane-idea-details').length, 0, 'idea details start collapsed')
    const toggleIdeaBtn = all(deckWithLogs, n => n?.props?.['data-action'] === 'toggle-idea-details')[0]
    assert.ok(toggleIdeaBtn, 'renders clickable idea disclosure title button')
    toggleIdeaBtn.props.onClick()
    const deckWithExpandedIdea = render(m.LaneDeckRightPane({ store }))
    const ideaDetails = slot(deckWithExpandedIdea, 'lane-idea-details')[0]
    assert.ok(ideaDetails, 'clicking idea title expands lane-idea-details')
    assert.match(text(ideaDetails), /Problem \/ Motivation/, 'renders structured markdown section headings')
    assert.match(text(ideaDetails), /content-addressed rolling hashes/, 'renders full section body inside expanded idea card')
    assert.match(text(ideaDetails), /#139/, 'renders issue metadata tag')

    const approveIdeaBtn = all(deckWithExpandedIdea, n => n?.props?.['data-action'] === 'approve-spec-idea')[0]
    assert.ok(approveIdeaBtn, 'renders Approve Build button for pending idea/spec')
    const approvePromise = approveIdeaBtn.props.onClick()
    assert.ok(Object.keys(store.$decidedSpecFiles.get()).length > 0, 'optimistically marks decided idea immediately on click')
    await approvePromise
    assert.ok(restCalls.some(c => c.path === '/loops/spec-decision' && c.body?.decision === 'approve' && String(c.body?.spec_file || '').endsWith('.md')))
    assert.equal(slot(deckWithExpandedIdea, 'lane-deck-working-now').length, 0, 'redundant Working On Now block removed from Ops & Roles in favor of top-level In Flight Right Now')
    assert.equal(slot(deckWithExpandedIdea, 'lane-working-soon-row').length, 2)

    // Lane with 0 blocking cards and pending ideas: Waiting on You stays green/clear while Ideas to Approve renders separately
    const prevAttention = store.$attention.get()
    const prevDecided = store.$decidedSpecFiles.get()
    store.$attention.set([])
    store.$decidedSpecFiles.set({})
    const ideasOnlyTree = render(m.LaneDeckRightPane({ store }))
    const waitingClear = slot(ideasOnlyTree, 'lane-deck-waiting')[0]
    assert.equal(waitingClear.props['data-empty'], 'true', 'Waiting on You shows clear banner when only ideas are pending')
    assert.match(text(waitingClear), /0 blocked cards waiting on you/)
    const kpiWaiting = slot(ideasOnlyTree, 'lane-kpi-waiting')[0]
    assert.match(text(kpiWaiting), /Needs You01 ideas/)
    assert.equal(slot(ideasOnlyTree, 'lane-deck-ideas').length, 1, 'Ideas to Approve stays mounted independently when Waiting on You is empty')
    assert.equal(slot(slot(ideasOnlyTree, 'lane-deck-ideas')[0], 'lane-waiting-idea-card').length, 1)

    // When asks are stale and waitingTotal is 0, render stale warning + retry instead of green "0 blocked cards"
    const prevAsksMeta = store.$asksMeta.get()
    store.$asksMeta.set({ stale: true, lastSyncedAt: Date.now() - 60_000, gateway: 'local', reason: 'Control plane unreachable' })
    const staleEmptyTree = render(m.LaneDeckRightPane({ store }))
    const waitingStaleEmpty = slot(staleEmptyTree, 'lane-deck-waiting')[0]
    assert.equal(waitingStaleEmpty.props['data-empty'], 'true')
    assert.equal(waitingStaleEmpty.props['data-stale'], 'true')
    assert.match(text(waitingStaleEmpty), /0 cached blocked cards .* Asks stale/)
    assert.equal(slot(waitingStaleEmpty, 'inbox-asks-stale-banner').length, 1, 'shows compact stale banner with retry when empty lane asks are stale')
    const kpiStaleEmpty = slot(staleEmptyTree, 'lane-kpi-waiting')[0]
    assert.equal(kpiStaleEmpty.props['data-stale'], 'true', 'HUD Needs You KPI reflects stale asks instead of green all-clear')
    assert.match(text(kpiStaleEmpty), /stale/i)
    store.$asksMeta.set(prevAsksMeta)

    store.$attention.set(prevAttention)
    store.$decidedSpecFiles.set(prevDecided)
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.state.focusedStoredSessionId = prevFocus
    host.openSession = prevOpenSession
    host.navigate = prevNav
  }
})

test('canonical bindings survive metadata lookup failure; same-cwd and messaging sessions never acquire a lane', async () => {
  const prevWin = globalThis.window
  const prevFocus = host.state.focusedStoredSessionId
  const prevCwd = host.state.cwd
  const focusAtom = atom('telegram-dm-chat')
  // Simulate Hermes Desktop releaseWorkspaceCwdOwner() leaving the previous lane's cwd in $currentCwd
  const cwdAtom = atom('/home/ubuntu/code/babybear')
  host.state.focusedStoredSessionId = focusAtom
  host.state.cwd = cwdAtom

  const calledPaths = []
  const disposers = []
  const fakeWin = {
    location: { hash: '#/telegram-dm-chat', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: {
      api: async ({ path }) => {
        calledPaths.push(path)
        const url = new URL(`http://localhost${path}`)
        const limitParam = url.searchParams.get('limit')
        assert.ok(limitParam === null || Number(limitParam) <= 100, `limit must be <= 100: ${path}`)
        if (url.pathname === '/api/profiles/sessions') {
          throw new Error('404: Not Found')
        }
        if (url.pathname === '/api/sessions') {
          return {
            sessions: [
              { id: 'local-repopt-hermes', title: 'repopt: Hermes', cwd: '/home/ubuntu/code/hermes', source: 'local', created_source: 'desktop', automated: false, archived: false, last_active: 200 },
              { id: 'local-cli-hermes', title: 'CLI session', cwd: '/home/ubuntu/code/hermes', source: 'local', created_source: 'cli', automated: false, archived: false, last_active: 250 }
            ]
          }
        }
        if (url.pathname === '/api/sessions/telegram-dm-chat') {
          return { id: 'telegram-dm-chat', title: 'Telegram DM', cwd: null, source: 'telegram', automated: false, archived: false }
        }
        if (url.pathname === '/api/sessions/local-over-100-bb') {
          return { id: 'local-over-100-bb', title: 'Older Babybear Thread', cwd: '/home/ubuntu/code/babybear', source: 'local', created_source: 'desktop', automated: false, archived: false, last_active: 90 }
        }
        return {}
      }
    }
  }
  globalThis.window = fakeWin
  const prevDoc = globalThis.document
  globalThis.document = {
    hidden: false,
    documentElement: { dataset: {} },
    head: { appendChild() {}, querySelector() { return null } },
    createElement() { return { setAttribute() {}, remove() {} } },
    addEventListener() {},
    removeEventListener() {}
  }

  try {
    m.default.register({
      storage: { get: (_k, d) => d, set() {} },
      setInterval() {},
      onDispose: fn => disposers.push(fn),
      register: () => () => {},
      rest: async path => {
        if (path === '/items') return { feed: 'f', asks_ok: true, items: [], asks: [] }
        if (path === '/loops') return { loops: [{ lane: 'babybear', session_id: 'canonical-bb', repo_path: '/home/ubuntu/code/babybear' }, { lane: 'hermes', session_id: 'local-repopt-hermes', repo_path: '/home/ubuntu/code/hermes' }] }
        return {}
      }
    })
    const store = fakeWin.__inbox.store
    store.$loopsData.set({
      loops: [
        { lane: 'babybear', session_id: 'canonical-bb', repo_path: '/home/ubuntu/code/babybear' },
        { lane: 'hermes', session_id: 'local-repopt-hermes', repo_path: '/home/ubuntu/code/hermes' }
      ]
    })
    // Sticky host.state.cwd from previous lane must NOT misclassify an unknown/messaging chat
    assert.equal(store.matchLaneForSessionId('telegram-dm-chat'), '')
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('telegram-dm-chat'), false)
    const byLane = await store.fetchLaneSessions({ silent: false })
    assert.equal(byLane.hermes.primarySessionId, 'local-repopt-hermes')
    assert.deepEqual(byLane.hermes.threads.map(t => t.id), ['local-repopt-hermes'], 'excludes source=local, created_source=cli rows')
    assert.ok(calledPaths.some(p => p.startsWith('/api/profiles/sessions?') && p.includes('sources=desktop,gui,local')))
    assert.equal(calledPaths.some(p => p.startsWith('/api/sessions')), false, 'no heuristic session discovery fallback')

    // An unrelated same-cwd chat is not a lane chat, even outside the recent page.
    focusAtom.set('local-over-100-bb')
    await sleep(15)
    assert.equal(store.matchLaneForSessionId('local-over-100-bb'), '')
    focusAtom.set('canonical-bb')
    await sleep(15)
    assert.equal(store.matchLaneForSessionId('canonical-bb'), 'babybear')
    assert.equal(store.$selectedLoopLane.get(), 'babybear')

    // Focusing a messaging chat auto-hides the deck without inferring from cwd.
    focusAtom.set('telegram-dm-chat')
    await sleep(15)
    assert.equal(store.matchLaneForSessionId('telegram-dm-chat'), '')
    assert.equal(store.$laneDeckAutoHidden.get(), true)
    assert.equal(fakeWin.__hermesLaneDeckCoversSession('telegram-dm-chat'), false)
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.state.focusedStoredSessionId = prevFocus
    host.state.cwd = prevCwd
  }
})

test('purgeCronTranscriptTailCache strips Cronjob Response bubbles from hermes.transcript-tail.v2 localStorage entries while preserving human turns', () => {
  const map = new Map()
  const craftmaxSuffix = '["hermes-hub","default","local-craftmax"]'
  const cogletSuffix = '["hermes-hub","default","local-coglet"]'
  map.set(`hermes.transcript-tail.v2:${craftmaxSuffix}`, JSON.stringify({
    savedAt: 1796700000,
    messages: [
      { id: 'm1', role: 'user', parts: [{ type: 'text', text: "Can we do more parallel workers' cards?" }] },
      { id: 'm2', role: 'assistant', parts: [{ type: 'text', text: 'Yes. Six craftmax cards are running now.' }] },
      { id: 'm3', role: 'user', parts: [{ type: 'text', text: 'Cronjob Response: repo-manager-craftmax\n(job_id: 0b37757bee4d)\n-------------' }] }
    ]
  }))
  map.set(`hermes.transcript-tail.v2:${cogletSuffix}`, JSON.stringify({
    savedAt: 1796700001,
    messages: [
      { id: 'c1', role: 'user', parts: [{ type: 'text', text: 'Cronjob Response: repo-manager-coglet\n(job_id: f08440740699)\n-------------' }] }
    ]
  }))
  map.set('hermes.transcript-tail.v2-index', JSON.stringify([craftmaxSuffix, cogletSuffix]))

  let reloads = 0
  const fakeStorage = {
    get length() { return map.size },
    key: i => [...map.keys()][i] ?? null,
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k)
  }
  const fakeWin = {
    location: { hash: '#/local-craftmax', search: '', reload() { reloads++ } },
    localStorage: fakeStorage
  }

  assert.equal(m.purgeCronTranscriptTailCache(fakeWin), true)
  assert.equal(reloads, 1, 'reloads once when currently viewing a session whose cached tail had cron spam')
  const updatedCraftmax = JSON.parse(map.get(`hermes.transcript-tail.v2:${craftmaxSuffix}`))
  assert.deepEqual(updatedCraftmax.messages.map(x => x.id), ['m1', 'm2'], 'preserves real human and assistant messages while stripping Cronjob Response row')
  assert.equal(map.has(`hermes.transcript-tail.v2:${cogletSuffix}`), false, 'removes tail entry entirely when all cached tail rows were cron spam')
  assert.deepEqual(JSON.parse(map.get('hermes.transcript-tail.v2-index')), [craftmaxSuffix])
  assert.equal(m.purgeCronTranscriptTailCache(fakeWin), false, 'idempotent no-op on subsequent launches')
})

test('healThreeColumnLayoutTree repairs crushed workspace weights, un-minimizes & re-homes terminal from grp-sessions, resets bloated paneStates widthOverrides, collapses right side, and blocks stale dying-page overwrites', () => {
  const map = new Map()
  // Live reproduction: terminal exists ONLY stacked inside grp-sessions (nowhere else in spl-root)
  const corruptedTree = {
    type: 'split',
    id: 'spl-root',
    orientation: 'row',
    weights: [1, 0.01, 0.003279],
    children: [
      { type: 'group', id: 'grp-sessions', panes: ['sessions', 'hermes-bots:pane', 'terminal'], active: 'terminal', minimized: true },
      { type: 'group', id: 'grp-main', panes: ['workspace'], active: 'workspace' },
      { type: 'group', id: 'grp-deck', panes: ['inbox:lane-deck'], active: 'inbox:lane-deck' }
    ]
  }
  map.set('hermes.desktop.layoutTree.v2', JSON.stringify(corruptedTree))
  map.set('hermes.desktop.paneStates.v1', JSON.stringify({
    sessions: { open: false, widthOverride: 428 },
    'hermes-bots:pane': { open: false, widthOverride: 428 },
    'inbox:lane-deck': { open: false, widthOverride: 720 }
  }))
  map.set('hermes.desktop.paneShare.v1', JSON.stringify({ 'inbox:lane-deck': 0.0032, terminal: 0.4 }))
  map.set('hermes.desktop.paneSharePartners.v1', JSON.stringify({ 'inbox:lane-deck': 'workspace', terminal: 'files' }))
  map.set('hermes.desktop.collapsedTreeSides.v1', JSON.stringify(['left']))

  let reloads = 0
  const fakeStorage = {
    get length() { return map.size },
    key: i => [...map.keys()][i] ?? null,
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k)
  }
  const fakeWin = {
    location: { hash: '#/local-craftmax', search: '', reload() { reloads++ } },
    localStorage: fakeStorage
  }

  assert.equal(m.healThreeColumnLayoutTree(fakeWin), true)
  assert.equal(reloads, 1, 'reloads once after repairing corrupted primary layoutTree.v2')

  const healed = JSON.parse(map.get('hermes.desktop.layoutTree.v2'))
  assert.deepEqual(healed.weights, [0.5, 1.36, 0.7, 0.5], 'restores balanced 3-column weights [sessions, workspace, lane-deck, right-rail]')
  assert.equal(healed.children[0].minimized, false, 'un-minimizes left grp-sessions column even when terminal was stacked inside it')
  assert.deepEqual(healed.children[0].panes, ['sessions', 'hermes-bots:pane'], 'strips terminal out of left grp-sessions')
  assert.equal(healed.children[0].active, 'sessions', 'restores sessions as active pane when terminal was active')
  assert.deepEqual(
    healed.children[3],
    { type: 'group', id: 'grp-terminal', panes: ['terminal'], active: 'terminal', minimized: true },
    're-homes orphaned terminal to a minimized right-side grp-terminal so adoptContributedPanes never docks it over center workspace'
  )
  const healedPaneStates = JSON.parse(map.get('hermes.desktop.paneStates.v1'))
  assert.equal(healedPaneStates['inbox:lane-deck'].widthOverride, undefined, 'clears bloated 720px widthOverride on inbox:lane-deck so it returns to 480px')
  assert.equal(healedPaneStates.sessions.widthOverride, 332, 'clamps bloated 428px sessions widthOverride to 332px')
  assert.deepEqual(JSON.parse(map.get('hermes.desktop.collapsedTreeSides.v1')), ['right'], 'un-collapses left side and collapses right chrome rail')
  assert.equal(JSON.parse(map.get('hermes.desktop.paneShare.v1'))['inbox:lane-deck'], undefined, 'purges stale crushed share for inbox:lane-deck')
  assert.equal(map.get('hermes.inbox.threeColLayoutHealed.v3'), '1')

  // Simulate late plugin/pane registrations on the dying page before reload completes trying to write back minimized grp-sessions OR bloated 720px widthOverride
  const minimizedSessionsOnly = { ...healed, children: [{ ...healed.children[0], minimized: true }, ...healed.children.slice(1)] }
  fakeStorage.setItem('hermes.desktop.layoutTree.v2', JSON.stringify(minimizedSessionsOnly))
  fakeStorage.setItem('hermes.desktop.paneStates.v1', JSON.stringify({ 'inbox:lane-deck': { open: false, widthOverride: 720 }, sessions: { open: false, widthOverride: 428 } }))
  fakeStorage.setItem('hermes.desktop.collapsedTreeSides.v1', JSON.stringify([]))
  const afterStaleWriteAttempt = JSON.parse(map.get('hermes.desktop.layoutTree.v2'))
  assert.equal(afterStaleWriteAttempt.children[0].minimized, false, 'blocks dying-page overwrite of minimized grp-sessions tree')
  assert.equal(JSON.parse(map.get('hermes.desktop.paneStates.v1'))['inbox:lane-deck'].widthOverride, undefined, 'blocks dying-page overwrite of bloated 720px lane-deck widthOverride')
  assert.deepEqual(JSON.parse(map.get('hermes.desktop.collapsedTreeSides.v1')), ['right'], 'blocks dying-page un-collapse of right side rail')

  // Subsequent launch on a fresh window with healed storage is a clean no-op
  let secondReloads = 0
  const freshStorage = {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k)
  }
  assert.equal(
    m.healThreeColumnLayoutTree({ location: { hash: '#/local-craftmax', search: '', reload() { secondReloads++ } }, localStorage: freshStorage }),
    false
  )
  assert.equal(secondReloads, 0)
})

test('approving ideas is instant, never grays out remaining ideas or lane controls, coalesces refresh, and rolls back only failed items', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const pendingResolvers = []
  let viewFetchCount = 0
  let pendingOnServer = [
    { file: 'docs/ideas/idea-a.md', title: 'Idea A', summary: 'First idea' },
    { file: 'docs/ideas/idea-b.md', title: 'Idea B', summary: 'Second idea' },
    { file: 'docs/ideas/idea-c.md', title: 'Idea C', summary: 'Third idea' }
  ]

  const ctx = {
    rest: async (path, opts = {}) => {
      if (path === '/loops/spec-decision') {
        return new Promise((resolve, reject) => {
          pendingResolvers.push({ body: opts.body, resolve, reject })
        })
      }
      if (path.startsWith('/loops/view')) {
        viewFetchCount++
        return {
          lane: 'craftmax',
          repo_path: '/home/ubuntu/code/craftmax',
          pending_idea_approvals: pendingOnServer.slice(),
          specs: [],
          waiting_on_you: []
        }
      }
      if (path.startsWith('/loops')) {
        return { loops: [{ lane: 'craftmax', repo_path: '/home/ubuntu/code/craftmax', running: 2, max_concurrent: 12 }] }
      }
      return {}
    }
  }

  const fakeWin = {
    location: { hash: '#/local-craftmax', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: { api: async () => ({ sessions: [] }) }
  }
  globalThis.window = fakeWin
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }

  const store = m.createStore(ctx)
  try {
    store.$loopsData.set({ loops: [{ lane: 'craftmax', repo_path: '/home/ubuntu/code/craftmax', running: 2, max_concurrent: 12 }] })
    store.$selectedLoopLane.set('craftmax')
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        repo_path: '/home/ubuntu/code/craftmax',
        pending_idea_approvals: pendingOnServer.slice(),
        specs: [],
        waiting_on_you: []
      }
    })

    const beforeTree = render(m.LaneDeckRightPane({ store }))
    const initialApproveBtns = all(beforeTree, n => n?.props?.['data-action'] === 'approve-spec-idea')
    assert.equal(initialApproveBtns.length, 3, 'starts with 3 pending ideas')

    // Click Approve Build on Idea A while network request stays pending
    const p1 = store.submitSpecDecision({ lane: 'craftmax', repo_path: '/home/ubuntu/code/craftmax', spec_file: 'docs/ideas/idea-a.md', decision: 'approve' })
    assert.equal(store.$loopActionBusy.get(), '', 'must not set global $loopActionBusy while spec decision is in flight')

    const midTree = render(m.LaneDeckRightPane({ store }))
    const remainingApproveBtns = all(midTree, n => n?.props?.['data-action'] === 'approve-spec-idea')
    assert.equal(remainingApproveBtns.length, 2, 'Idea A disappears immediately before network resolves')
    assert.ok(remainingApproveBtns.every(b => !b.props.disabled), 'remaining idea buttons stay enabled (never grayed out)')

    // Rapidly approve Idea B while Idea A is still in flight
    const p2 = store.submitSpecDecision({ lane: 'craftmax', repo_path: '/home/ubuntu/code/craftmax', spec_file: 'docs/ideas/idea-b.md', decision: 'approve' })
    assert.equal(pendingResolvers.length, 2, 'both spec-decision POSTs fire concurrently without blocking')
    const afterTwoTree = render(m.LaneDeckRightPane({ store }))
    assert.equal(all(afterTwoTree, n => n?.props?.['data-action'] === 'approve-spec-idea').length, 1, 'both Idea A and Idea B hide immediately')

    // Idea A succeeds, Idea B fails -> Idea B rolls back cleanly, Idea A stays hidden
    pendingOnServer = pendingOnServer.filter(sp => sp.file !== 'docs/ideas/idea-a.md')
    pendingResolvers[0].resolve({ ok: true, decision: 'approve', spec_file: 'idea-a.md' })
    pendingResolvers[1].reject(new Error('network blip'))
    await Promise.all([p1, p2])

    const afterRollbackTree = render(m.LaneDeckRightPane({ store }))
    const afterRollbackCards = slot(afterRollbackTree, 'lane-waiting-idea-card')
    assert.equal(afterRollbackCards.length, 2, 'failed Idea B reappears while succeeded Idea A stays hidden')
    assert.doesNotMatch(text(afterRollbackTree), /Idea A/)
    assert.match(text(afterRollbackTree), /Idea B/)
    assert.match(text(afterRollbackTree), /Idea C/)

    // Wait for single coalesced background refresh
    await sleep(320)
    assert.equal(viewFetchCount, 1, 'coalesces rapid spec decisions into a single background fetchLoopView')
  } finally {
    store.dispose?.()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('Lane Deck and sidebar never flag starved lanes; idle lanes show no tasks currently running or scheduled', () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  globalThis.window = {
    location: { hash: '#/local-default', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: { api: async () => ({ sessions: [] }) }
  }
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }

  const store = m.createStore({ rest: async () => ({}) })
  try {
    store.$loopsData.set({
      loops: [
        {
          lane: 'default',
          title: 'default',
          running: 1,
          ready: 0,
          scheduled: 0,
          saturation: { starved: true, min_active_runs: 2, running: 1, ready: 0 }
        },
        {
          lane: 'chromax',
          title: 'chromax',
          running: 0,
          ready: 0,
          scheduled: 0,
          max_concurrent_runs: 6,
          saturation: { starved: true, min_active_runs: 2, running: 0, ready: 0 }
        }
      ]
    })
    store.$loopViewByLane.set({
      default: { lane: 'default', active: [], working_soon: [], waiting_on_you: [], specs: [] },
      chromax: { lane: 'chromax', active: [], working_soon: [], waiting_on_you: [], specs: [] }
    })

    store.$selectedLoopLane.set('default')
    const defaultDeck = render(m.LaneDeckRightPane({ store }))
    assert.equal(text(slot(defaultDeck, 'lane-deck-status-badge')[0]), 'RUNNING')
    assert.doesNotMatch(text(defaultDeck), /starved/i)
    assert.match(text(slot(defaultDeck, 'lane-deck-health-strip')[0]), /Healthy/)

    store.$selectedLoopLane.set('chromax')
    const emptyDeck = render(m.LaneDeckRightPane({ store }))
    assert.equal(text(slot(emptyDeck, 'lane-deck-status-badge')[0]), 'IDLE')
    assert.doesNotMatch(text(emptyDeck), /starved/i)
    assert.match(text(slot(emptyDeck, 'lane-deck-health-strip')[0]), /No tasks currently running or scheduled/)
    assert.match(text(slot(emptyDeck, 'lane-kpi-running')[0]), /0 scheduled/)

    const sbTree = render(m.LanesSidebarSection({ store }))
    assert.equal(slot(sbTree, 'lane-row-starved').length, 0)
    const chromaxRow = slot(sbTree, 'lane-table-row').find(r => r.props['data-lane'] === 'chromax')
    assert.match(chromaxRow.props.title, /no tasks running or scheduled/)
    assert.notEqual(slot(chromaxRow, 'lane-row-dot')[0].props.style.background, '#f59e0b')
  } finally {
    store.dispose?.()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('buildLaneMilestoneRows & buildLaneInFlightRows: handles UTC naive timestamps, dep-gated/CI buckets, dedup, and fallback synthesis', () => {
  const nowMs = Date.parse('2026-12-09T12:00:00Z')
  const view = {
    telemetry: {
      groups: [
        { id: 'M1', label: 'M1 · Core', sub: 'core/' },
        { id: 'M2', label: 'M2 · Empty', sub: 'empty/' },
        { id: 'M3', label: 'M3 · Precomputed', done: 3, running: 1, total: 5 }
      ],
      cards: [
        { id: 'c1', ms: 'M1', st: 'done' },
        { id: 'c2', ms: 'M1', st: 'running', title: 'Live card', wk: 'worker-a2', rc: 4, mr: 10, rs: '2026-12-09T11:30:00', sa: '2026-12-09T10:00:00' },
        { id: 'c3', ms: 'M1', st: 'review', pr: 99 },
        { id: 'c3b', ms: 'M1', st: 'ci_waiting' },
        { id: 'c3c', ms: 'M1', st: 'merge_queue' },
        { id: 'c4', ms: 'M1', st: 'blocked', unmet: 2 },
        { id: 'c4b', ms: 'M1', st: 'dep_gated' },
        { id: 'c5', ms: 'M1', st: 'running', title: 'Telemetry-only running', wk: 'worker-a4', rc: 1, rs: '2026-12-09T11:50:00', sa: '2026-12-09T11:50:00' }
      ]
    }
  }

  const msRows = m.buildLaneMilestoneRows(view)
  assert.deepEqual(msRows.map(r => r.id), ['M1', 'M3'], 'filters out 0-card tracks when non-empty tracks exist')
  assert.equal(msRows[0].done, 1)
  assert.equal(msRows[0].running, 2)
  assert.equal(msRows[0].ciQueue, 3)
  assert.equal(msRows[0].depGated, 2)
  assert.equal(msRows[0].total, 8)
  assert.equal(msRows[0].pct, 13)
  assert.equal(msRows[1].done, 3)
  assert.equal(msRows[1].running, 1)
  assert.equal(msRows[1].total, 5)
  assert.equal(msRows[1].pct, 60)

  // Synthesize groups from card.ms when telemetry.groups is absent
  const synthRows = m.buildLaneMilestoneRows({ telemetry: { cards: [{ id: 's1', ms: 'OPS', st: 'done' }] } })
  assert.equal(synthRows.length, 1)
  assert.equal(synthRows[0].id, 'OPS')
  assert.equal(synthRows[0].pct, 100)

  // In-flight deduplicates activeNowCards + telemetry.cards, parses naive UTC timestamps, sorts longest-running first
  const activeNow = [
    { card_id: 'c2', title: 'Live card', claimed_at: '2026-12-09T11:30:00+00:00', lease: { owner: 'worker-a2' }, runs: 4, working_session_id: 'sess-c2' }
  ]
  const inf = m.buildLaneInFlightRows(view, activeNow, nowMs)
  assert.equal(inf.length, 2, 'deduplicates c2 and includes telemetry-only running card c5')
  assert.equal(inf[0].cardId, 'c2')
  assert.equal(inf[0].track, 'M1')
  assert.equal(inf[0].worker, 'worker-a2')
  assert.equal(inf[0].nowLabel, '30m')
  assert.equal(inf[0].totalLabel, '2h')
  assert.equal(inf[0].runs, 4)
  assert.equal(inf[0].workingSessionId, 'sess-c2')
  assert.equal(inf[1].cardId, 'c5')
  assert.equal(inf[1].nowLabel, '10m')
  assert.equal(inf[1].totalLabel, '10m')

  // Regression guard: view.active includes non-running RepoLoopView groups (`manager`, `needs_you`, `pr_ci`, `merge_queue`)
  // such as owning_session outage holds (`status: 'blocked'`, `lease: null`, `phase_since` = blocked_at 45m ago).
  // None of those non-running rows may leak into In Flight Right Now.
  const mixedActive = [
    { card_id: 'c_mgr', title: 'Blocked owning_session card', group: 'manager', status: 'blocked', phase: 'blocked', phase_since: '2026-12-09T11:15:00+00:00', claimed_at: null, lease: null, runs: 6 },
    { card_id: 'c_ny', title: 'Blocked human ask', group: 'needs_you', status: 'blocked', phase: 'blocked', phase_since: '2026-12-09T11:10:00+00:00', claimed_at: null, lease: null, runs: 2 },
    { card_id: 'c_ci', title: 'Parked PR CI wait', group: 'pr_ci', status: 'scheduled', phase: 'pr_open', phase_since: '2026-12-09T11:20:00+00:00', claimed_at: null, lease: null, runs: 3 },
    { card_id: 'c_mq', title: 'Parked merge queue wait', group: 'merge_queue', status: 'scheduled', phase: 'merge_queue', phase_since: '2026-12-09T11:25:00+00:00', claimed_at: null, lease: null, runs: 1 },
    { card_id: 'c2', title: 'Live card', group: 'running', status: 'running', phase: 'working', claimed_at: '2026-12-09T11:30:00+00:00', lease: { owner: 'worker-a2' }, runs: 4, working_session_id: 'sess-c2' }
  ]
  assert.equal(m.isLoopCardActivelyRunning(mixedActive[0]), false)
  assert.equal(m.isLoopCardActivelyRunning(mixedActive[1]), false)
  assert.equal(m.isLoopCardActivelyRunning(mixedActive[2]), false)
  assert.equal(m.isLoopCardActivelyRunning(mixedActive[3]), false)
  assert.equal(m.isLoopCardActivelyRunning(mixedActive[4]), true)
  const filteredInf = m.buildLaneInFlightRows(view, mixedActive, nowMs)
  assert.deepEqual(filteredInf.map(r => r.cardId), ['c2', 'c5'], 'excludes blocked manager/needs_you and parked pr_ci/merge_queue rows from In Flight Right Now')
})

test('LaneDeckRightPane: In Flight Right Now excludes non-running view.active groups (manager, pr_ci, merge_queue, needs_you)', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  globalThis.window = {
    location: { hash: '#/local-hermes', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: { api: async () => ({ sessions: [{ id: 'local-hermes', title: 'repopt: Hermes', cwd: '/home/ubuntu/code/hermes' }] }) }
  }
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }

  const viewPayload = {
    version: 2,
    lane: 'hermes',
    lane_status: 'active',
    header: {
      title: 'hermes',
      concurrency: { running: 1, max: 8 },
      pipeline: { running: 1, pr_ci: 1, merge_queue: 1, next_up: 0, waiting: 0 }
    },
    active: [
      { card_id: 't_mgr_1', title: 'Outage held owning_session 1', group: 'manager', status: 'blocked', phase: 'blocked', phase_since: new Date(Date.now() - 45 * 60_000).toISOString(), claimed_at: null, lease: null, runs: 6 },
      { card_id: 't_mgr_2', title: 'Outage held owning_session 2', group: 'manager', status: 'blocked', phase: 'blocked', phase_since: new Date(Date.now() - 45 * 60_000).toISOString(), claimed_at: null, lease: null, runs: 6 },
      { card_id: 't_ci_1', title: 'Parked on PR checks', group: 'pr_ci', status: 'scheduled', phase: 'pr_open', phase_since: new Date(Date.now() - 40 * 60_000).toISOString(), claimed_at: null, lease: null, runs: 2 },
      { card_id: 't_mq_1', title: 'Parked in merge queue', group: 'merge_queue', status: 'scheduled', phase: 'merge_queue', phase_since: new Date(Date.now() - 35 * 60_000).toISOString(), claimed_at: null, lease: null, runs: 1 },
      { card_id: 't_ny_1', title: 'Waiting on human', group: 'needs_you', status: 'blocked', phase: 'blocked', phase_since: new Date(Date.now() - 50 * 60_000).toISOString(), claimed_at: null, lease: null, runs: 1 },
      { card_id: 't_live_1', title: 'Real running task', group: 'running', status: 'running', phase: 'working', claimed_at: new Date(Date.now() - 12 * 60_000).toISOString(), started_at: new Date(Date.now() - 75 * 60_000).toISOString(), lease: { owner: 'worker-a4' }, runs: 3, working_session_id: 'sess-live-1' }
    ],
    telemetry: {
      metrics: { done: 10, running: 1, total: 20 },
      cards: [
        { id: 't_mgr_1', st: 'blocked', title: 'Outage held owning_session 1' },
        { id: 't_mgr_2', st: 'running', title: 'Stale telemetry snapshot must not resurrect blocked view.active card' },
        { id: 't_ci_1', st: 'scheduled', title: 'Parked on PR checks' },
        { id: 't_live_1', st: 'running', title: 'Real running task', wk: 'worker-a4', rc: 3, mr: 10 }
      ]
    }
  }
  const store = m.createStore({
    rest: async path => {
      if (path === '/loops' || path.startsWith('/loops?')) {
        return { loops: [{ lane: 'hermes', title: 'hermes', running: 1, ready: 0, scheduled: 2, blocked: 3, status: 'active' }] }
      }
      if (path.startsWith('/loops/view')) return viewPayload
      return {}
    }
  })
  try {
    await store.fetchLoops()
    await store.fetchLoopView('hermes')
    store.$selectedLoopLane.set('hermes')

    const deckTree = render(m.LaneDeckRightPane({ store }))
    const deckRows = slot(deckTree, 'lane-deck-inflight-row')
    assert.equal(deckRows.length, 1, 'LaneDeckRightPane renders only the 1 genuinely running card')
    assert.equal(deckRows[0].props['data-card-id'], 't_live_1')
    assert.match(text(deckRows[0]), /Real running task.*worker-a4/)
    const summaryMap = Object.fromEntries(slot(deckTree, 'lane-deck-section-summary').map(s => [s.props['data-section'], text(s)]))
    assert.match(summaryMap.inflight, /^1 active · 1 worker · longest 12m$/)
  } finally {
    store.dispose()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('LaneDeckRightPane: surfaces circuit-breaker tripped cards even when block_kind != human, hides misleading Adjust button, and ignores stale portfolio counts', () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  globalThis.window = {
    location: { hash: '#/local-craftmax', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    hermesDesktop: { api: async () => ({ sessions: [] }) }
  }
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }

  const store = m.createStore({ rest: async () => ({}) })
  const opened = []
  const discussed = []
  store.openCardWorkingSession = arg => opened.push(arg)
  store.discussInLaneChat = arg => discussed.push(arg)
  try {
    store.$loopsData.set({
      loops: [
        {
          lane: 'craftmax',
          title: 'craftmax',
          running: 20,
          ready: 1,
          scheduled: 0,
          blocked: 1,
          cb_tripped: 1,
          max_concurrent_runs: 32
        }
      ]
    })
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        active: [],
        working_soon: [],
        waiting_on_you: [],
        specs: [],
        telemetry: {
          metrics: { cbTrippedCount: 1 },
          cards: [
            {
              id: 't_cb_1',
              title: 'craftmax: server write-boundary custody monitor',
              st: 'blocked',
              blockKind: 'owning_session',
              blockReason: 'consecutive_noop_releases',
              cbTripped: true,
              rc: 51,
              mr: 52,
              cc: 53,
              mc: 65,
              wait: { kind: 'system_condition', target: 'infra:github_quota' }
            },
            // Terminal done card with stale cbTripped must be excluded
            { id: 't_cb_done', title: 'Done CB card', st: 'done', cbTripped: true, rc: 10, mr: 10 },
            // Raw rc >= mr without cbTripped === true must NOT be inferred as tripped
            { id: 't_not_cb', title: 'High-run non-CB card', st: 'blocked', cbTripped: false, rc: 20, mr: 20 }
          ]
        }
      }
    })
    store.$selectedLoopLane.set('craftmax')

    const deck = render(m.LaneDeckRightPane({ store }))
    const healthStrip = slot(deck, 'lane-deck-health-strip')[0]
    assert.match(text(healthStrip), /1 circuit-breaker card tripped/)
    // No throttle/pause/CI alert active -> should NOT render misleading Adjust button
    assert.equal(all(healthStrip, n => n.props?.['data-action'] === 'lane-health-adjust').length, 0)

    const cbSection = slot(deck, 'lane-deck-cb-tripped')[0]
    assert.ok(cbSection, 'renders dedicated Circuit-Breaker Tripped section')
    assert.match(text(cbSection), /Circuit-Breaker Tripped \(1\)/)
    const cbCards = slot(cbSection, 'lane-cb-tripped-card')
    assert.equal(cbCards.length, 1, 'shows only active tripped card, excluding done and non-CB cards')
    assert.equal(cbCards[0].props['data-card-id'], 't_cb_1')
    assert.match(text(cbCards[0]), /server write-boundary custody monitor/)
    assert.match(text(cbCards[0]), /Vetter \/ Owning Session/)
    assert.match(text(cbCards[0]), /consecutive_noop_releases/)
    assert.match(text(cbCards[0]), /wait: system_condition infra:github_quota/)
    assert.match(text(cbCards[0]), /51\/52 runs/)

    const openBtn = all(cbCards[0], n => n.props?.['data-action'] === 'lane-cb-open-session')[0]
    const discussBtn = all(cbCards[0], n => n.props?.['data-action'] === 'lane-cb-discuss')[0]
    openBtn.props.onClick()
    discussBtn.props.onClick()
    assert.equal(opened.length, 1)
    assert.equal(opened[0].cardId, 't_cb_1')
    assert.equal(discussed.length, 1)
    assert.equal(discussed[0].card_id, 't_cb_1')
    assert.equal(discussed[0].lane, 'craftmax')

    // When view telemetry reports cbTrippedCount: 0 and no tripped cards, stale portfolio cb_tripped: 1 must not trigger alert
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        active: [],
        working_soon: [],
        waiting_on_you: [],
        specs: [],
        telemetry: { metrics: { cbTrippedCount: 0 }, cards: [] }
      }
    })
    const clearedDeck = render(m.LaneDeckRightPane({ store }))
    assert.doesNotMatch(text(slot(clearedDeck, 'lane-deck-health-strip')[0]), /circuit-breaker/i)
    assert.equal(slot(clearedDeck, 'lane-deck-cb-tripped').length, 0)

    // Fresh owning_session CB card (<=10m old, bare UTC `up` format from repopt telemetry) renders muted amber triage
    const twoMinAgoBareUtc = new Date(Date.now() - 2 * 60 * 1000).toISOString().slice(0, 16)
    const twentyFiveMinAgoBareUtc = new Date(Date.now() - 25 * 60 * 1000).toISOString().slice(0, 16)
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        active: [],
        working_soon: [],
        waiting_on_you: [],
        specs: [],
        telemetry: {
          metrics: { cbTrippedCount: 1 },
          cards: [
            {
              id: 't_cb_fresh',
              title: 'craftmax: fresh vetter triage card',
              st: 'blocked',
              blockKind: 'owning_session',
              blockReason: 'consecutive_noop_releases',
              cbTripped: true,
              rc: 3,
              mr: 10,
              up: twoMinAgoBareUtc
            }
          ]
        }
      }
    })
    const amberDeck = render(m.LaneDeckRightPane({ store }))
    const amberHealth = slot(amberDeck, 'lane-deck-health-strip')[0]
    assert.match(text(amberHealth), /1 circuit-breaker card in Auto-Vetter triage/)
    const amberSection = slot(amberDeck, 'lane-deck-cb-tripped')[0]
    assert.equal(amberSection.props['data-severity'], 'amber')
    assert.match(text(amberSection), /Auto-Vetter Triaging \(1\)/)
    const amberCard = slot(amberSection, 'lane-cb-tripped-card')[0]
    assert.equal(amberCard.props['data-severity'], 'amber')
    assert.match(text(amberCard), /Auto-Vetter Triaging/)

    // Stalled owning_session (>10m) + fresh owning_session: section turns red, stalled card sorts first as red, fresh stays amber
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        active: [],
        working_soon: [],
        waiting_on_you: [],
        specs: [],
        telemetry: {
          metrics: { cbTrippedCount: 2 },
          cards: [
            {
              id: 't_cb_fresh',
              title: 'craftmax: fresh vetter triage card',
              st: 'blocked',
              blockKind: 'owning_session',
              cbTripped: true,
              up: twoMinAgoBareUtc
            },
            {
              id: 't_cb_stalled',
              title: 'craftmax: stalled vetter card',
              st: 'blocked',
              blockKind: 'owning_session',
              cbTripped: true,
              up: twentyFiveMinAgoBareUtc
            }
          ]
        }
      }
    })
    const mixedDeck = render(m.LaneDeckRightPane({ store }))
    assert.match(text(slot(mixedDeck, 'lane-deck-health-strip')[0]), /2 circuit-breaker cards tripped/)
    const mixedSection = slot(mixedDeck, 'lane-deck-cb-tripped')[0]
    assert.equal(mixedSection.props['data-severity'], 'red')
    const mixedCards = slot(mixedSection, 'lane-cb-tripped-card')
    assert.equal(mixedCards[0].props['data-card-id'], 't_cb_stalled')
    assert.equal(mixedCards[0].props['data-severity'], 'red')
    assert.match(text(mixedCards[0]), /Vetter \/ Owning Session \(stalled \d+m\)/)
    assert.equal(mixedCards[1].props['data-card-id'], 't_cb_fresh')
    assert.equal(mixedCards[1].props['data-severity'], 'amber')
  } finally {
    store.dispose?.()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('stale cached asks render amber stale badge and Retry banner across Lanes sidebar, Waiting on You, and Attention Inbox', () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  let refreshCount = 0
  const ctx = {
    rest: async () => {
      refreshCount += 1
      return { items: [], asks: [], asks_ok: true, asks_configured: true, social_sessions: [] }
    }
  }
  globalThis.window = {
    location: { hash: '#/local-craftmax', search: '' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {}
  }
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} }
  const store = m.createStore(ctx)
  try {
    store.$loopsData.set({
      available: true,
      loops: [{ lane: 'craftmax', repo_path: '/home/ubuntu/code/craftmax', running: 1, max_concurrent: 4, open_tasks: 5 }]
    })
    store.$selectedLoopLane.set('craftmax')
    store.$asks.set([{
      ask_id: 'ask-stale-1',
      card_id: 't_stale_1',
      source: 'aurora',
      lane: 'craftmax',
      title: 'Cached red card',
      question: 'Retry?',
      choices: [{ id: 'retry', label: 'Retry', choice_action: 'retry' }]
    }])
    store.$asksMeta.set({ stale: true, lastSyncedAt: Date.now() - 180_000, gateway: 'hermes-hub', reason: 'Control plane unreachable' })

    // 1. Left Lanes sidebar shows amber (stale) pill instead of live red asks pill
    const sidebar = render(m.LanesSidebarSection({ store }))
    const pill = slot(sidebar, 'lanes-header-needs-you')[0]
    assert.ok(pill)
    assert.equal(pill.props['data-stale'], 'true')
    assert.match(text(pill), /1 ask \(stale\)/)

    // 2. Right Lane Deck Waiting on You shows Stale header + Retry banner
    const deck = render(m.LaneDeckRightPane({ store }))
    const waiting = slot(deck, 'lane-deck-waiting')[0]
    assert.ok(waiting)
    assert.equal(waiting.props['data-stale'], 'true')
    assert.match(text(waiting), /Waiting on You \(1\) · Stale/)
    const banner = slot(waiting, 'inbox-asks-stale-banner')[0]
    assert.ok(banner)
    assert.match(text(banner), /Cached asks \(last synced 3m ago\) · not live/)
    const retryBtn = all(banner, n => n.props?.['data-action'] === 'retry-stale-asks')[0]
    assert.ok(retryBtn)
    retryBtn.props.onClick()
    assert.equal(refreshCount, 1)

    // 3. Attention Inbox also renders the stale banner
    const page = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(page, 'inbox-asks-stale-banner').length, 1)
  } finally {
    store.dispose?.()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('fetchLoopView coalesces overlapping silent polls, uses 25s timeout, and surfaces per-lane refresh errors in Lane Deck', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  globalThis.window = { location: { hash: '#/' } }
  globalThis.document = { hidden: false }
  const restCalls = []
  let resolveFirst = null
  let failNext = false
  const ctx = {
    rest: (path, opts) => {
      restCalls.push({ path, opts })
      if (path.startsWith('/loops/view')) {
        if (failNext) return Promise.reject(new Error('Request timed out after 25000ms'))
        return new Promise(resolve => { resolveFirst = resolve })
      }
      return Promise.resolve({})
    },
    storage: { get: () => null, set: () => {} },
    onDispose: () => {}
  }
  const store = m.createStore(ctx, { state: {}, connections: { items: [] } })
  try {
    store.$loopsData.set({
      available: true,
      loops: [{ lane: 'craftmax', title: 'craftmax', running: 2, ready: 1, total: 10, cb_tripped: 0 }]
    })
    store.$selectedLoopLane.set('craftmax')

    // Overlapping coalesced poll must share the in-flight request instead of superseding/discarding it
    const p1 = store.fetchLoopView('craftmax', { silent: true, coalesce: true })
    const p2 = store.fetchLoopView('craftmax', { silent: true, coalesce: true })
    assert.equal(restCalls.filter(c => c.path.startsWith('/loops/view')).length, 1)
    assert.equal(restCalls[0].opts.timeoutMs, 25_000)

    resolveFirst({ lane: 'craftmax', telemetry: { metrics: { cbTrippedCount: 0 }, cards: [] } })
    const [r1, r2] = await Promise.all([p1, p2])
    assert.equal(r1.lane, 'craftmax')
    assert.equal(r2.lane, 'craftmax')
    assert.equal(store.$loopViewByLane.get().craftmax.lane, 'craftmax')
    assert.equal(store.$loopViewErrorByLane.get().craftmax, undefined)

    // Subsequent failure keeps cached view but surfaces stale-view warning in Lane Deck health strip
    failNext = true
    await store.fetchLoopView('craftmax', { silent: true })
    assert.match(store.$loopViewErrorByLane.get().craftmax, /timed out/i)
    const deck = render(m.LaneDeckRightPane({ store }))
    const healthStrip = slot(deck, 'lane-deck-health-strip')[0]
    assert.match(text(healthStrip), /View refresh failed \(showing cached\): Request timed out/)
    const refreshBtn = all(deck, n => n.props?.['data-action'] === 'lane-deck-refresh')[0]
    assert.ok(refreshBtn, 'Lane Deck HUD exposes manual refresh button')

    // Successful retry clears per-lane error
    failNext = false
    const p3 = store.fetchLoopView('craftmax')
    resolveFirst({ lane: 'craftmax', view_stale: true, view_stale_error: 'CP 503', telemetry: { metrics: { cbTrippedCount: 0 }, cards: [] } })
    await p3
    assert.equal(store.$loopViewErrorByLane.get().craftmax, undefined)
    // Server-side SWR stale error is surfaced in Lane Deck health strip
    const staleDeck = render(m.LaneDeckRightPane({ store }))
    assert.match(text(slot(staleDeck, 'lane-deck-health-strip')[0]), /View stale \(server refresh failed\): CP 503/)
  } finally {
    store.dispose?.()
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})

test('LaneDeckRightPane: Milestone Architecture Progress collapses completed milestones and completed tasks into clickable stacks', () => {
  const store = m.createStore({
    rest: async () => ({}),
    storage: { get: () => null, set: () => {} },
    onDispose: () => {}
  }, { state: {}, connections: { items: [] } })

  try {
    store.$loopsData.set({
      available: true,
      loops: [{ lane: 'craftmax', title: 'craftmax', running: 1, ready: 1, total: 9, cb_tripped: 0 }]
    })
    store.$selectedLoopLane.set('craftmax')
    store.$laneDeckSections.set({ milestones: true })
    store.$loopViewByLane.set({
      craftmax: {
        lane: 'craftmax',
        telemetry: {
          groups: [
            { id: 'M0', label: 'M0 Core' },
            { id: 'M1', label: 'M1 Packaging' },
            { id: 'M2', label: 'M2 Flightdeck' }
          ],
          cards: [
            { id: 'c1', title: 'Core A', st: 'done', ms: 'M0' },
            { id: 'c2', title: 'Core B', st: 'done', ms: 'M0' },
            { id: 'c3', title: 'Pkg A', st: 'done', ms: 'M1' },
            { id: 'c4', title: 'Pkg B', st: 'settled', ms: 'M1' },
            { id: 'c5', title: 'Polish DAG', st: 'running', wk: 'worker-a1', ms: 'M2' },
            { id: 'c6', title: 'Verify CI', st: 'ci', pr: 91, ms: 'M2' },
            { id: 'c7', title: 'Done Slice 1', st: 'done', ms: 'M2' },
            { id: 'c8', title: 'Done Slice 2', st: 'done', ms: 'M2' },
            { id: 'c9', title: 'Done Slice 3', st: 'done', ms: 'M2' }
          ]
        }
      }
    })

    // 1. Default collapsed: M0 & M1 (both 100% done) collapse into a single stack row; M2 renders directly
    const deck = render(m.LaneDeckRightPane({ store }))
    const msStack = slot(deck, 'lane-deck-milestone-done-stack')
    assert.equal(msStack.length, 1, 'completed milestones collapse into one stack row by default')
    assert.equal(msStack[0].props['data-completed-count'], 2)
    assert.equal(msStack[0].props['aria-expanded'], 'false')
    assert.match(text(msStack[0]), /✓ 2 completed milestones.*4\/4 · 100%/)
    const visibleMsRows = slot(deck, 'lane-deck-milestone-row')
    assert.deepEqual(visibleMsRows.map(r => r.props['data-milestone']), ['M2'])

    // 2. Clicking the completed-milestones stack unstacks M0, M1, M2; clicking again re-stacks
    msStack[0].props.onClick()
    const unstackedDeck = render(m.LaneDeckRightPane({ store }))
    assert.equal(slot(unstackedDeck, 'lane-deck-milestone-done-stack')[0].props['aria-expanded'], 'true')
    assert.deepEqual(slot(unstackedDeck, 'lane-deck-milestone-row').map(r => r.props['data-milestone']), ['M0', 'M1', 'M2'])
    slot(unstackedDeck, 'lane-deck-milestone-done-stack')[0].props.onClick()
    assert.deepEqual(slot(render(m.LaneDeckRightPane({ store })), 'lane-deck-milestone-row').map(r => r.props['data-milestone']), ['M2'])

    // 3. Expanding M2 shows active cards (without redundant RUN/CI/DONE text) + collapsed stack of 3 completed tasks
    visibleMsRows[0].props.onClick()
    const m2Expanded = render(m.LaneDeckRightPane({ store }))
    const cardRows = slot(m2Expanded, 'lane-deck-milestone-card-row')
    assert.equal(cardRows.length, 2, 'only active cards render individually while milestone done tasks are stacked')
    assert.equal(text(cardRows[0]), 'Polish DAGworker-a1')
    assert.equal(text(cardRows[1]), 'Verify CI#91')
    const doneCardsStack = slot(m2Expanded, 'lane-deck-milestone-cards-done-stack')
    assert.equal(doneCardsStack.length, 1)
    assert.equal(doneCardsStack[0].props['data-done-count'], 3)
    assert.match(text(doneCardsStack[0]), /✓ 3 completed tasks/)

    // Clicking the milestone done-cards stack unstacks the 3 done tasks (2 active + 3 done = 5 card rows); clicking again re-stacks
    doneCardsStack[0].props.onClick()
    const m2CardsUnstacked = render(m.LaneDeckRightPane({ store }))
    assert.equal(slot(m2CardsUnstacked, 'lane-deck-milestone-card-row').length, 5)
    slot(m2CardsUnstacked, 'lane-deck-milestone-cards-done-stack')[0].props.onClick()
    assert.equal(slot(render(m.LaneDeckRightPane({ store })), 'lane-deck-milestone-card-row').length, 2)
  } finally {
    store.dispose?.()
  }
})

test('canonical /loops session binding starts compact lane hydration before session metadata resolves', async () => {
  const reads = []
  let release
  host.activeConnectionId = () => 'local'
  host.state.focusedStoredSessionId = { get: () => 'default:bound-alpha' }
  const store = m.createStore({
    api: () => new Promise(resolve => { release = resolve }),
    rest: async path => {
      reads.push(path)
      if (path.startsWith('/loops/view')) return { lane: 'alpha', compact: true, telemetry: { cards: [] } }
      if (path === '/loops') return { available: true, loops: [{ lane: 'alpha', session_id: 'bound-alpha' }] }
      return {}
    }
  })
  try {
    await store.fetchLoops()
    await sleep(0)
    assert.equal(store.$selectedLoopLane.get(), 'alpha')
    assert.ok(reads.includes('/loops/view?lane=alpha&compact=1'))
    assert.equal(typeof release, 'function', 'session metadata request is still pending')
  } finally { release?.({ sessions: [] }); store.dispose(); delete host.state.focusedStoredSessionId }
})

test('portfolio seeds render milestones, in flight and DAG without a second detail read; explorer still requests full view', async () => {
  const reads = []
  delete host.state.focusedStoredSessionId
  const seed = { lane: 'alpha', compact: true, telemetry: {
    cards: [{ id: 'c1', st: 'running', ms: 'm1' }], groups: [{ id: 'm1' }], dagNodes: [{ id: 'c1' }]
  } }
  const store = m.createStore({ rest: async path => {
    reads.push(path)
    if (path === '/loops') return { available: true, loops: [{ lane: 'alpha', deck_view: seed }] }
    return { lane: 'alpha', telemetry: { commandDocuments: ['full explorer'] } }
  } })
  try {
    await store.fetchLoops()
    assert.equal(store.$loopViewByLane.get().alpha.compact, true)
    assert.deepEqual(store.$loopViewByLane.get().alpha.telemetry, seed.telemetry)
    globalThis.window = { location: { hash: '#/loops' } }
    await store.fetchLoopView('alpha')
    assert.ok(reads.includes('/loops/view?lane=alpha&compact=0'))
    assert.deepEqual(store.$loopViewByLane.get().alpha.telemetry.commandDocuments, ['full explorer'])
    await store.fetchLoops()
    assert.equal(store.$loopViewByLane.get().alpha.compact, undefined, 'seed must not downgrade a full explorer view')
  } finally { store.dispose(); delete globalThis.window }
})

test('compact milestone history keeps settled counts alongside live cards', async () => {
  const { buildLaneMilestoneRows } = await import('../deck-lane-progress-model.js')
  const rows = buildLaneMilestoneRows({ compact: true, telemetry: {
    settledByGroup: { m1: 100, m2: 20 },
    cards: [{ id: 'active', ms: 'm1', st: 'running' }]
  } })
  assert.equal(rows.find(r => r.id === 'm1').total, 101)
  assert.equal(rows.find(r => r.id === 'm1').done, 100)
  assert.equal(rows.find(r => r.id === 'm2').total, 20)
})
