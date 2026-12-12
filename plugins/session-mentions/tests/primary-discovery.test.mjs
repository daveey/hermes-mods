import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
const source = await readFile(new URL('../../../desktop-plugins/session-mentions/plugin.js', import.meta.url), 'utf8')

test('session and task discovery only read primary even when active secondary hangs', { timeout: 1500 }, async () => {
  const conns = [{ id: 'hung', kind: 'local' }, { id: 'hub', primary: true, label: 'Primary hub' }]
  const calls = []
  globalThis.__primaryDiscoveryHost = { state: {}, connections: async () => conns }
  globalThis.window = { hermesDesktop: { api: async req => {
    calls.push(req)
    if (req.connectionId !== 'hub') return new Promise(() => {})
    if (req.path.startsWith('/api/plugins/session-mentions/sessions')) return { sessions: [{ id: 'session-a', title: 'Primary session', source: 'desktop' }], total: 1 }
    if (req.path === '/api/plugins/kanban/boards') return { boards: [{ slug: 'default', total: 1 }] }
    if (req.path.startsWith('/api/plugins/kanban/board?')) return { columns: [{ name: 'ready', tasks: [{ id: 't_aaaa1111', title: 'Primary task' }] }] }
    throw Error(`unexpected discovery request ${req.path}`)
  } } }
  const code = source.replace("import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'", 'const host = globalThis.__primaryDiscoveryHost; const COMPOSER_AREAS = {}')
  const m = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))
  const sessions = await m.performRequest({ action: 'list', args: {} }, 'hung', conns)
  const tasks = await m.performRequest({ action: 'task_list', args: {} }, 'hung', conns)
  assert.equal(sessions.sessions[0].title, 'Primary session')
  assert.equal(tasks.tasks[0].title, 'Primary task')
  assert.ok(calls.length >= 3)
  assert.ok(calls.every(c => c.connectionId === 'hub'))
})

const gateways = [
  { id: 'hub', key: 'hub', label: 'Hub', primary: true },
  { id: 'peer', key: 'peer', label: 'Peer', aliases: ['peer-registry'] },
  { id: 'local', key: 'local', label: 'Local', kind: 'local' }
]

async function boot(t, respond) {
  const calls = []
  const completions = {}
  const disposers = []
  globalThis.__primaryDiscoveryHost = { state: {}, connections: async () => gateways, onEvent: () => () => {} }
  globalThis.window = { hermesDesktop: { api: async req => {
    calls.push(req)
    return respond(req)
  } } }
  const code = source.replace("import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'", 'const host = globalThis.__primaryDiscoveryHost; const COMPOSER_AREAS = {}')
  const m = await import('data:text/javascript;base64,' + Buffer.from(code + '\n//' + t.name).toString('base64'))
  return {
    m, calls, completions,
    register() {
      m.default.register({
        register: c => { completions[c.id] = c.data },
        onDispose: fn => disposers.push(fn),
        setInterval: () => 0
      })
      t.after(() => disposers.forEach(fn => fn()))
    }
  }
}

test('discovery refresh preserves the registry aliases advertised by the next courier drain', async t => {
  const { m, calls } = await boot(t, ({ connectionId, path }) => {
    if (path === '/api/plugins/session-mentions/ping') {
      return { device: 'local-device', gateway: connectionId + '-registry' }
    }
    if (path.startsWith('/api/plugins/session-mentions/outbox?')) return { requests: [] }
    if (path === '/api/plugins/kanban/boards') return { boards: [] }
    if (path === '/api/plugins/session-mentions/result') return {}
    throw Error('unexpected request ' + path)
  })
  const reach = () => calls.filter(c => c.path.includes('/outbox?')).map(c =>
    new URL(c.path, 'http://desktop').searchParams.get('reach').split(','))
  await m.courierTick()
  assert.ok(reach().length && reach().every(names => names.includes('peer-registry')))
  calls.length = 0
  await m.performRequest({ action: 'task_list' }, 'local', gateways)
  assert.deepEqual(calls.map(c => c.connectionId), ['hub'])
  await m.courierTick()
  assert.ok(reach().length && reach().every(names => names.includes('peer-registry')))
})

