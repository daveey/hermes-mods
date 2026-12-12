import { test } from 'node:test'
import assert from 'node:assert/strict'
import { host } from '../test-support/attention-inbox.mjs'
const { createStore } = await import('../aurora-client.js')
const { createCanonicalStore } = await import('../../session-panel/canonical-store.js')
const { linkCanonicalStore, reconcileCanonicalInbox } = await import('../client-canonical-store.js')
const models = await import('../../session-panel/aurora-projection.js')

const model = revision => ({ version: 1, revision, header: { counts: {}, pips: [] },
  sections: Object.fromEntries(['needs_you', 'stuck', 'running', 'waiting', 'ready', 'done'].map(k => [k, []])) })
const tick = () => new Promise(resolve => setTimeout(resolve, 0))

test('both consumers share actual global ingestion and scoped model reads without sharing authority', async () => {
  const previous = globalThis.window
  const win = globalThis.window = new EventTarget()
  const doc = new EventTarget()
  const env = { window: win, document: doc, setInterval: () => 1, clearInterval: () => {} }
  const service = createCanonicalStore(env)
  win.__sessionPanel = { projection: service }
  let itemRequests = 0, modelRequests = 0, itemReductions = 0, modelReductions = 0
  let revision = 1
  host.state.focusedStoredSessionId = { get: () => 'S' }
  host.state.focusedSessionOwner = { get: () => ({ connectionId: 'local', profile: 'default' }) }
  const store = createStore({ rest: async path => {
    if (path === '/decide') return { ok: true }
    assert.equal(path, '/items')
    itemRequests++
    return { items: [{ session_id: 'S', updated_at: revision }], asks_ok: true, asks_configured: true,
      asks: [{ ask_id: 'global-only', source: 'aurora', session_id: 'OTHER' }],
      social_sessions: [{ session_id: 'social' }], discussions: { S: ['discussion'] } }
  } })
  const offItems = store.$items.listen(() => itemReductions++)
  const offModels = () => modelReductions++
  models.modelSubs.add(offModels)
  win.hermesDesktop = { api: async req => {
    assert.equal(req.path, models.FEED_PATH)
    modelRequests++
    return { feed: 'F', epoch: 'E', rev: revision, profile: 'default',
      bundles: { S: { session: 'S', model: model(revision) } } }
  } }
  service.attach({ id: 'session-panel', state: models, refresh: models.feedPass, interval: 60000 })
  const detach = linkCanonicalStore(store, env)
  try {
    const a = service.read('inbox'), b = service.read('inbox')
    assert.equal(a, b)
    await Promise.all([a, b])
    assert.equal(itemRequests, 1)
    assert.equal(itemReductions, 1, 'one global reducer pass for two consumer reads')
    assert.equal(service.get('inbox').$asks, store.$asks)
    assert.equal(store.$socialSessions.get()[0].session_id, 'social')
    assert.deepEqual(store.$discussionsByGw.get().local, { S: ['discussion'] })
    assert.equal(models.cachedModel({ connectionId: 'local', profile: 'default', session: 'S' }), null,
      'global list cannot supply a model')
    const c = service.read('session-panel'), d = service.read('session-panel')
    assert.equal(c, d)
    await c
    assert.equal(modelRequests, 1)
    assert.equal(modelReductions, 1, 'one model ingestion for two consumer reads')
    const route = { connectionId: 'local', profile: 'default', session: 'S' }
    assert.equal(service.get('session-panel').cachedModel(route).revision, 1)
    assert.equal(models.feedVouches(route), false, 'HTTP alone never supplies live freshness')
    assert.equal(models.cachedModel({ ...route, profile: 'other' }), null)
    revision = 2
    await reconcileCanonicalInbox(store.refresh, { models: true, window: win })
    assert.equal(itemRequests, 2)
    assert.equal(modelRequests, 2)
    assert.equal(models.cachedModel(route).revision, 2)
    assert.equal(store.$asks.get()[0].ask_id, 'global-only', 'scoped empty needs-you never clears global asks')
    revision = 3
    await store.decideAsk({ uid: 'ask:global-only', ask_id: 'global-only', session_id: 'OTHER', gateway: 'local' }, { id: 'approve', action: 'release' })
    await tick()
    assert.equal(itemRequests, 3, 'Inbox action reconciles the global reducer once')
    assert.equal(modelRequests, 3, 'Inbox action refreshes the existing Panel model owner')
    assert.equal(models.cachedModel(route).revision, 3)
  } finally {
    detach(); service.dispose(); store.dispose(); offItems(); models.modelSubs.delete(offModels)
    models.resetProjectionForTests(); globalThis.window = previous
  }
})

