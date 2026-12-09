// node --test: Live Chrome Desktop pane registration, coordinate/key helpers, auto-reveal, and unmount cleanup.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const PANES_AREA = "panes";' +
    'export const STATUSBAR_AREAS = { right: "statusbar.right" };' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const useState = v => [v, () => {}];' +
    'export const useRef = v => ({ current: v });' +
    'export const useEffect = (fn, deps) => { globalThis.__onUseEffect?.(fn, deps) };' +
    'export const jsx = (type, props, key) => ({ type, props, key });' +
    'export const jsxs = (type, props, key) => ({ type, props, key });'), shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../plugin.js')
const host = globalThis.__host
const tick = () => new Promise(r => setTimeout(r, 15))

function render(node) {
  if (node == null || node === false || typeof node === 'string' || typeof node === 'number') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  const kids = node.props && node.props.children
  return { type: node.type, props: { ...node.props, children: Array.isArray(kids) ? kids.map(render) : render(kids) } }
}

function all(tree, pred, out = []) {
  if (tree == null || typeof tree !== 'object') return out
  if (Array.isArray(tree)) { for (const t of tree) all(t, pred, out); return out }
  if (pred(tree)) out.push(tree)
  all(tree.props && tree.props.children, pred, out)
  return out
}

test('pure helpers: mapPointerCoords, keyModifiers, classifyKeyEvent, isLiveAvailable', () => {
  assert.deepEqual(
    m.mapPointerCoords(250, 150, { left: 50, top: 50, width: 400, height: 200 }, 1280, 800),
    { x: 640, y: 400 }
  )
  // Clamps out-of-bounds pointer coordinates to [0, frame]
  assert.deepEqual(
    m.mapPointerCoords(-10, 999, { left: 0, top: 0, width: 100, height: 100 }, 1000, 500),
    { x: 0, y: 500 }
  )
  assert.equal(m.keyModifiers({ altKey: true, ctrlKey: true, metaKey: false, shiftKey: true }), 1 | 2 | 8)
  assert.deepEqual(m.classifyKeyEvent({ key: 'a', code: 'KeyA' }), { kind: 'text', text: 'a' })
  assert.deepEqual(m.classifyKeyEvent({ key: 'Enter', code: 'Enter' }), {
    kind: 'key', key: 'Enter', code: 'Enter', modifiers: 0
  })
  assert.deepEqual(m.classifyKeyEvent({ key: 'c', code: 'KeyC', metaKey: true }), {
    kind: 'key', key: 'c', code: 'KeyC', modifiers: 4
  })
  assert.equal(m.classifyKeyEvent({ key: 'Shift', code: 'ShiftLeft' }), null)
  assert.equal(m.isLiveAvailable({ available: false, live_available: false }, { live_available: true }), true)
  assert.equal(m.isLiveAvailable({ available: false }, { available: false }), false)
})

test('register: registers Live Chrome pane with placement main and no dock.enforce', () => {
  const registered = []
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  m.default.register({
    rest: async () => ({}),
    setInterval() {},
    register: item => registered.push(item),
    onDispose() {}
  })
  const pane = registered.find(r => r.id === 'live-chrome')
  assert.ok(pane, 'live-chrome pane registered')
  assert.equal(pane.area, m.PANES_AREA)
  assert.equal(pane.data.id, m.LIVE_PANE_ID)
  assert.equal(pane.data.placement, 'main')
  assert.equal(pane.data.defaultVisible, false)
  assert.equal(pane.data.dock?.enforce, undefined)
})

test('auto-reveal: new reveal.seq on active remote gateway switches Live Chrome target and calls revealPane', async () => {
  host.state.gateways = { get: () => [{ id: 'hub', kind: 'remote' }, { id: 'local', kind: 'local' }] }
  host.activeConnectionId = () => 'hub'
  const revealed = []
  host.undismissPane = id => revealed.push(['undismiss', id])
  host.revealPane = id => revealed.push(['reveal', id])

  let hubSeq = 1
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      if (path === '/status' && !opts.connectionId) {
        return {
          available: false,
          live_available: true,
          reveal: { seq: hubSeq, tab_id: `tab-${hubSeq}`, url: 'https://accounts.google.com/signin', ts: 100 }
        }
      }
      return { available: false, live_available: false }
    }
  })

  // First poll sees old ts=100 -> seeds seenRevealSeq without stealing focus
  await store.refreshActive()
  assert.equal(revealed.length, 0)

  // Next poll sees seq=2 -> auto-reveals Live Chrome pane on hub + tab-2
  hubSeq = 2
  await store.refreshActive()
  assert.deepEqual(revealed, [
    ['undismiss', m.LIVE_PANE_ID],
    ['reveal', m.LIVE_PANE_ID]
  ])
  assert.equal(store.$liveGateway.get(), 'hub')
  assert.equal(store.$liveTabId.get(), 'tab-2')
})

