// node --test: push-driven refresh (plugin.inbox.changed), per-connection reads, hidden pause, 5-minute safety poll.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections"; export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = () => null; export const SidebarSectionRow = () => null; export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=()=>{};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))
const m = await import('../plugin.js')
const host = globalThis.__host
host.activeConnectionId = () => 'local'
host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }, { id: 'mini', kind: 'ssh' }] }
const sleep = ms => new Promise(r => setTimeout(r, ms))

function fakeDocument() {
  const listeners = new Set()
  return {
    hidden: false,
    addEventListener: (t, f) => { if (t === 'visibilitychange') listeners.add(f) },
    removeEventListener: (t, f) => listeners.delete(f),
    show() { this.hidden = false; for (const f of listeners) f() },
    hide() { this.hidden = true; for (const f of listeners) f() },
    listeners
  }
}

function setup() {
  const calls = []
  const items = { local: [{ session_id: 'a', updated_at: 1 }], mini: [{ session_id: 'b', updated_at: 2 }] }
  const ctx = {
    storage: { get: (k, f) => f, set() {} },
    hubRest: async () => null,
    hubGatewayName: () => '',
    rest: async (path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      calls.push(gw)
      return { items: items[gw], profile: 'default', feed: `feed-${gw}` }
    }
  }
  return { ctx, calls, items, store: m.createStore(ctx) }
}

test('a push re-reads only the connection whose /items carried that feed; a burst is one read', async () => {
  globalThis.document = fakeDocument()
  try {
    const { store, calls, items } = setup()
    await store.refresh()
    assert.deepEqual(calls.sort(), ['local', 'mini'])
    calls.length = 0
    items.mini = [{ session_id: 'b', updated_at: 2 }, { session_id: 'c', updated_at: 9, unread: true }]
    store.onChanged({ type: m.CHANGED_EVENT, payload: { feed: 'feed-mini', seq: 1 } })
    store.onChanged({ type: m.CHANGED_EVENT, payload: { feed: 'feed-mini', seq: 2 } })
    await sleep(500)
    assert.deepEqual(calls, ['mini'], 'coalesced into one read of that connection only')
    assert.deepEqual(store.$items.get().map(i => `${i.gateway}:${i.session_id}`), ['mini:c', 'mini:b', 'local:a'])
  } finally { delete globalThis.document }
})

test('a push from an unknown feed reads every connection', async () => {
  globalThis.document = fakeDocument()
  try {
    const { store, calls } = setup()
    store.onChanged({ payload: { feed: 'feed-elsewhere', seq: 1 } })
    await sleep(500)
    assert.deepEqual(calls.sort(), ['local', 'mini'])
  } finally { delete globalThis.document }
})

test('while hidden a push reads nothing; showing the window runs one full pass', async () => {
  const doc = globalThis.document = fakeDocument()
  try {
    const { store, calls } = setup()
    await store.refresh()
    calls.length = 0
    doc.hidden = true
    store.onChanged({ payload: { feed: 'feed-mini', seq: 3 } })
    await sleep(500)
    assert.deepEqual(calls, [])
    doc.hidden = false
    await store.onShow()
    assert.deepEqual(calls.sort(), ['local', 'mini'])
  } finally { delete globalThis.document }
})

test('register: subscribes to the push, polls every 5 min only while visible, refreshes when shown', async () => {
  const doc = globalThis.document = fakeDocument()
  try {
    const intervals = []
    const subs = []
    const disposers = []
    let reads = 0
    m.default.register({
      storage: { get: (k, f) => f, set() {} },
      rest: async () => { reads++; return { items: [], feed: 'f' } },
      setInterval: (fn, ms) => intervals.push({ fn, ms }),
      onEvent: (name, fn) => { subs.push(name); return () => subs.splice(subs.indexOf(name), 1) },
      register() {},
      onDispose: fn => disposers.push(fn)
    })
    await sleep(10)
    assert.deepEqual(subs, [m.CHANGED_EVENT, m.SESSION_PANEL_CHANGED_EVENT, m.AURORA_EVENT, '*'])
    assert.deepEqual(intervals.map(i => i.ms), [5 * 60_000, 20_000])
    const base = reads
    doc.hidden = true
    intervals[0].fn()
    intervals[1].fn()
    await sleep(10)
    assert.equal(reads, base, 'no poll while hidden')
    doc.show()
    await sleep(10)
    assert.ok(reads > base, 'shown again: one refresh')
    for (const d of disposers) d()
    assert.deepEqual(subs, [])
    assert.equal(doc.listeners.size, 0)
  } finally { delete globalThis.document }
})