for (const action of ['list', 'task_list']) {
  test(`${action} resolves a named alias before reading and only queries that gateway`, async t => {
    const session = action === 'list'
    const field = session ? 'sessions' : 'tasks'
    const { m, calls } = await boot(t, ({ connectionId, path }) => {
      if (connectionId !== 'peer') throw Error('unexpected gateway ' + connectionId)
      if (path.startsWith('/api/plugins/session-mentions/sessions?')) {
        return { sessions: [{ id: 's1', title: 'Peer session', profile: 'work' }], total: 1 }
      }
      if (path === '/api/plugins/kanban/boards') return { boards: [{ slug: 'default', total: 1 }] }
      if (path.startsWith('/api/plugins/kanban/board?')) {
        return { columns: [{ name: 'ready', tasks: [{ id: 't_aaaa1111', title: 'Peer task' }] }] }
      }
      throw Error('unexpected path ' + path)
    })
    const unknown = await m.performRequest({ action, args: { gateway: 'absent' } }, 'hub', gateways)
    const unknownCalls = calls.splice(0)
    const result = await m.performRequest({ action, args: { gateway: 'peer-registry' } }, 'hub', gateways)
    assert.deepEqual(result[field].map(r => r.title), [session ? 'Peer session' : 'Peer task'])
    assert.ok(calls.length && calls.every(c => c.connectionId === 'peer'))
    assert.match(unknown.error, /unknown gateway/)
    assert.deepEqual(unknownCalls, [])
  })
}

test('typeahead only shows primary results even with a secondary warm cache', async t => {
  const { calls, completions, register } = await boot(t, ({ path }) => {
    if (path.includes('/sessions?')) return { sessions: [{ id: 'hub-session', title: 'Hub session' }] }
    if (path === '/api/plugins/kanban/boards') return { boards: [] }
    throw Error('unexpected path ' + path)
  })
  const peer = { _conn: 'peer', _gwLabel: 'Peer', _gwKey: 'peer' }
  const previous = globalThis.localStorage
  globalThis.localStorage = {
    getItem: () => JSON.stringify({ v: 1,
      sessions: { peer: [{ ...peer, id: 'peer-session', title: 'Peer session' }] },
      tasks: { peer: [{ ...peer, id: 't_aaaa1111', title: 'Peer task', board: 'default' }] }
    })
  }
  t.after(() => { globalThis.localStorage = previous })
  register()
  await new Promise(resolve => setImmediate(resolve))
  const sessions = completions['session-mention-completions']
  const tasks = completions['task-mention-completions']
  assert.equal(sessions.provide('Hub')[0]?.display, 'Hub session')
  assert.ok(!sessions.provide('Peer').some(i => i.display === 'Peer session'))
  assert.ok(!tasks.provide('Peer').some(i => i.display === 'Peer task'))
  assert.ok(calls.every(c => c.connectionId === 'hub'))
})

test('aggregate discovery does not choose a secondary when no primary is registered', async t => {
  const secondaries = gateways.filter(c => !c.primary)
  const { m, calls } = await boot(t, () => { throw Error('unexpected discovery read') })
  for (const registered of [secondaries, secondaries.slice(0, 1), []]) {
    globalThis.__primaryDiscoveryHost.connections = async () => registered
    for (const action of ['list', 'task_list']) {
      const result = await m.performRequest({ action }, 'peer', registered)
      assert.equal(result.ok, false)
      assert.match(result.error, /primary gateway/i)
    }
  }
  assert.deepEqual(calls, [])
})

test('live registry shape (no row flagged primary, local first, secondary active) resolves the hub as primary', async () => {
  const conns = [
    { id: 'local', kind: 'local', label: 'This device', primary: false },
    { id: 'hermes-hub', kind: 'ssh', label: 'Hermes Hub', primary: false },
    { id: 'peer', kind: 'remote', label: 'Peer', primary: false }
  ]
  const code = source.replace("import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'", 'const host = { state: {} }; const COMPOSER_AREAS = {}')
  const m = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64') + '#live-shape')
  assert.equal(m.primaryGateway(conns).id, 'hermes-hub')
  assert.equal(m.primaryGateway([{ id: 'local', kind: 'local' }, { id: 'a' }, { id: 'b' }]), null)
  assert.equal(m.primaryGateway([{ id: 'x', primary: true }, { id: 'hermes-hub' }]).id, 'x')
})

test('empty gateway registry does not re-notify typeahead subscribers on every lookup', async () => {
  globalThis.__primaryDiscoveryHost = { state: {}, connections: async () => [] }
  globalThis.window = { hermesDesktop: { api: async () => ({}) } }
  const code = source.replace("import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'", 'const host = globalThis.__primaryDiscoveryHost; const COMPOSER_AREAS = {}')
  const m = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64') + '#empty-registry')
  let n = 0
  const dispose = m.subscribeRows(() => { n++ })
  for (let i = 0; i < 5; i++) { await m.performRequest({ action: 'list', args: {} }, 'local', []); await new Promise(r => setTimeout(r, 60)) }
  await new Promise(r => setTimeout(r, 150))
  dispose()
  assert.ok(n <= 1, `notified ${n} times`)
})
