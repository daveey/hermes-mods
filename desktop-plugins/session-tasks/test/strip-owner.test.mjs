import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,export const COMPOSER_AREAS={top:"composer.top"};export const host=globalThis.stripHost;export const useValue=a=>a?.get()', shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const jsx=(type,props)=>({type,props});export const jsxs=jsx', shortCircuit: true }
  return next(spec, ctx)
}`))

const atom = value => ({ value, get() { return this.value } })
globalThis.stripHost = {
  state: {
    focusedSessionId: atom('runtime'), focusedStoredSessionId: atom(null),
    focusedSessionOwner: atom({ connectionId: 'owner-a', profile: 'default' }),
    connectionId: atom('owner-a'), profile: atom('default')
  },
  request: async method => method === 'process.list' ? { processes: [{ session_id: 'p', command: 'example', status: 'running' }] } : { subagents: [] }
}
globalThis.document = { hidden: false, getElementById: () => true, addEventListener() {}, removeEventListener() {} }
globalThis.window = {}
const { default: plugin, Chip, refresh, sessionTaskChips, subscribeDecisionChanges } = await import('../plugin.js')

test('decision ownership changes survive producer load order and hot reload', () => {
  const target = new EventTarget()
  let paints = 0
  const stop = subscribeDecisionChanges(() => { paints++ }, target)
  target.dispatchEvent(new Event('hermes:user-steps-changed'))
  target.dispatchEvent(new Event('hermes:user-steps-changed'))
  assert.equal(paints, 2)
  stop()
  target.dispatchEvent(new Event('hermes:user-steps-changed'))
  assert.equal(paints, 2, 'unmount disposes the subscription')
})

const contributions = []
const archiveGuards = []
plugin.register({
  register: c => { contributions.push(c) },
  registerArchiveGuard: fn => { archiveGuards.push(fn) }
})

test('session-tasks never registers a COMPOSER_AREAS.top panel while preserving __sessionTasks and archiveGuard', async () => {
  assert.equal(contributions.length, 0, 'session-tasks must NOT register any composer.top contribution (session-panel is the sole status panel)')
  assert.equal(archiveGuards.length, 1, 'archiveGuard remains registered')
  await refresh()
  assert.equal(typeof window.__sessionTasks?.subscribe, 'function')
  assert.equal(typeof window.__sessionTasks?.lineageIds, 'function')
  assert.equal(typeof window.__sessionTasks?.openTaskChip, 'function')
  assert.equal(typeof window.__sessionTasks?.ingestFeed, 'function')
  assert.equal(typeof window.__sessionTasks?.kanbanRows, 'function')
  assert.equal(typeof window.__sessionTasks?.connectionForHubGateway, 'function')
})

test('snapshot resets across owner, profile, and stored session switches', async () => {
  stripHost.state.focusedSessionOwner.value = { connectionId: 'owner-a', profile: 'default' }
  stripHost.state.focusedStoredSessionId.value = 'chat-a'
  window.hermesDesktop = {
    api: async req => req.path.startsWith('/api/sessions/')
      ? { id: stripHost.state.focusedStoredSessionId.get(), parent_session_id: null }
      : { tasks: [] }
  }
  await refresh()
  assert.equal(window.__sessionTasks.snapshot.scope, JSON.stringify(['owner-a', 'default', 'chat-a']))

  stripHost.state.focusedSessionOwner.value = { connectionId: 'owner-b', profile: 'default' }
  await refresh()
  assert.equal(window.__sessionTasks.snapshot.scope, JSON.stringify(['owner-b', 'default', 'chat-a']))

  stripHost.state.focusedSessionOwner.value = { connectionId: 'owner-b', profile: 'work' }
  await refresh()
  assert.equal(window.__sessionTasks.snapshot.scope, JSON.stringify(['owner-b', 'work', 'chat-a']))

  stripHost.state.focusedStoredSessionId.value = 'other-stored'
  await refresh()
  assert.equal(window.__sessionTasks.snapshot.scope, JSON.stringify(['owner-b', 'work', 'other-stored']))
  delete window.hermesDesktop
})

test('rendered chips disable unresolved owners and click only their captured route', () => {
  const row = { id: 't_same', status: 'running', board: 'bb' }
  const [known] = sessionTaskChips([row], { connectionId: 'A', profile: 'work' })
  const [unknown] = sessionTaskChips([{ ...row, profile: null }])
  const disabled = Chip({ chip: unknown, now: Date.now() })
  assert.equal(disabled.type, 'span')
  assert.equal(disabled.props.onClick, undefined)
  const calls = []
  const open = (...args) => calls.push(args)
  open.supportsQualifiedOwners = true
  window.__hermesKanbanOpenTask = open
  window.__taskMentionsOpen = () => assert.fail('bare task mention')
  const button = Chip({ chip: known, now: Date.now() })
  assert.equal(button.type, 'button')
  stripHost.state.focusedSessionOwner.value = { connectionId: 'B', profile: 'default' }
  button.props.onClick()
  assert.deepEqual(calls, [['t_same', 'bb', 'A', 'work']])
})