test('direct and canonical ordinary reads share one request and ingestion in either order', async () => {
  for (const canonicalFirst of [false, true]) {
    const previous = globalThis.window
    const win = globalThis.window = new EventTarget()
    const env = { window: win, setInterval: () => 1, clearInterval: () => {} }
    const service = createCanonicalStore(env)
    win.__sessionPanel = { projection: service }
    let requests = 0, reductions = 0, release
    const store = createStore({ rest: async () => {
      requests++
      await new Promise(resolve => { release = resolve })
      return { items: [], asks: [], asks_ok: true, asks_configured: true }
    } })
    const off = store.$items.listen(() => reductions++)
    const detach = linkCanonicalStore(store, env)
    try {
      const first = canonicalFirst ? service.read('inbox') : store.refresh()
      await tick()
      const second = canonicalFirst ? store.refresh() : service.read('inbox')
      await tick()
      release(); await first; await tick()
      assert.equal(requests, 1)
      await second
      assert.equal(reductions, 1)
    } finally { detach(); service.dispose(); store.dispose(); off(); globalThis.window = previous }
  }
})

test('standalone decision forces a read after a direct pre-write flight', async () => {
  const previous = globalThis.window
  globalThis.window = new EventTarget()
  let requests = 0, release
  const store = createStore({ rest: async path => {
    if (path === '/decide') return { ok: true }
    const pass = ++requests
    if (pass === 1) await new Promise(resolve => { release = resolve })
    return { items: [{ session_id: 'S', updated_at: pass }], asks: [], asks_ok: true, asks_configured: true }
  } })
  try {
    const old = store.refresh()
    await tick()
    const decision = store.decideAsk({ uid: 'ask:A', ask_id: 'A', source: 'aurora', session_id: 'S', gateway: 'local' }, { id: 'approve', action: 'release' })
    await tick(); release(); await old; await decision; await tick(); await tick()
    assert.equal(requests, 2)
    assert.equal(store.$items.get()[0].updated_at, 2)
  } finally { store.dispose(); globalThis.window = previous }
})

for (const action of ['archive', 'accept', 'junk', 'act']) {
  test(`${action} reconciles after a pending pre-write card read`, async () => {
    const previous = globalThis.window
    globalThis.window = new EventTarget()
    let requests = 0, release, committed = false
    const store = createStore({ rest: async (path, opts) => {
      if (opts?.method === 'POST') { committed = true; return { ok: true } }
      assert.equal(path, '/items')
      const pass = ++requests
      const items = committed ? [] : [{ session_id: 'S', updated_at: 1 }]
      if (pass === 2) await new Promise(resolve => { release = resolve })
      return { items, asks: [], asks_ok: true, asks_configured: true }
    } })
    try {
      await store.refresh()
      const item = store.$items.get()[0]
      const old = store.refresh()
      await tick()
      if (action === 'archive' || action === 'accept') await store[action](item)
      else await store.act(item, { id: action, kind: action === 'junk' ? 'junk' : 'task' })
      release(); await old; await tick(); await tick()
      assert.equal(requests, 3, 'write requires a new read after the stale pass')
      assert.deepEqual(store.$items.get(), [], 'stale pre-write answer cannot remain painted')
    } finally { store.dispose(); globalThis.window = previous }
  })
}

test('direct and canonical ordinary model passes deduplicate in both orders', async () => {
  for (const canonicalFirst of [false, true]) {
    const previous = globalThis.window
    const win = globalThis.window = new EventTarget()
    let requests = 0, reductions = 0, release
    host.state.focusedStoredSessionId = { get: () => 'S' }
    host.state.focusedSessionOwner = { get: () => ({ connectionId: 'local', profile: 'default' }) }
    win.hermesDesktop = { api: async () => {
      requests++
      await new Promise(resolve => { release = resolve })
      return { feed: 'F', epoch: 'E', rev: 1, profile: 'default', bundles: { S: { session: 'S', model: model(1) } } }
    } }
    const changed = () => reductions++
    models.modelSubs.add(changed)
    const service = createCanonicalStore({ setInterval: () => 1, clearInterval: () => {} })
    service.attach({ id: 'session-panel', state: models, refresh: models.feedPass, interval: 1 })
    try {
      const first = canonicalFirst ? service.read('session-panel') : models.feedPass()
      await tick()
      const second = canonicalFirst ? models.feedPass() : service.read('session-panel')
      await tick(); release(); await first; await tick()
      assert.equal(requests, 1)
      await second
      assert.equal(reductions, 1)
    } finally { service.dispose(); models.modelSubs.delete(changed); models.resetProjectionForTests(); globalThis.window = previous }
  }
})

