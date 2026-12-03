import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

// Minimal stateful React hook harness so we can test SessionFilterBoxes without jsdom.
let hookValues = []
let hookIdx = 0
let effectCleanups = []
let pendingEffects = []
let rerenderFn = null

const ReactStub = {
  useState(init) {
    const idx = hookIdx++
    if (!(idx in hookValues)) hookValues[idx] = typeof init === 'function' ? init() : init
    const set = (next) => {
      hookValues[idx] = typeof next === 'function' ? next(hookValues[idx]) : next
      rerenderFn?.()
    }
    return [hookValues[idx], set]
  },
  useEffect(fn, deps) {
    const idx = hookIdx++
    const prev = hookValues[idx]
    const changed = !prev || !deps || deps.length !== prev.deps.length || deps.some((d, i) => !Object.is(d, prev.deps[i]))
    if (changed) {
      hookValues[idx] = { deps }
      pendingEffects.push({ idx, fn })
    }
  },
}

globalThis.__filterTestReact = ReactStub
globalThis.__filterTestSessions = []
globalThis.__filterTestHost = {
  state: {
    focusedSessionId: { get: () => null },
    focusedStoredSessionId: { get: () => null },
    focusedSessionOwner: { get: () => null },
    connectionId: { get: () => 'hub' },
    profile: { get: () => 'default' },
  },
  request: async () => ({}),
}

const storage = new Map()
globalThis.localStorage = {
  getItem: k => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: k => storage.delete(k),
  clear: () => storage.clear(),
}
globalThis.document = { hidden: false, getElementById: () => ({ remove() {} }), addEventListener() {}, removeEventListener() {} }
globalThis.window = {}

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') {
    return {
      url: 'data:text/javascript,' + encodeURIComponent(\`
        export const COMPOSER_AREAS = { top: 'composer.top' }
        export const SESSIONS_TAB_STRIP_AREA = 'sessions.tabStrip'
        export const SESSION_FILTER_AREA = 'sessions.filter'
        export const host = globalThis.__filterTestHost
        export const useValue = a => a?.get?.()
        export const useSidebarSessions = () => globalThis.__filterTestSessions
        export const CardCountSquare = ({ category, count }) => ({ type: 'CardCountSquare', props: { category, count } })
        export const sessionHasOpenCards = s => (
          (s?.kanban_active ?? 0) > 0 || (s?.kanban_blocked ?? 0) > 0 ||
          (s?.kanban_held ?? 0) > 0 || (s?.kanban_parked ?? 0) > 0 ||
          (s?.kanban_stalled ?? 0) > 0 || (s?.needs_you?.length ?? 0) > 0
        )
        export const executionIdentityKey = id => id?.kind && id?.id ? id.kind + ':' + id.id : null
        export const selectExecutionObservation = (vals, id) => vals.find(v => v?.identity?.id === id?.id) || null
      \`),
      shortCircuit: true,
    }
  }
  if (spec === 'react') {
    return {
      url: 'data:text/javascript,' + encodeURIComponent(\`
        export const useState = (...a) => globalThis.__filterTestReact.useState(...a)
        export const useEffect = (...a) => globalThis.__filterTestReact.useEffect(...a)
      \`),
      shortCircuit: true,
    }
  }
  if (spec === 'react/jsx-runtime') {
    return {
      url: 'data:text/javascript,export const jsx=(type,props)=>({type,props});export const jsxs=jsx',
      shortCircuit: true,
    }
  }
  return next(spec, ctx)
}
`))

const {
  default: plugin,
  SessionFilterBoxes,
  sessionFilterCounts,
  aggregateFilterCounts,
  sessionMatchesFilter,
} = await import('../plugin.js')

function mountFilterBoxes(ctx) {
  hookValues = []
  effectCleanups = []
  let tree = null
  const render = () => {
    hookIdx = 0
    pendingEffects = []
    tree = SessionFilterBoxes({ ctx })
    for (const { idx, fn } of pendingEffects) {
      if (typeof effectCleanups[idx] === 'function') effectCleanups[idx]()
      effectCleanups[idx] = fn()
    }
  }
  rerenderFn = render
  render()
  const buttons = () => {
    const out = []
    const walk = (node) => {
      if (!node || typeof node !== 'object') return
      if (Array.isArray(node)) { node.forEach(walk); return }
      if (node.type === 'button') out.push(node)
      walk(node.props?.children)
    }
    walk(tree)
    return out
  }
  return {
    get tree() { return tree },
    buttons,
    byStatus: key => buttons().find(b => b.props['data-status'] === key),
    allButton: () => buttons().find(b => b.props['data-status-all'] === '1'),
    click: btn => btn.props.onClick({ stopPropagation() {} }),
    rerender: render,
    unmount: () => {
      for (const cleanup of effectCleanups) if (typeof cleanup === 'function') cleanup()
      rerenderFn = null
    },
  }
}

beforeEach(() => {
  storage.clear()
  globalThis.__filterTestSessions = []
})