test('refreshGateway replaces only that connection while preserving other connections', async () => {
  globalThis.document = fakeDocument()
  try {
    const { store, items } = setup()
    await store.refresh()
    const key = () => store.$items.get().map(i => `${i.gateway}:${i.session_id}`).sort()
    assert.deepEqual(key(), ['local:a', 'mini:b'])
    items.local = [{ session_id: 'a2', updated_at: 5 }]
    await store.refreshGateway('local')
    assert.deepEqual(key(), ['local:a2', 'mini:b'])
  } finally { delete globalThis.document }
})

test('alternating feeds route each push to its own connection, and a gateway restart (new feed) re-maps', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store, calls } = setup()
    await store.refresh()
    for (const [feed, want] of [['feed-mini', 'mini'], ['feed-local', 'local'], ['feed-mini', 'mini'], ['feed-local', 'local']]) {
      calls.length = 0
      store.onChanged({ payload: { feed, seq: 1 } })
      await sleep(450)
      assert.deepEqual(calls, [want])
    }
    // mini restarted: its next answer carries a new feed; the old one no longer maps to it.
    const rest = ctx.rest
    ctx.rest = async (path, opts = {}) => ({ ...(await rest(path, opts)), ...(opts.connectionId === 'mini' ? { feed: 'feed-mini-2' } : {}) })
    await store.refreshGateway('mini')
    calls.length = 0
    store.onChanged({ payload: { feed: 'feed-mini-2', seq: 1 } })
    await sleep(450)
    assert.deepEqual(calls, ['mini'])
    calls.length = 0
    store.onChanged({ payload: { feed: 'feed-mini', seq: 9 } })
    await sleep(450)
    assert.deepEqual(calls.sort(), ['local', 'mini'], 'a stale feed is unknown: read everything')
  } finally { delete globalThis.document }
})

test('a single-gateway answer older than a full pass never overwrites the newer rows', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store, items } = setup()
    await store.refresh()
    let release
    const rest = ctx.rest
    ctx.rest = async (path, opts = {}) => {
      const snap = { ...(await rest(path, opts)) }
      if (opts.connectionId === 'mini' && !release) await new Promise(r => { release = r }) // the single read stalls
      return snap
    }
    items.mini = [{ session_id: 'old', updated_at: 1 }]
    const single = store.refreshGateway('mini') // starts first, with the old rows
    await sleep(5)
    items.mini = [{ session_id: 'new', updated_at: 2 }]
    await store.refresh() // starts later, lands first
    release()
    await single
    assert.deepEqual(store.$items.get().filter(i => i.gateway === 'mini').map(i => i.session_id), ['new'])
  } finally { delete globalThis.document }
})

test('failed or timed-out secondary gateway never pins resolved Aurora asks once routed gateway succeeds', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store } = setup()
    let localFail = true
    let miniFail = false
    let liveAsks = [{ ask_id: 'ask-resolved-1', card_id: 't_1', source: 'aurora', lane: 'craftmax', title: 'Stale red card' }]
    let releaseMini = null
    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') {
        if (localFail) throw new Error('hub restarting')
        return { feed: 'feed-local', asks_ok: true, items: [{ session_id: 'loc-1', updated_at: 1 }], asks: liveAsks }
      }
      if (releaseMini) await new Promise(r => { releaseMini = r })
      if (miniFail) throw new Error('mini timed out')
      return { feed: 'feed-mini', asks_ok: true, items: [{ session_id: 'mini-1', updated_at: 1 }], asks: liveAsks }
    }

    // Pass 1: routed (local) fails during restart while mini succeeds -> ask gets tagged gateway='mini'
    await store.refresh()
    assert.deepEqual(store.$asks.get().map(a => `${a.gateway}:${a.ask_id}`), ['mini:ask-resolved-1'])

    // Pass 2: ask is resolved in Aurora CP; routed (local) recovers while mini stalls then times out
    localFail = false
    miniFail = true
    liveAsks = []
    let unblockMini
    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') {
        return { feed: 'feed-local', asks_ok: true, items: [{ session_id: 'loc-1', updated_at: 2 }], asks: [] }
      }
      await new Promise(r => { unblockMini = r })
      throw new Error('mini timed out')
    }
    const p = store.refresh()
    await sleep(10)
    // Even mid-refresh while mini is still pending, routed gateway's authoritative answer clears the stale Aurora ask
    assert.deepEqual(store.$asks.get(), [], 'commitPartial clears stale Aurora ask immediately')
    unblockMini()
    await p
    assert.deepEqual(store.$asks.get(), [], 'failed secondary gateway does not resurrect resolved Aurora ask')
    assert.deepEqual(store.$items.get().map(i => `${i.gateway}:${i.session_id}`).sort(), ['local:loc-1', 'mini:mini-1'], 'gateway-local items from failed secondary remain intact')
  } finally { delete globalThis.document }
})

