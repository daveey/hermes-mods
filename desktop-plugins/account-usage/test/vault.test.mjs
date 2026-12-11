// Vault integration tests for desktop-plugins/account-usage/plugin.js:
// reading /vault/accounts, fallback to model.options when unavailable, and Pause (2h / indefinite), Resume, Remove, Add.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__vaultHost = { state: {} };' +
    'export const atom = v => { let x = v; const ls = new Set(); return { get: () => x, set: n => { x = n; ls.forEach(f => f(n)) }, subscribe: f => { ls.add(f); return () => ls.delete(f) } } };' +
    'export const cn = (...a) => a.filter(Boolean).join(" "); export const Popover = p => p.children; export const PopoverContent = p => p.children; export const PopoverTrigger = p => p.children;' +
    'export const STATUSBAR_AREAS = { right: "statusbar.right" }; export const useValue = a => a?.get ? a.get() : undefined;'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const createElement=(type,props,...children)=>({type,props:{...props,children}});export const useState=v=>[typeof v==="function"?v():v,()=>{}];export const useEffect=()=>{};export const useRef=v=>({current:v});export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../plugin.js')
const host = globalThis.__vaultHost

function collectButtons(node, out = []) {
  if (!node) return out
  if (Array.isArray(node)) { for (const c of node) collectButtons(c, out); return out }
  if (typeof node === 'object') {
    if (typeof node.type === 'function') return collectButtons(node.type(node.props || {}), out)
    if (node.type === 'button') out.push(node.props)
    if (node.props?.children) collectButtons(node.props.children, out)
  }
  return out
}

test('summarize merges /vault/accounts quota windows and paused/cooldown states, keeping model.options when vault is null', () => {
  const now = Date.parse('2026-12-11T04:00:00Z')
  const modelOpts = {
    providers: [{
      slug: 'anthropic',
      usage: { accounts: [{ id: 'legacy-1', label: 'legacy@example.com', state: 'ready', windows: [] }] }
    }]
  }
  const fallback = m.summarize(modelOpts, {}, now, null, null)
  assert.equal(fallback.length, 1)
  assert.equal(fallback[0].accounts[0].id, 'legacy-1')
  assert.equal(fallback[0].accounts[0].vaultId, undefined)

  const vault = [
    {
      id: 'ant-v1',
      label: 'alpha@example.com',
      provider: 'anthropic',
      status: 'active',
      active_streams: 2,
      quota_snapshot: { remaining_5h_pct: 75, remaining_7d_pct: 60, resets_5h_at: '2026-12-11T08:00:00Z', resets_7d_at: '2026-12-15T00:00:00Z' }
    },
    {
      id: 'ant-v2',
      label: 'beta@example.com',
      provider: 'anthropic',
      status: 'paused',
      paused_until: '2026-12-11T06:00:00Z',
      quota_snapshot: { remaining_5h_pct: 90, remaining_7d_pct: 80 }
    }
  ]
  const [claude] = m.summarize(modelOpts, {}, now, null, vault)
  assert.equal(claude.total, 2)
  assert.equal(claude.ready, 1)
  assert.equal(claude.disabled, 1)
  assert.equal(claude.markId, 'ant-v1')
  assert.equal(claude.mark, 'active')
  const [a1, a2] = claude.accounts
  assert.equal(m.pickWindow(a1.windows, 'session').used_percent, 25)
  assert.equal(m.pickWindow(a1.windows, 'week').used_percent, 40)
  assert.equal(a2.paused, true)
  assert.equal(m.tone(a2), 'disabled')
  assert.match(m.describe(a2, now), /^paused · back 2h 00m/)
  assert.equal(m.hasDetails(claude, a1), true)
})

