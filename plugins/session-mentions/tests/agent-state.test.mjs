// Exercise the real courier exports, not the shape of its source.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { test } from 'node:test'
const source = await fs.readFile(new URL('../../../desktop-plugins/session-mentions/plugin.js', import.meta.url), 'utf8')
const conns = [{ id: 'local', key: 'home', kind: 'local', primary: true }]
async function load(api) {
  globalThis.__smHost = { state: { connectionId: { get: () => 'local' }, profile: { get: () => 'default' } }, connections: async () => conns }
  globalThis.window = { hermesDesktop: { api } }
  const code = source.replace("import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'", 'const host = globalThis.__smHost; const COMPOSER_AREAS = {}')
  return import('data:text/javascript;base64,' + Buffer.from(code + '\n//' + Math.random()).toString('base64'))
}
const report = { state: 'blocked', message: 'Waiting for approval', source: 'agent-fixture', seq: 2, revision: 9, expires_at: 900, authority: 'agent' }

for (const source of ['detail', 'transcript']) test(`read preserves the full ${source} report without marking seen`, async () => {
  const calls = []
  const m = await load(async req => {
    calls.push(req)
    if (req.path.includes('/messages?')) return { messages: [{ id: 1, role: 'assistant', content: 'Old final answer' }], ...(source === 'transcript' ? { agent_state: report } : {}) }
    return { title: 'Chat', ...(source === 'detail' ? { agent_state: report } : {}) }
  })
  const out = await m.performRequest({ action: 'read', args: { target: '@session:default/chat' } }, 'local', conns)
  assert.equal(out.ok, true)
  assert.deepEqual(out.agent_state, report)
  assert.equal(out.messages[0].content, 'Old final answer')
  assert.equal(calls.length, 2)
  assert.ok(calls.every(r => !r.method || r.method === 'GET'))
  assert.ok(calls.every(r => !r.path.includes('/seen') && !r.body))
})

test('list carries the explicit report, not a transcript heuristic', async () => {
  const calls = []
  const m = await load(async req => {
    calls.push(req)
    if (req.path.startsWith('/api/profiles/sessions?')) return { sessions: [{ id: 'chat', profile: 'default', source: 'cli', message_count: 2, title: 'Chat', agent_state: report }], total: 1 }
    return {}
  })
  const out = await m.performRequest({ action: 'list', args: {} }, 'local', conns)
  assert.equal(out.sessions.length, 1)
  assert.deepEqual(out.sessions[0].agent_state, report)
  assert.ok(calls.every(r => !r.method || r.method === 'GET'))
})

test('a missing report is null, not a made-up idle state', async () => {
  const m = await load(async () => ({ messages: [] }))
  const out = await m.performRequest({ action: 'read', args: { target: 'chat' } }, 'local', conns)
  assert.equal(out.agent_state, null)
})

for (const part of ['detail', 'transcript']) test(`${part} errors do not become idle`, async () => {
  const m = await load(async req => {
    if (req.path.includes('/messages?') === (part === 'transcript')) throw new Error('Agent state unavailable')
    return { messages: [] }
  })
  await assert.rejects(m.performRequest({ action: 'read', args: { target: 'chat' } }, 'local', conns), /Agent state unavailable/)
})
