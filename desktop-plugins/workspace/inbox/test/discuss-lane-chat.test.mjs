import assert from 'node:assert/strict'
import { register } from 'node:module'
import { test } from 'node:test'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x=n }, listen: () => () => {} } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes"; export const PANES_AREA = "panes"; export const PALETTE_AREA = "palette";' +
    'export const KEYBINDS_AREA = "keybinds"; export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const useValue = a => a?.get ? a.get() : a;'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=()=>{};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=jsx;', shortCircuit: true }
  return next(spec, ctx)
}`))
const { createStore, AttentionCardDetail, LaneDeckRightPane } = await import('../view.js')
const { host } = await import('@hermes/plugin-sdk')

function fixture({ binding = 'standing', rows = [], error = false } = {}) {
  const calls = [], opened = [], drafts = [], errors = []
  host.openSession = async (...args) => opened.push(args)
  host.composer = { setDraft: async (...args) => { drafts.push(args); return true }, focus() {} }
  host.notifyError = (...args) => errors.push(args)
  const store = createStore({
    storage: { get: (_k, d) => d, set() {} }, onDispose() {},
    api: async opts => { calls.push(opts); return { sessions: rows } },
    rest: async (path, opts) => {
      calls.push({ path, ...opts })
      if (error) throw new Error('offline')
      if (!binding) throw new Error('lane has no canonical session binding')
      return { session_id: binding, created: false }
    }
  })
  store.$loopsData.set({ loops: [{ lane: 'example', title: 'Example', repo_path: '/code/example', session_id: binding }] })
  return { store, calls, opened, drafts, errors }
}

const entry = { uid: 'ask:a1', kind: 'ask', card_id: 't_example', ask_id: 'a1',
  title: 'Choose implementation', question: 'Small or large?', lane: 'example',
  session_id: 'card_sess_t_example', workerSessionId: 'card_sess_t_example', raw: { lane: 'example' } }

test('discussion ignores owner lookalikes and drafts only in CP-bound lane chat without dispatch', async () => {
  const f = fixture()
  assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'lookalike-owner' }), true)
  assert.equal(f.opened[0][0], 'standing')
  assert.equal(f.drafts[0][0], 'standing')
  assert.match(f.drafts[0][1], /t_example.*lane example/)
  assert.match(f.drafts[0][1], /Ask: a1/)
  assert.match(f.drafts[0][1], /Small or large\?/)
  assert.match(f.drafts[0][1], /Do not release or dispatch/)
  assert.deepEqual(f.calls.map(c => c.path), ['/lanes/example/ensure-session'])
  assert.deepEqual(f.calls[0].body, {})
})

test('canonical binding wins regardless of title, cwd, activity, source or list presence', async () => {
  const lookalikes = [
    { id: 'newer', title: 'repopt: Example', cwd: '/code/example', source: 'desktop', last_active: 9999999999 },
    { id: 'continuation', title: 'repopt: Example (Cont.)', source: 'desktop' },
    { id: 'project_inbox_example', title: 'Example background tasks', source: 'desktop' }
  ]
  for (const row of [null, { id: 'standing', title: 'Renamed elsewhere', cwd: '/other', source: 'local', archived: true }]) {
    const f = fixture({ rows: row ? [row, ...lookalikes] : lookalikes })
    const lanes = await f.store.fetchLaneSessions()
    assert.equal(lanes.example.primarySessionId, 'standing')
    assert.deepEqual(lanes.example.threads.map(t => t.id), ['standing'])
    assert.equal(await f.store.discussInLaneChat(entry), true)
    assert.equal(f.opened[0][0], 'standing')
  }
})

test('missing/null lane bindings never adopt title/cwd matches', async () => {
  for (const binding of [null, '']) {
    const f = fixture({ binding, rows: [{ id: 'lookalike', title: 'repopt: Example', cwd: '/code/example', source: 'desktop' }] })
    const lanes = await f.store.fetchLaneSessions()
    assert.equal(lanes.example.primarySessionId, '')
    assert.deepEqual(lanes.example.threads, [])
    assert.equal(await f.store.discussInLaneChat(entry), false)
    assert.equal(f.opened.length, 0)
    assert.equal(f.drafts.length, 0)
    assert.equal(f.errors.length, 1)
  }
})

test('discussion resolves a fresh binding instead of a stale cached primary', async () => {
  const f = fixture({ binding: 'rebound' })
  f.store.$laneSessionsByLane.set({ example: { primarySessionId: 'stale', threads: [] } })
  assert.equal(await f.store.discussInLaneChat(entry), true)
  assert.equal(f.opened[0][0], 'rebound')
})

test('lane clicks ignore cached binding, read current CP binding and fail visibly after a clear', async () => {
  const f = fixture({ binding: 'rebound' })
  f.store.$laneSessionsByLane.set({ example: { primarySessionId: 'stale', threads: [] } })
  f.store.selectSidebarLane('example')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.opened[0][0], 'rebound')
  assert.deepEqual(f.calls.find(c => c.path === '/lanes/example/ensure-session').body, {})
  const cleared = fixture({ binding: null })
  cleared.store.$laneSessionsByLane.set({ example: { primarySessionId: 'stale', threads: [] } })
  cleared.store.selectSidebarLane('example')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(cleared.opened.length, 0)
  assert.equal(cleared.errors.length, 1)
  assert.equal(cleared.store.$laneSessionsByLane.get().example.primarySessionId, '')
})

test('lane clicks switch session pane synchronously before ensure-session resolves and revalidate in background', async () => {
  const opened = [], errors = []
  let resolveEnsure
  host.openSession = async (...args) => opened.push(args)
  host.notifyError = (...args) => errors.push(args)
  const store = createStore({
    storage: { get: (_k, d) => d, set() {} }, onDispose() {},
    api: async () => ({ sessions: [] }),
    rest: async (path, opts) => {
      if (path === '/lanes/example/ensure-session' && opts.method === 'POST') {
        return new Promise(resolve => { resolveEnsure = resolve })
      }
      return {}
    }
  })
  store.$loopsData.set({ loops: [{ lane: 'example', title: 'Example', repo_path: '/code/example', session_id: 'standing' }] })
  store.$laneSessionsByLane.set({
    example: { primarySessionId: 'standing', primaryTitle: 'Example', threads: [{ id: 'standing', title: 'Example', isRepoptPrimary: true, unread: true, running: true }] }
  })

  // Click opens immediately (before ensure-session resolves) and preserves cached metadata while pending
  store.selectSidebarLane('example')
  assert.equal(opened.length, 1, 'opens cached canonical lane session synchronously on click')
  assert.equal(opened[0][0], 'standing')
  assert.deepEqual(opened[0][1], { profile: 'default' }, 'passes explicit default profile so Desktop stamps owner hint and paints cached transcript synchronously')
  assert.equal(store.$laneSessionsByLane.get().example.primarySessionId, 'standing', 'does not wipe cached binding while revalidating')

  // Background revalidation confirming the same binding does not re-open or clobber unread/running metadata
  resolveEnsure({ session_id: 'standing', created: false })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(opened.length, 1, 'does not redundantly re-open when CP confirms the same binding')
  assert.equal(store.$laneSessionsByLane.get().example.threads[0].unread, true)
  assert.equal(errors.length, 0)
})

test('background revalidation switches on explicit rebind, clears on error, and ignores superseded lane clicks', async () => {
  const opened = [], errors = []
  const pending = new Map()
  host.openSession = async (...args) => opened.push(args)
  host.notifyError = (...args) => errors.push(args)
  const store = createStore({
    storage: { get: (_k, d) => d, set() {} }, onDispose() {},
    api: async () => ({ sessions: [] }),
    rest: async (path) => new Promise((resolve, reject) => {
      if (!pending.has(path)) pending.set(path, [])
      pending.get(path).push({ resolve, reject })
    })
  })
  store.$loopsData.set({
    loops: [
      { lane: 'alpha', title: 'Alpha', repo_path: '/code/alpha', session_id: 'alpha-old' },
      { lane: 'beta', title: 'Beta', repo_path: '/code/beta', session_id: 'beta-cur' }
    ]
  })

  // Before $laneSessionsByLane hydrates, matchLaneForSessionId still recognizes canonical $loopsData bindings
  assert.equal(store.matchLaneForSessionId('alpha-old'), 'alpha')

  // Explicit rebind while still selected: opens cached immediately, then switches to rebound binding
  store.selectSidebarLane('alpha')
  assert.equal(opened[0][0], 'alpha-old')
  pending.get('/lanes/alpha/ensure-session').shift().resolve({ session_id: 'alpha-rebound', created: false })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(opened.length, 2)
  assert.equal(opened[1][0], 'alpha-rebound')
  assert.equal(store.$laneSessionsByLane.get().alpha.primarySessionId, 'alpha-rebound')
  assert.equal(store.matchLaneForSessionId('alpha-old'), '', 'old session_id no longer matches after rebind')
  assert.equal(store.matchLaneForSessionId('alpha-rebound'), 'alpha')

  // Subsequent click on alpha synchronously opens alpha-rebound (not stale alpha-old from $loopsData)
  store.selectSidebarLane('alpha')
  assert.equal(opened[opened.length - 1][0], 'alpha-rebound', 'subsequent click uses rebound session_id synchronously')

  // Rapid switch alpha -> beta: late failure on alpha clears alpha cache without error toast or hijacking beta
  store.selectSidebarLane('beta')
  assert.equal(opened[opened.length - 1][0], 'beta-cur')
  pending.get('/lanes/alpha/ensure-session').shift().reject(new Error('cleared'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(store.$laneSessionsByLane.get().alpha.primarySessionId, '', 'clears stale cache when background revalidation fails')
  assert.equal(store.matchLaneForSessionId('alpha-rebound'), '', 'cleared lane no longer matches old session_id')
  assert.equal(errors.length, 0, 'superseded lane failure does not pop an error over the newly selected lane')

  // Clicking cleared alpha again does NOT optimistically re-open any stale session
  const openCountBeforeClearedClick = opened.length
  store.selectSidebarLane('alpha')
  assert.equal(opened.length, openCountBeforeClearedClick, 'cleared lane does not optimistically open stale session')

  // Overlapping ensure-session on same lane (double-click): newer request succeeds, older request rejects late
  store.selectSidebarLane('alpha')
  const [olderReq, newerReq] = pending.get('/lanes/alpha/ensure-session').splice(0, 2)
  newerReq.resolve({ session_id: 'alpha-fresh', created: false })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(opened[opened.length - 1][0], 'alpha-fresh')
  assert.equal(store.$laneSessionsByLane.get().alpha.primarySessionId, 'alpha-fresh')
  olderReq.reject(new Error('stale failure'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(store.$laneSessionsByLane.get().alpha.primarySessionId, 'alpha-fresh', 'late rejection from older request does not wipe newer valid binding')
  assert.equal(errors.length, 0, 'late rejection from older request does not pop spurious error toast')

  // Active lane failure still clears cache and notifies error
  store.selectSidebarLane('beta')
  const betaReqs = pending.get('/lanes/beta/ensure-session')
  betaReqs[betaReqs.length - 1].reject(new Error('cleared'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(store.$laneSessionsByLane.get().beta.primarySessionId, '')
  assert.equal(errors.length, 1)
})

test('Back to Human Chat resolves current binding and refuses cleared/offline lanes', async () => {
  for (const options of [{ binding: 'rebound' }, { binding: null }, { error: true }]) {
    const f = fixture(options)
    f.store.$roleLogInspector.set({ lane: 'example' })
    f.store.$laneSessionsByLane.set({ example: { primarySessionId: 'stale', threads: [] } })
    await f.store.returnFromRoleLogToChat()
    if (options.binding) {
      assert.equal(f.opened[0][0], 'rebound')
    } else {
      assert.deepEqual(f.opened, [])
      assert.equal(f.errors.length, 1)
      assert.equal(f.store.$laneSessionsByLane.get().example.primarySessionId, '')
    }
    assert.deepEqual(f.calls.map(c => c.path), ['/lanes/example/ensure-session'])
  }
})

test('unacknowledged draft fails visibly and focus targets addressed canonical session', async () => {
  const f = fixture()
  const focused = []
  host.composer.setDraft = async () => false
  host.composer.focus = sid => focused.push(sid)
  assert.equal(await f.store.discussInLaneChat(entry), false)
  assert.equal(f.errors.length, 1)
  assert.deepEqual(focused, [])
  host.composer.setDraft = async () => true
  assert.equal(await f.store.discussInLaneChat(entry), true)
  assert.deepEqual(focused, ['standing'])
})

test('missing lane, offline CP and absent composer fail visibly without dispatch', async () => {
  const f = fixture({ error: true })
  assert.equal(await f.store.discussInLaneChat(entry), false)
  assert.equal(f.drafts.length, 0)
  assert.equal(f.errors.length, 1)
  assert.equal(await f.store.discussInLaneChat({ card_id: 'unknown' }), false)
  host.composer = null
  assert.equal(await f.store.discussInLaneChat(entry), false)
  assert.equal(f.opened.length, 0)
})

function render(node) {
  if (!node || typeof node !== 'object') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  return { ...node, props: { ...node.props, children: render(node.props?.children) } }
}
function all(node, action, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) { node.forEach(n => all(n, action, out)); return out }
  if (node.props?.['data-action'] === action) out.push(node)
  all(node.props?.children, action, out)
  return out
}

test('Attention inspector and Waiting on You expose the lane discussion action', () => {
  const f = fixture()
  const clicked = []
  f.store.discussInLaneChat = e => clicked.push(e)
  const detail = render(AttentionCardDetail({ store: f.store, entry: { ...entry, choices: [] } }))
  const detailButton = all(detail, 'discuss-in-lane-chat')[0]
  assert.ok(detailButton)
  detailButton.props.onClick()
  assert.equal(clicked[0].card_id, 't_example')
  f.store.$selectedLoopLane.set('example')
  f.store.$attention.set([entry])
  f.store.$laneDeckAutoHidden.set(false)
  f.store.$loopViewByLane.set({ example: { waiting_on_you: [], active: [] } })
  const pane = render(LaneDeckRightPane({ store: f.store }))
  const button = all(pane, 'lane-waiting-discuss')[0]
  assert.ok(button)
  button.props.onClick()
  assert.equal(clicked[1].card_id, 't_example')
})