test('model invalidation cannot join a direct pre-write model pass', async () => {
  const previous = globalThis.window
  const win = globalThis.window = new EventTarget()
  let requests = 0, release
  host.state.focusedStoredSessionId = { get: () => 'S' }
  host.state.focusedSessionOwner = { get: () => ({ connectionId: 'local', profile: 'default' }) }
  win.hermesDesktop = { api: async () => {
    const pass = ++requests
    if (pass === 1) await new Promise(resolve => { release = resolve })
    return { feed: 'F', epoch: 'E', rev: pass, profile: 'default', bundles: { S: { session: 'S', model: model(pass) } } }
  } }
  const service = createCanonicalStore({ setInterval: () => 1, clearInterval: () => {} })
  service.attach({ id: 'session-panel', state: models, refresh: models.feedPass,
    reconcile: models.feedPassCommitted, interval: 1 })
  try {
    const old = models.feedPass()
    await tick()
    const after = service.invalidate('session-panel')
    await tick(); assert.equal(requests, 1)
    release(); await old; await after
    assert.equal(requests, 2)
    assert.equal(models.cachedModel({ connectionId: 'local', profile: 'default', session: 'S' }).revision, 2)
  } finally { service.dispose(); models.resetProjectionForTests(); globalThis.window = previous }
})

test('pending committed Inbox reconciliation survives provider disable and replacement', async () => {
  for (const replacement of [false, true]) {
    const previous = globalThis.window
    const win = globalThis.window = new EventTarget()
    const env = { window: win, setInterval: () => 1, clearInterval: () => {} }
    const service = createCanonicalStore(env)
    win.__sessionPanel = { projection: service }
    let requests = 0, release, next
    const store = createStore({ rest: async () => {
      const pass = ++requests
      if (pass === 1) await new Promise(resolve => { release = resolve })
      return { items: [{ session_id: 'S', updated_at: pass }], asks: [], asks_ok: true, asks_configured: true }
    } })
    const detach = linkCanonicalStore(store, env)
    try {
      const old = service.read('inbox')
      await tick()
      const after = reconcileCanonicalInbox(store.refreshCommitted, { window: win })
      delete win.__sessionPanel
      if (replacement) { next = createCanonicalStore(env); win.__sessionPanel = { projection: next } }
      win.dispatchEvent(new Event('hermes:canonical-store-changed'))
      service.dispose()
      release(); await old; await after
      assert.equal(requests, 2)
      assert.equal(store.$items.get()[0].updated_at, 2)
    } finally { detach(); service.dispose(); next?.dispose(); store.dispose(); globalThis.window = previous }
  }
})

test('committed reconciliation survives retirement after its read is scheduled', async () => {
  const previous = globalThis.window
  const win = globalThis.window = new EventTarget()
  const env = { window: win, setInterval: () => 1, clearInterval: () => {} }
  const service = createCanonicalStore(env)
  win.__sessionPanel = { projection: service }
  let requests = 0
  const store = createStore({ rest: async () => {
    requests++
    return { items: [{ session_id: 'S', updated_at: requests }], asks: [], asks_ok: true, asks_configured: true }
  } })
  const detach = linkCanonicalStore(store, env)
  try {
    const after = reconcileCanonicalInbox(store.refreshCommitted, { window: win })
    queueMicrotask(() => queueMicrotask(() => {
      delete win.__sessionPanel
      win.dispatchEvent(new Event('hermes:canonical-store-changed'))
      service.dispose()
    }))
    await after
    assert.equal(requests, 1, 'a skipped canonical read must fall back to committed ingestion')
    assert.equal(store.$items.get()[0].updated_at, 1)
  } finally { detach(); service.dispose(); store.dispose(); globalThis.window = previous }
})

test('post-write invalidation waits for pre-write ingestion and coalesces trailing reads', async () => {
  const service = createCanonicalStore({ setInterval: () => 1, clearInterval: () => {} })
  let reads = 0, reductions = 0
  const releases = []
  service.attach({ id: 'inbox', state: {}, interval: 1, refresh: async () => {
    reads++
    await new Promise(resolve => releases.push(resolve))
    reductions++
  } })
  const old = service.read('inbox')
  await tick()
  const first = service.invalidate('inbox'), second = service.invalidate('inbox')
  assert.equal(first, second)
  releases.shift()(); await old; await tick()
  assert.equal(reads, 2)
  assert.equal(reductions, 1)
  releases.shift()(); await first
  assert.equal(reductions, 2)
  service.dispose()
  assert.equal(await service.read('inbox'), false)
})

test('canonical global reconciliation cannot join a direct pre-write Inbox read', async () => {
  const previous = globalThis.window
  globalThis.window = new EventTarget()
  const service = createCanonicalStore({ setInterval: () => 1, clearInterval: () => {} })
  let requests = 0, release
  const store = createStore({ rest: async () => {
    const pass = ++requests
    if (pass === 1) await new Promise(resolve => { release = resolve })
    return { items: [{ session_id: 'S', updated_at: pass }], asks: [], asks_ok: true, asks_configured: true }
  } })
  const detach = service.attach({ id: 'inbox', state: store, refresh: store.refresh, reconcile: store.refreshCommitted, interval: 60000 })
  try {
    const beforeWrite = store.refresh()
    const afterWrite = service.invalidate('inbox')
    await tick()
    assert.equal(requests, 1)
    release(); await beforeWrite; await afterWrite
    assert.equal(requests, 2)
    assert.equal(store.$items.get()[0].updated_at, 2)
  } finally { detach(); service.dispose(); store.dispose(); globalThis.window = previous }
})