test('createStore uses /vault/accounts when available and falls back cleanly when /vault/accounts errors', async () => {
  host.state = {
    connectionId: { get: () => 'hub', subscribe: () => () => {} },
    profile: { get: () => 'default', subscribe: () => () => {} }
  }
  host.request = async () => ({
    providers: [{ slug: 'openai-codex', usage: { accounts: [{ id: 'c1', label: 'codex-1', state: 'ready', windows: [] }] } }]
  })

  // 1) /vault/accounts unavailable (503) -> model.options renders intact, vaultAvailable=false
  const offlineStore = m.createStore({
    onDispose() {},
    async rest(path) {
      if (path === '/vault/accounts') throw new Error('503 hermes-llm vault is unavailable')
      return {}
    }
  })
  await offlineStore.refresh()
  assert.equal(offlineStore.$state.get().vaultAvailable, false)
  assert.equal(offlineStore.$state.get().groups[0].accounts[0].id, 'c1')

  // 2) /vault/accounts available -> vault accounts populate groups and vaultAvailable=true
  const onlineStore = m.createStore({
    onDispose() {},
    async rest(path) {
      if (path === '/vault/accounts') {
        return { accounts: [{ id: 'codex-v1', label: 'vault-codex', provider: 'openai-codex', status: 'active', quota_snapshot: { remaining_5h_pct: 88, remaining_7d_pct: 70 } }] }
      }
      return {}
    }
  })
  await onlineStore.refresh()
  assert.equal(onlineStore.$state.get().vaultAvailable, true)
  assert.equal(onlineStore.$state.get().groups[0].accounts[0].vaultId, 'codex-v1')
})

test('createVaultStore and AccountRow execute Pause 2h, Pause, Resume, Remove, and Add', async () => {
  const calls = []
  let refreshes = 0
  const ctx = {
    async rest(path, opts = {}) {
      calls.push({ path, ...opts })
      return { ok: true }
    }
  }
  const vaultStore = m.createVaultStore(ctx, async () => { refreshes++ })
  const g = { slug: 'anthropic', accounts: [], markId: null }
  const activeAcct = { id: 'ant-1', vaultId: 'ant-1', label: 'max-1', state: 'ready', windows: [] }

  const activeRow = m.AccountRow({
    g, a: activeAcct, open: true, onToggle() {},
    selectionStore: { select() {} }, selectionState: {},
    reconnectStore: { $state: { get: () => ({}) } }, reconnectState: {},
    vaultStore, vaultState: vaultStore.$state.get()
  })
  const activeBtns = collectButtons(activeRow)
  const pause2h = activeBtns.find(b => b.children === 'Pause 2h')
  const pauseIndef = activeBtns.find(b => b.children === 'Pause')
  const removeBtn = activeBtns.find(b => b.children === 'Remove')
  assert.ok(pause2h && pauseIndef && removeBtn)

  await pause2h.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1/pause', method: 'POST', body: { duration_sec: 7200 } })
  await pauseIndef.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1/pause', method: 'POST', body: {} })

  const pausedRow = m.AccountRow({
    g, a: { ...activeAcct, disabled: true, paused: true }, open: true, onToggle() {},
    selectionStore: { select() {} }, selectionState: {},
    reconnectStore: { $state: { get: () => ({}) } }, reconnectState: {},
    vaultStore, vaultState: vaultStore.$state.get()
  })
  const resumeBtn = collectButtons(pausedRow).find(b => b.children === 'Resume')
  assert.ok(resumeBtn)
  await resumeBtn.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1/resume', method: 'POST', body: {} })

  await removeBtn.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1', method: 'DELETE' })

  const added = await vaultStore.add({ provider: 'gemini', label: 'gem-prod', secret: 'AIza-test-key' })
  assert.equal(added, true)
  assert.deepEqual(calls.at(-1), {
    path: '/vault/accounts',
    method: 'POST',
    body: {
      id: 'gem-prod',
      provider: 'gemini',
      auth_kind: 'api_key',
      label: 'gem-prod',
      credentials: { api_key: 'AIza-test-key' }
    }
  })
  assert.equal(refreshes, 5)
})
