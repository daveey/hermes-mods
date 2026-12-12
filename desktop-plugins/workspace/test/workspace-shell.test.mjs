// The Workspace shell: ONE Desktop plugin, seven views, one gateway-event tap.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, existsSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { loadPlugin } from '../throughput/tests/sdk-mock.mjs'
import { readModuleGraph } from '../throughput/tests/module-graph.mjs'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const WS = resolve(ROOT, 'workspace')
const VIEWS = ['inbox', 'session-panel', 'runners', 'merge-queues', 'hub-status', 'vetter', 'throughput']

const fakeCtx = () => {
  const registered = [], taps = [], rest = []
  const store = new Map()
  const ctx = {
    registered, taps,
    register: c => { registered.push(c); return () => {} },
    registerMany: cs => { registered.push(...cs); return () => {} },
    onDispose: () => {},
    onEvent: (type, fn) => { const t = { type, fn, live: true }; taps.push(t); return () => { t.live = false } },
    setInterval: () => () => {}, setTimeout: () => () => {}, addEventListener: () => () => {},
    rest: async p => { rest.push(p); return {} },
    storage: { get: (k, d) => (store.has(k) ? store.get(k) : d), set: (k, v) => store.set(k, v), remove: k => store.delete(k) },
    os: {}, store
  }
  return ctx
}

test('the seven standalone Desktop plugins are retired; workspace is the only entrypoint', () => {
  for (const view of VIEWS) {
    assert.equal(existsSync(resolve(ROOT, view)), false, `desktop-plugins/${view} must not exist as a standalone plugin`)
    assert.equal(existsSync(resolve(WS, view, 'plugin.js')), false, `${view} must not keep its own plugin.js entrypoint`)
    assert.ok(existsSync(resolve(WS, view, 'view.js')), `${view}/view.js`)
  }
  const dirs = readdirSync(WS, { withFileTypes: true }).filter(d => d.isDirectory()).map(d => d.name)
  for (const view of VIEWS) assert.ok(dirs.includes(view))
})

test('workspace registers every view once and takes ONE gateway tap for all of them', async () => {
  const { registerViews } = await loadPlugin(resolve(WS, 'shared/register.js'))
  const seen = []
  const stub = name => ({ register: c => { seen.push(name); c.register({ id: 'panel' }); c.onEvent('a', () => {}); c.onEvent('*', () => {}) } })
  const ctx = fakeCtx()
  const { failed } = registerViews(ctx, VIEWS.map(v => [v, stub(v)]))
  assert.deepEqual(failed, [])
  assert.deepEqual(seen, VIEWS)
  const ids = ctx.registered.map(c => c.id)
  assert.deepEqual(ids, VIEWS.map(v => `${v}-panel`), 'contribution ids are namespaced per view')
  assert.equal(ctx.taps.length, 1, 'one shared gateway tap, not one per view')
})

test('a view that throws while registering does not stop the others', async () => {
  const { registerViews } = await loadPlugin(resolve(WS, 'shared/register.js'))
  const ok = []
  const orig = console.error; console.error = () => {}
  let result
  try {
    result = registerViews(fakeCtx(), [['a', { register() { throw new Error('boom') } }], ['b', { register() { ok.push('b') } }]])
  } finally { console.error = orig }
  assert.deepEqual(result.failed, ['a'])
  assert.deepEqual(ok, ['b'])
})

test('plugin.js is the single loader entry and its static graph fits the Desktop loader limits', async () => {
  const graph = await readModuleGraph(resolve(WS, 'plugin.js'))
  const files = [...graph.values()]
  assert.ok(files.length <= 128, `${files.length} modules (loader cap 128)`)
  assert.ok(files.reduce((n, m) => n + Buffer.byteLength(m.source), 0) <= 16 * 1024 * 1024)
  for (const view of VIEWS) assert.ok(files.some(m => m.file.endsWith(`/workspace/${view}/view.js`)), `${view} reachable from plugin.js`)
  const entry = (await import('node:fs')).readFileSync(resolve(WS, 'plugin.js'), 'utf8')
  assert.match(entry, /id: 'workspace'/)
})

