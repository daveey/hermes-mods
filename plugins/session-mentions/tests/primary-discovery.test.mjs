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
    if (req.path.startsWith('/api/profiles/sessions')) return { sessions: [{ id: 'session-a', title: 'Primary session', source: 'desktop' }], total: 1 }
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