test('refreshGateway on routed gateway clears stale Aurora asks tagged to other gateways', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store } = setup()
    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') throw new Error('hub restarting')
      return {
        feed: 'feed-mini',
        asks_ok: true,
        items: [{ session_id: 'mini-1', updated_at: 1 }],
        asks: [
          { ask_id: 'ask-aurora-1', source: 'aurora', title: 'Resolved Aurora ask' },
          { ask_id: 'ask-local-only', source: 'custom-local', title: 'Non-Aurora ask' }
        ]
      }
    }
    await store.refresh()
    assert.equal(store.$asks.get().length, 2)

    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') {
        return { feed: 'feed-local', asks_ok: true, items: [], asks: [{ ask_id: 'ask-oob', source: 'aurora', title: 'Live OOB' }] }
      }
      throw new Error('mini unreachable')
    }
    await store.refreshGateway('local')
    assert.deepEqual(
      store.$asks.get().map(a => `${a.gateway}:${a.ask_id}`).sort(),
      ['local:ask-oob', 'mini:ask-local-only']
    )
    assert.deepEqual(store.$items.get().map(i => `${i.gateway}:${i.session_id}`), ['mini:mini-1'])
  } finally { delete globalThis.document }
})

test('unconfigured secondary gateway does not wipe routed Aurora asks during a routed outage', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store } = setup()
    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') {
        return { feed: 'feed-local', asks_ok: true, items: [], asks: [{ ask_id: 'ask-live', source: 'aurora', title: 'Open ask' }] }
      }
      return { feed: 'feed-mini', asks_ok: true, asks_configured: false, items: [], asks: [] }
    }
    await store.refresh()
    assert.deepEqual(store.$asks.get().map(a => a.ask_id), ['ask-live'])

    // Now routed gateway blips while unconfigured mini still responds with asks: []
    ctx.rest = async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') throw new Error('brief hub restart')
      return { feed: 'feed-mini', asks_ok: true, asks_configured: false, items: [], asks: [] }
    }
    await store.refresh()
    assert.deepEqual(store.$asks.get().map(a => a.ask_id), ['ask-live'], 'unconfigured secondary must not wipe routed Aurora snapshot')
    assert.equal(store.$asksMeta.get().stale, true, 'all Aurora-capable gateways unavailable marks snapshot stale')
  } finally { delete globalThis.document }
})

