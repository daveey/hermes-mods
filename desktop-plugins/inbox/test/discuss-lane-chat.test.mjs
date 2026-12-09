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
const { createStore, AttentionCardDetail, LaneDeckRightPane } = await import('../plugin.js')
const { host } = await import('@hermes/plugin-sdk')

function fixture({ owner = null, ensure = 'standing', ensureRow = null, error = false } = {}) {
  const calls = [], opened = [], drafts = [], errors = []
  host.openSession = async (...args) => opened.push(args)
  host.composer = { setDraft: async (...args) => { drafts.push(args); return true }, focus() {} }
  host.notifyError = (...args) => errors.push(args)
  const store = createStore({
    storage: { get: (_k, d) => d, set() {} }, onDispose() {},
    api: async opts => {
      calls.push(opts)
      if (error) throw new Error('offline')
      return { session: opts.path?.endsWith(`/${ensure}`)
        ? (ensureRow || { id: ensure, title: 'repopt: Example', source: 'desktop', cwd: '/code/example' })
        : owner }
    },
    rest: async (path, opts) => {
      calls.push({ path, ...opts })
      return { session_id: ensure, title: 'repopt: Example' }
    }
  })
  store.$loopsData.set({ loops: [{ lane: 'example', title: 'Example', repo_path: '/code/example' }] })
  return { store, calls, opened, drafts, errors }
}

const entry = { uid: 'ask:a1', kind: 'ask', card_id: 't_example', ask_id: 'a1',
  title: 'Choose implementation', question: 'Small or large?', lane: 'example',
  session_id: 'card_sess_t_example', workerSessionId: 'card_sess_t_example', raw: { lane: 'example' } }

test('discussion uses verified owning repopt Desktop chat and prefills context without dispatch', async () => {
  const f = fixture({ owner: { id: 'owner', title: 'repopt: Example', source: 'desktop', cwd: '/code/example' } })
  assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'owner' }), true)
  assert.equal(f.opened[0][0], 'owner')
  assert.equal(f.drafts[0][0], 'owner')
  assert.match(f.drafts[0][1], /t_example.*lane example/)
  assert.match(f.drafts[0][1], /Ask: a1/)
  assert.match(f.drafts[0][1], /Small or large\?/)
  assert.match(f.drafts[0][1], /Do not release or dispatch/)
  assert.equal(f.calls.filter(c => c.method === 'POST').length, 0)
})

for (const suffix of [' (Cont.)', ' (Cont. 3)', ' (cOnT. 12)']) {
  test(`discussion does not reuse retired title suffix ${suffix}`, async () => {
    const f = fixture({ owner: { id: 'owner', title: 'repopt: Example' + suffix, source: 'desktop' } })
    assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'owner' }), true)
    assert.equal(f.opened[0][0], 'standing')
    assert.equal(f.calls.some(c => c.path === '/lanes/example/ensure-session'), true)
  })
  test(`lane deck does not classify retired title-only suffix ${suffix}`, async () => {
    const f = fixture()
    f.store.$loopsData.set({ loops: [{ lane: 'example', title: 'Example' }] })
    // No cwd: classification must use the title, not a repository fallback.
    const row = { id: 'rotated', title: 'repopt: Example' + suffix, source: 'desktop' }
    // The core API is injected through the existing window boundary.
    globalThis.window = { hermesDesktop: { api: async () => ({ sessions: [row] }) } }
    try {
      const lanes = await f.store.fetchLaneSessions()
      assert.equal(lanes.example.primarySessionId, '')
      assert.deepEqual(lanes.example.threads, [])
    } finally { delete globalThis.window }
  })
}

