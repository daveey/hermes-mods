import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

const apiCalls = []
const route = { connectionId: 'hub-1', mode: 'remote', profile: 'default', targetProfile: 'default' }
globalThis.window = {
  hermesDesktop: {
    api: async req => {
      apiCalls.push(req)
      if (req.path === '/api/plugins/session-panel/decide') {
        return { ok: true, state: 'delivered', ask_id: req.body.askId || null, card_id: req.body.cardId || null, session: req.body.session, idempotency_key: req.body.idempotencyKey }
      }
      throw Error(`Unexpected path: ${req.path}`)
    },
  },
}

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s, c, n) {
  const m = {
    'react': 'export const useEffect=()=>{},useRef=(v)=>({current:v}),useState=(v)=>[v,()=>{}]',
    'react/jsx-runtime': 'export const jsx=(t,p)=>({type:t,props:p}),jsxs=(t,p)=>({type:t,props:p})',
    '@hermes/plugin-sdk': 'export const ROUTES_AREA="routes",SIDEBAR_NAV_AREA="nav",PALETTE_AREA="palette",useQuery=()=>({}),host={profileRoutes:async()=>[{connectionId:"hub-1",mode:"remote",profile:"default",targetProfile:"default"}],connections:async()=>[{id:"hub-1",label:"Hermes Hub",gatewayId:"hermes-hub"}]}',
  }
  return m[s] ? { url: 'data:text/javascript,' + encodeURIComponent(m[s]), shortCircuit: true } : n(s, c)
}
export async function load(u, c, n) {
  if (u.endsWith('/plugin.js')) {
    const fs = await import('node:fs/promises')
    return { format: 'module', source: await fs.readFile(new URL(u), 'utf8'), shortCircuit: true }
  }
  return n(u, c)
}
`))

const orch = await import('../plugin.js')

test('orchestrator decide() routes target=aurora directly to /api/plugins/session-panel/decide with zero user-steps calls', async () => {
  const store = new Map()
  const ctx = {
    storage: {
      get: async (k, d) => (store.has(k) ? store.get(k) : d),
      set: async (k, v) => { store.set(k, v) },
    },
  }
  const choice = { id: 'ship', label: 'Ship now', effect: 'answer', action: 'release' }
  const row = {
    key: 'request:ask_orch_1',
    title: 'Approve ship',
    state: 'human',
    session_id: 'chat-1',
    route: { gatewayId: 'hermes-hub', targetProfile: 'default' },
    request: {
      target: 'aurora',
      source: 'aurora',
      requestId: 'ask_orch_1',
      ask_id: 'ask_orch_1',
      card_id: 't_card_1',
      session_id: 'chat-1',
      revision: 1,
      state: 'open',
      owner: { gatewayId: 'hermes-hub', profile: 'default', storedSessionId: 'chat-1' },
      scope: { complete: true, markdown: 'Ship release?' },
      choices: [choice],
    },
  }

  const receipt = await orch.decide(ctx, row, choice)
  assert.equal(receipt.ok, true)
  assert.equal(receipt.state, 'delivered')
  assert.equal(apiCalls.filter(c => c.path.includes('user-steps')).length, 0, 'zero calls to dead /api/plugins/user-steps/v1/...')
  assert.equal(apiCalls.length, 1)
  assert.equal(apiCalls[0].path, '/api/plugins/session-panel/decide')
  assert.equal(apiCalls[0].method, 'POST')
  assert.equal(apiCalls[0].body.session, 'chat-1')
  assert.equal(apiCalls[0].body.askId, 'ask_orch_1')
  assert.equal(apiCalls[0].body.cardId, 't_card_1')
  assert.equal(apiCalls[0].body.choiceId, 'ship')
  assert.equal(apiCalls[0].body.choiceAction, 'release')
  void route
})

test('orchestrator decide() rejects requests lacking Aurora/card metadata without calling user-steps', async () => {
  const before = apiCalls.length
  const ctx = { storage: { get: async () => null, set: async () => {} } }
  const badRow = {
    key: 'request:missing',
    title: 'Missing metadata',
    state: 'human',
    session_id: 'chat-1',
    route: { gatewayId: 'hermes-hub', targetProfile: 'default' },
    request: { state: 'open', choices: [{ id: 'ship', label: 'Ship' }] },
  }
  await assert.rejects(orch.decide(ctx, badRow, { id: 'ship', label: 'Ship' }), /Request is not actionable/)
  assert.equal(apiCalls.length, before)
})