test('single-source Aurora asks: secondary gateways use include_asks=0 and fallback only when routed fails or is unconfigured', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store } = setup()
    const seen = []
    ctx.rest = async (path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      seen.push(`${gw}:${path}`)
      if (gw === 'local') {
        return { feed: 'feed-local', asks_ok: true, asks_configured: true, items: [{ session_id: 'l1', updated_at: 1 }], asks: [{ ask_id: 'a-live', source: 'aurora', title: 'Live' }] }
      }
      return { feed: 'feed-mini', asks_ok: true, items: [{ session_id: 'm1', updated_at: 1 }], asks: [{ ask_id: 'a-ignored', source: 'aurora', title: 'Should be ignored' }] }
    }
    await store.refresh()
    assert.deepEqual(seen.sort(), ['local:/items', 'mini:/items?include_asks=0'])
    assert.deepEqual(store.$asks.get().map(a => `${a.gateway}:${a.ask_id}`), ['local:a-live'])
    assert.equal(store.$asksMeta.get().stale, false)
    assert.equal(store.$asksMeta.get().gateway, 'local')

    // Secondary refreshGateway uses include_asks=0 and does not touch $asks
    seen.length = 0
    await store.refreshGateway('mini')
    assert.deepEqual(seen, ['mini:/items?include_asks=0'])
    assert.deepEqual(store.$asks.get().map(a => a.ask_id), ['a-live'])

    // When routed (local) is unconfigured, refresh() falls back to reachable secondary with /items
    seen.length = 0
    ctx.rest = async (path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      seen.push(`${gw}:${path}`)
      if (gw === 'local') {
        return { feed: 'feed-local', asks_ok: true, asks_configured: false, items: [], asks: [] }
      }
      if (path === '/items') {
        return { feed: 'feed-mini', asks_ok: true, asks_configured: true, items: [], asks: [{ ask_id: 'a-fb', source: 'aurora', title: 'Fallback live' }] }
      }
      return { feed: 'feed-mini', asks_ok: true, asks_configured: false, items: [], asks: [] }
    }
    await store.refresh()
    assert.ok(seen.includes('mini:/items'), 'falls back to secondary /items when routed is unconfigured')
    assert.deepEqual(store.$asks.get().map(a => `${a.gateway}:${a.ask_id}`), ['mini:a-fb'])
    assert.equal(store.$asksMeta.get().stale, false)
    assert.equal(store.$asksMeta.get().gateway, 'mini')

    // When all Aurora-capable gateways fail, $asksMeta.stale becomes true and clears on recovery
    ctx.rest = async () => { throw new Error('all gateways down') }
    await store.refresh()
    assert.equal(store.$asksMeta.get().stale, true)
    assert.deepEqual(store.$asks.get().map(a => a.ask_id), ['a-fb'], 'cached asks retained while marked stale')

    ctx.rest = async (path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') return { feed: 'feed-local', asks_ok: true, asks_configured: true, items: [], asks: [] }
      return { feed: 'feed-mini', asks_ok: true, asks_configured: false, items: [], asks: [] }
    }
    await store.refresh()
    assert.equal(store.$asksMeta.get().stale, false)
    assert.deepEqual(store.$asks.get(), [])
    // Skipped secondary gateway never falsely reports asksHealthy=true
    assert.equal(store.$asksHealthy.get().local, true)
    assert.equal(store.$asksHealthy.get().mini, false)
  } finally { delete globalThis.document }
})

test('unconfigured Aurora setups never show stale banner, and failed fallback probes keep $asksHealthy false', async () => {
  globalThis.document = fakeDocument()
  try {
    const { ctx, store } = setup()
    // 1. Both gateways healthy but Aurora unconfigured -> stale stays false
    ctx.rest = async () => ({ feed: 'f', asks_ok: true, asks_configured: false, items: [], asks: [] })
    await store.refresh()
    assert.equal(store.$asksMeta.get().stale, false, 'unconfigured Aurora must not trigger stale banner')

    // 2. Primary fails and secondary's /items fallback throws -> $asksHealthy is false on ALL gateways and stale is true
    ctx.rest = async (path, opts = {}) => {
      const gw = opts.connectionId || 'local'
      if (gw === 'local') throw new Error('hub down')
      if (path === '/items?include_asks=0') return { feed: 'f-mini', asks_ok: true, items: [], asks: [] }
      throw new Error('aurora down on mini too')
    }
    await store.refresh()
    assert.equal(store.$asksMeta.get().stale, true)
    assert.equal(store.$asksHealthy.get().local, false)
    assert.equal(store.$asksHealthy.get().mini, false)
  } finally { delete globalThis.document }
})

test('forced refresh bypasses a warm secondary items cache and still skips asks', async () => {
  const { ctx, store } = setup()
  let canonical = [{ session_id: 'cached', updated_at: 1 }]
  let cached
  const reads = []
  ctx.rest = async (path, { connectionId = 'local' }) => {
    if (connectionId === 'local') return { items: [], asks_ok: true, asks_configured: true }
    const { searchParams } = new URL(path, 'http://inbox')
    reads.push(searchParams.get('include_asks'))
    if (!cached || searchParams.get('refresh') === '1') cached = canonical
    return { items: cached, asks: [], feed: 'feed-mini' }
  }
  try {
    await store.refresh()
    assert.deepEqual(store.$items.get().map(i => i.session_id), ['cached'])
    canonical = [{ session_id: 'fresh', updated_at: 2 }]
    await store.refresh({ force: true })
    assert.deepEqual(store.$items.get().map(i => i.session_id), ['fresh'])
    assert.deepEqual(reads, ['0', '0'])
  } finally {
    store.dispose()
  }
})