test('event hub fans one tap out to exact-type and wildcard listeners, then releases it', async () => {
  const { createEventHub } = await loadPlugin(resolve(WS, 'shared/view-context.js'))
  const ctx = fakeCtx()
  const hub = createEventHub(ctx)
  const seen = []
  const off1 = hub.on('plugin.session-panel.aurora', e => seen.push(['exact', e.type]))
  const off2 = hub.on('*', e => seen.push(['all', e.type]))
  hub.on('other', () => seen.push(['never']))
  assert.equal(ctx.taps.length, 1)
  ctx.taps[0].fn({ type: 'plugin.session-panel.aurora' })
  assert.deepEqual(seen, [['exact', 'plugin.session-panel.aurora'], ['all', 'plugin.session-panel.aurora']])
  off1(); off2()
  assert.equal(ctx.taps[0].live, true, 'still held by the remaining listener')
})

test('a throwing listener cannot starve the other views', async () => {
  const { createEventHub } = await loadPlugin(resolve(WS, 'shared/view-context.js'))
  const ctx = fakeCtx()
  const hub = createEventHub(ctx)
  let ok = 0
  const orig = console.error; console.error = () => {}
  try {
    hub.on('x', () => { throw new Error('boom') })
    hub.on('x', () => { ok++ })
    ctx.taps[0].fn({ type: 'x' })
  } finally { console.error = orig }
  assert.equal(ok, 1)
})

test('last listener leaving releases the shared tap', async () => {
  const { createEventHub } = await loadPlugin(resolve(WS, 'shared/view-context.js'))
  const ctx = fakeCtx()
  const hub = createEventHub(ctx)
  const off = hub.on('x', () => {})
  off()
  assert.equal(ctx.taps[0].live, false)
  assert.equal(hub.size(), 0)
})

test('view rest keeps each view on its own backend namespace and the host routing', async () => {
  const { viewRest } = await loadPlugin(resolve(WS, 'shared/view-context.js'))
  const calls = []
  const bridge = () => async req => { calls.push(req); return {} }
  await viewRest('inbox', bridge)('/lanes/x/pause', { method: 'POST', body: { a: 1 }, timeoutMs: 5 })
  await viewRest('runners', bridge)('v1/fleet?profile=default', { connectionId: 'hub' })
  await viewRest('vetter', bridge)('/x', { profile: 'p' })
  await viewRest('vetter', bridge)('/y', { profile: null })
  assert.equal(calls[0].path, '/api/plugins/inbox/lanes/x/pause')
  assert.equal(calls[0].method, 'POST')
  assert.equal(calls[1].path, '/api/plugins/runners/v1/fleet?profile=default')
  assert.equal(calls[1].connectionId, 'hub')
  assert.equal(calls[2].profile, 'p'); assert.equal(calls[2].priority, 'foreground')
  assert.equal('profile' in calls[3], false); assert.equal(calls[3].priority, undefined)
  await assert.rejects(() => viewRest('inbox', bridge)('/../x'), /traversal/)
  await assert.rejects(() => viewRest('inbox', () => null)('/x'), /bridge unavailable/)
})

test('view storage namespaces keys per view and reads the pre-merge key', async () => {
  const { viewStorage } = await loadPlugin(resolve(WS, 'shared/view-context.js'))
  const data = new Map()
  const host = { get: (k, d) => (data.has(k) ? data.get(k) : d), set: (k, v) => data.set(k, v), remove: k => data.delete(k) }
  const legacy = { getItem: k => (k === 'hermes.plugin.inbox.lanesOpen' ? 'false' : null) }
  const inbox = viewStorage('inbox', host, () => legacy)
  const vetter = viewStorage('vetter', host, () => legacy)
  assert.equal(inbox.get('lanesOpen', true), false, 'saved standalone-plugin state survives the merge')
  inbox.set('lanesOpen', true)
  assert.equal(inbox.get('lanesOpen', false), true)
  assert.equal(vetter.get('lanesOpen', 'd'), 'd', 'views do not share keys')
  inbox.remove('lanesOpen')
  assert.equal(inbox.get('lanesOpen', true), false, 'falls back to the legacy value after removal')
})