test('lane deck chooses newest active primary regardless of list order and ignores archived', async () => {
  const rows = [
    { id: 'old', title: 'repopt: Example', last_active: 100 },
    { id: 'new', title: 'repopt: Example', last_activity_at: '2026-01-02T00:00:00Z' },
    { id: 'archived', title: 'repopt: Example', last_active: 9999999999, archived: true },
    { id: 'middle', title: 'repopt: Example', started_at: '2026-01-01T00:00:00Z' }
  ].map(r => ({ ...r, source: 'desktop' }))
  for (const sessions of [rows, [...rows].reverse()]) {
    const f = fixture()
    globalThis.window = { hermesDesktop: { api: async () => ({ sessions }) } }
    try {
      const lanes = await f.store.fetchLaneSessions()
      assert.equal(lanes.example.primarySessionId, 'new')
      assert.equal(lanes.example.threads.some(t => t.id === 'archived'), false)
    } finally { delete globalThis.window }
  }
})

test('lane deck preserves stable lane identity despite newer retired titles', async () => {
  const rows = [
    { id: 'parent', title: 'repopt: Example', last_active: 50, source: 'desktop' },
    { id: 'cont1', title: 'repopt: Example (Cont.)', last_active: 500, source: 'desktop' },
    { id: 'cont2', title: 'repopt: Example (Cont. 2)', last_active: 100, source: 'desktop' }
  ]
  for (const sessions of [rows, [...rows].reverse()]) {
    const f = fixture()
    globalThis.window = { hermesDesktop: { api: async () => ({ sessions }) } }
    try {
      const lanes = await f.store.fetchLaneSessions()
      assert.equal(lanes.example.primarySessionId, 'parent')
      assert.deepEqual(lanes.example.threads.map(t => t.id), ['parent'])
    } finally { delete globalThis.window }
  }
})

test('Cont in the middle is not a lane title', async () => {
  for (const title of ['repopt: Example (Cont.) notes', 'Example Cont discussion', 'repopt: Example Cont work']) {
    const f = fixture({ owner: { id: 'owner', title, source: 'desktop' } })
    assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'owner' }), true)
    assert.equal(f.opened[0][0], 'standing')
  }
})

test('synthetic worker owner resolves standing lane session, never opens card_sess', async () => {
  const f = fixture()
  assert.equal(await f.store.discussInLaneChat(entry), true)
  assert.equal(f.opened[0][0], 'standing')
  assert.equal(f.drafts[0][0], 'standing')
  assert.deepEqual(f.calls.map(c => c.path), ['/lanes/example/ensure-session', '/api/sessions/standing'])
})

test('discussion verifies ensured chat before opening or overwriting its draft', async () => {
  for (const row of [
    { id: 'standing', title: 'Fix a test', source: 'desktop', cwd: '/code/example' },
    { id: 'standing', title: 'repopt: Other', source: 'desktop', cwd: '/code/example' },
    { id: 'standing', title: 'repopt: Example', source: 'local' },
    { id: 'standing', title: 'repopt: Example', source: 'cron' }
  ]) {
    const f = fixture({ ensureRow: row })
    assert.equal(await f.store.discussInLaneChat(entry), false)
    assert.equal(f.opened.length, 0)
    assert.equal(f.drafts.length, 0)
    assert.equal(f.errors.length, 1)
  }
})

test('automated or CLI repopt lookalikes never receive discussion drafts', async () => {
  for (const row of [
    { id: 'owner', title: 'repopt: Example', source: 'cron' },
    { id: 'owner', title: 'repopt: Example', source: 'local', created_source: 'cli' },
    { id: 'owner', title: 'repopt: Example', source: 'desktop', automated: true }
  ]) {
    const f = fixture({ owner: row })
    assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'owner' }), true)
    assert.equal(f.opened[0][0], 'standing')
  }
})

test('peer-refreshed Desktop owner still receives the lane discussion', async () => {
  const f = fixture({ owner: { id: 'owner', title: 'repopt: Example', source: 'local', metadata: { created_source: 'desktop' } } })
  assert.equal(await f.store.discussInLaneChat({ ...entry, owning_session_id: 'owner' }), true)
  assert.equal(f.opened[0][0], 'owner')
  assert.equal(f.drafts[0][0], 'owner')
})

test('unacknowledged draft fails visibly and focus targets the addressed lane session', async () => {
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

test('missing lane, failed ensure and absent composer fail visibly without dispatch', async () => {
  const f = fixture({ ensure: '' })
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