test('sessionFilterCounts mirrors Desktop card categories', () => {
  const now = 1_700_000_000
  const s = {
    id: 's1',
    kanban_observed_at: now - 30,
    needs_you: ['t_1', 't_2'],
    kanban_active: 5,
    kanban_parked: 2,
    kanban_held: 1,
    kanban_stalled: 1,
    kanban_attention: 1,
    kanban_unseen: 2,
    kanban_external_cards: [{ task_id: 't_dep', eta: { wait_kind: 'deploy' } }],
    execution_observations: [
      { identity: { kind: 'card', id: 't_q' }, state: 'queued' },
      { identity: { kind: 'card', id: 't_quiet' }, state: 'running', last_activity: now - 8000 },
    ],
  }
  const counts = sessionFilterCounts(s, now)
  assert.equal(counts.red, 2)
  assert.equal(counts.pink, 1)
  assert.equal(counts.orange, 2) // 1 stalled + 1 quiet
  assert.equal(counts.green, 1) // 1 queued
  assert.equal(counts.amber, 1)
  assert.equal(counts.deploy, 1)
  assert.equal(counts.blue, 0) // live=2, queued=1, quiet=1 -> 0
  assert.equal(counts.grey, 0) // parked=2, stalled=1, parkedDeploy=1 -> 0
  assert.equal(counts.violet, 2)

  // Downed deploy watches (explicit down health or >2 intervals overdue) are excluded from deploy count
  const downed = sessionFilterCounts({
    id: 's_down',
    kanban_active: 3,
    kanban_parked: 3,
    kanban_external_cards: [
      { task_id: 't_ok', eta: { wait_kind: 'deploy' }, external: { health: 'ok', observed_at: now - 60, next_due_at: now + 60 } },
      { task_id: 't_down_health', eta: { wait_kind: 'deploy' }, external: { health: 'unreachable' } },
      { task_id: 't_stale', eta: { wait_kind: 'deploy' }, external: { health: 'ok', observed_at: now - 600, next_due_at: now - 400 } },
    ],
  }, now)
  assert.equal(downed.deploy, 1)
  assert.equal(downed.grey, 2)
})

test('aggregateFilterCounts and sessionMatchesFilter handle categories and no-cards', () => {
  const sessions = [
    { id: 's1', kanban_blocked: 1, kanban_active: 2 },
    { id: 's2', kanban_active: 1, kanban_parked: 1 },
    { id: 's3' },
    { id: 's4' },
  ]
  const { totals, noCardsCount } = aggregateFilterCounts(sessions)
  assert.equal(totals.red, 1)
  assert.equal(totals.blue, 2)
  assert.equal(totals.grey, 1)
  assert.equal(noCardsCount, 2)

  assert.equal(sessionMatchesFilter(sessions[2], [], false), true)
  assert.equal(sessionMatchesFilter(sessions[0], ['red'], false), true)
  assert.equal(sessionMatchesFilter(sessions[1], ['red'], false), false)
  assert.equal(sessionMatchesFilter(sessions[1], ['red', 'grey'], false), true)
  assert.equal(sessionMatchesFilter(sessions[2], [], true), true)
  assert.equal(sessionMatchesFilter(sessions[0], [], true), false)
  assert.equal(sessionMatchesFilter(sessions[0], ['red'], true), true)
  assert.equal(sessionMatchesFilter(sessions[2], ['red'], true), true)
  assert.equal(sessionMatchesFilter(sessions[1], ['red'], true), false)
})

test('SessionFilterBoxes multi-selects, registers sessions.filter, persists to localStorage, and clears', () => {
  const sidebar = [
    { id: 's1', kanban_blocked: 1, kanban_active: 1 },
    { id: 's2', kanban_active: 1, kanban_parked: 1 },
    { id: 's3' },
    { id: 's4' },
  ]
  globalThis.__filterTestSessions = sidebar
  let registered = []
  const ctx = {
    register: (c) => {
      registered.push(c)
      return () => { registered = registered.filter(x => x !== c) }
    },
  }
  const shown = () => sidebar.filter(s => registered.every(c => c.data.match(s))).map(s => s.id)
  const view = mountFilterBoxes(ctx)

  assert.equal(registered.length, 0)
  assert.equal(view.allButton().props['aria-pressed'], true)
  assert.ok(view.byStatus('red'))
  assert.ok(view.byStatus('blue'))
  assert.ok(view.byStatus('grey'))
  assert.ok(view.byStatus('nocards'))

  // Select red
  view.click(view.byStatus('red'))
  assert.equal(registered.length, 1)
  assert.equal(registered[0].area, 'sessions.filter')
  assert.equal(view.byStatus('red').props['aria-pressed'], true)
  assert.equal(view.byStatus('blue').props['data-dimmed'], '1')
  assert.deepEqual(shown(), ['s1'])

  // Multi-select grey
  view.click(view.byStatus('grey'))
  assert.equal(registered.length, 1, 're-registered, never stacked')
  assert.deepEqual(shown(), ['s1', 's2'])

  // Also toggle nocards
  view.click(view.byStatus('nocards'))
  assert.deepEqual(shown(), ['s1', 's2', 's3', 's4'])
  assert.deepEqual(JSON.parse(storage.get('hermes.sessionTasks.statusFilter')), ['red', 'grey'])
  assert.equal(storage.get('hermes.sessionTasks.noCardsFilter'), '1')

  // Host onClear resets everything
  registered[0].data.onClear()
  assert.equal(registered.length, 0)
  assert.equal(view.allButton().props['aria-pressed'], true)
  assert.equal(storage.get('hermes.sessionTasks.noCardsFilter'), undefined)

  // Select red again then click [all]
  view.click(view.byStatus('red'))
  assert.equal(registered.length, 1)
  view.click(view.allButton())
  assert.equal(registered.length, 0)

  view.unmount()
})

test('plugin.register registers sessions.tabStrip contribution and cleans up on dispose', () => {
  const registered = []
  let disposed = 0
  const stop = plugin.register({
    register: (c) => {
      registered.push(c)
      return () => { disposed++ }
    },
    registerArchiveGuard: () => {},
  })
  assert.equal(registered.length, 1)
  assert.equal(registered[0].area, 'sessions.tabStrip')
  assert.equal(registered[0].id, 'session-status-filters')
  stop()
  assert.equal(disposed, 1)
})