test('LiveChromePane: renders frame, tabs, pop-out on local, and calls POST /live/stop on unmount', async () => {
  host.state.gateways = { get: () => [{ id: 'hub', kind: 'remote' }, { id: 'local', kind: 'local' }] }
  host.activeConnectionId = () => 'local'
  const calls = []
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      calls.push({ path, method: opts.method || 'GET', connectionId: opts.connectionId })
      if (path.startsWith('/live/frame')) {
        return {
          available: true,
          seq: 1,
          image: 'data:image/jpeg;base64,AAAA',
          width: 1280,
          height: 800,
          url: 'https://example.com/',
          title: 'Example',
          tab_id: 't1',
          tabs: [{ id: 't1', title: 'Example', url: 'https://example.com/', active: true }]
        }
      }
      return { ok: true }
    }
  })
  store.$status.set({ available: true, can_show_hide: true, live_available: true, shown: false })
  store.$liveFrame.set({
    available: true,
    seq: 1,
    image: 'data:image/jpeg;base64,AAAA',
    width: 1280,
    height: 800,
    url: 'https://example.com/',
    title: 'Example',
    tab_id: 't1',
    tabs: [{ id: 't1', title: 'Example', url: 'https://example.com/', active: true }]
  })

  const effects = []
  globalThis.__onUseEffect = (fn, deps) => effects.push({ fn, deps })
  const tree = render(m.LiveChromePane({ ctx: {}, store }))
  globalThis.__onUseEffect = null

  assert.equal(all(tree, n => n.props?.['data-slot'] === 'live-chrome-frame').length, 1)
  assert.equal(all(tree, n => n.props?.['data-slot'] === 'live-chrome-tab').length, 1)
  assert.equal(all(tree, n => n.props?.['data-action'] === 'pop-out').length, 1)

  // Verify Cmd+V / Ctrl+V does NOT call preventDefault or send a key event, allowing native onPaste
  const viewport = all(tree, n => n.props?.['data-slot'] === 'live-chrome-viewport')[0]
  assert.ok(viewport, 'viewport rendered')
  let prevented = false
  viewport.props.onKeyDown({ key: 'v', code: 'KeyV', metaKey: true, preventDefault: () => { prevented = true }, stopPropagation() {} })
  assert.equal(prevented, false, 'Cmd+V must not preventDefault so onPaste fires')
  viewport.props.onKeyDown({ key: 'V', code: 'KeyV', ctrlKey: true, preventDefault: () => { prevented = true }, stopPropagation() {} })
  assert.equal(prevented, false, 'Ctrl+V must not preventDefault so onPaste fires')
  assert.equal(calls.filter(c => c.path === '/live/input').length, 0)

  let pastePrevented = false
  viewport.props.onPaste({ clipboardData: { getData: () => 'pasted-secret' }, preventDefault: () => { pastePrevented = true } })
  assert.equal(pastePrevented, true)
  assert.equal(calls.filter(c => c.path === '/live/input').length, 1)

  const cleanupsByDeps = effects.map(e => ({ deps: e.deps, cleanup: e.fn() }))
  await tick()
  assert.ok(calls.some(c => c.path.startsWith('/live/frame')), 'started frame polling')

  // Cleaning up the polling effect (deps length 3: [effectiveGw, selectedTabId, retryTick]) must NOT call POST /live/stop
  const pollEntry = cleanupsByDeps.find(e => Array.isArray(e.deps) && e.deps.length === 3)
  assert.ok(pollEntry && typeof pollEntry.cleanup === 'function')
  pollEntry.cleanup()
  await tick()
  assert.equal(calls.filter(c => c.path === '/live/stop').length, 0, 'tab switch / retry cleanup must not stop screencast')

  // Cleaning up the gateway/unmount effect (deps length 1: [effectiveGw]) DOES call POST /live/stop
  const stopEntry = cleanupsByDeps.find(e => Array.isArray(e.deps) && e.deps.length === 1)
  assert.ok(stopEntry && typeof stopEntry.cleanup === 'function')
  stopEntry.cleanup()
  await tick()
  assert.ok(calls.some(c => c.path === '/live/stop' && c.method === 'POST'), 'POST /live/stop sent on unmount / gateway switch')
})
