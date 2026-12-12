// Vault integration tests for desktop-plugins/account-usage/plugin.js:
// reading /vault/accounts, fallback to model.options when unavailable, duplicate-label safety,
// 7d resets_at calculation, vault-only row controls, scope reset, and Pause (2h / indefinite), Resume, Remove, Add.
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
const makeAtom = v => {
  let x = v
  const ls = new Set()
  return { get: () => x, set: n => { x = n; ls.forEach(f => f(n)) }, subscribe: f => { ls.add(f); return () => ls.delete(f) } }
}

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

test('summarize merges /vault/accounts, prevents duplicate IDs on shared labels, and picks exhausted 7d resets_at', () => {
  const now = Date.parse('2026-12-11T04:00:00Z')
  const modelOpts = {
    providers: [{
      slug: 'anthropic',
      usage: {
        accounts: [
          { id: 'pool-fp-1', label: 'shared@example.com', state: 'ready', windows: [] },
          { id: 'pool-fp-2', label: 'shared@example.com', state: 'ready', windows: [] },
          { id: 'pool-unique', label: 'unique@example.com', state: 'ready', windows: [] }
        ]
      }
    }]
  }
  const fallback = m.summarize(modelOpts, {}, now, null, null)
  assert.equal(fallback[0].accounts.length, 3)
  assert.equal(fallback[0].accounts[0].vaultId, undefined)

  const vault = [
    {
      id: 'ant-v1',
      label: 'shared@example.com',
      provider: 'anthropic',
      status: 'active',
      active_streams: 2,
      quota_snapshot: { remaining_5h_pct: 75, remaining_7d_pct: 60, resets_5h_at: '2026-12-11T08:00:00Z', resets_7d_at: '2026-12-15T00:00:00Z' }
    },
    {
      id: 'ant-v2',
      label: 'shared@example.com',
      provider: 'anthropic',
      status: 'paused',
      paused_until: '2026-12-11T06:00:00Z',
      quota_snapshot: { remaining_5h_pct: 90, remaining_7d_pct: 80 }
    },
    {
      id: 'ant-v3',
      label: 'unique@example.com',
      provider: 'anthropic',
      status: 'active',
      // 5h still has 60% left (resets 08:00), 7d is 0% remaining (exhausted until Dec 16!): resets_at MUST be Dec 16.
      quota_snapshot: { remaining_5h_pct: 60, remaining_7d_pct: 0, resets_5h_at: '2026-12-11T08:00:00Z', resets_7d_at: '2026-12-16T00:00:00Z' }
    }
  ]
  const [claude] = m.summarize(modelOpts, {}, now, null, vault)
  assert.equal(claude.total, 3)
  const ids = claude.accounts.map(a => a.id)
  assert.equal(new Set(ids).size, 3, 'every row must have a distinct account id')
  assert.deepEqual(ids, ['ant-v1', 'ant-v2', 'pool-unique'])

  const [a1, a2, a3] = claude.accounts
  assert.equal(a1.hasPoolRow, false)
  assert.equal(a1.selectable, false)
  assert.equal(a3.hasPoolRow, true)
  assert.equal(a3.selectable, true)
  assert.equal(a3.state, 'limited')
  assert.equal(a3.resets_at, '2026-12-16T00:00:00Z')
  assert.equal(claude.nextBack, '2026-12-16T00:00:00Z')
  assert.equal(a2.paused, true)
  assert.equal(m.tone(a2), 'disabled')
  assert.match(m.describe(a2, now), /^paused · back 2h 00m/)
})

test('createStore uses /vault/accounts when available and falls back cleanly when /vault/accounts errors', async () => {
  host.state = {
    connectionId: makeAtom('hub'),
    profile: makeAtom('default')
  }
  host.request = async () => ({
    providers: [{ slug: 'openai-codex', usage: { accounts: [{ id: 'c1', label: 'codex-1', state: 'ready', windows: [] }] } }]
  })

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

  const onlinePaths = []
  let modelOptsCalls = 0
  host.request = async () => { modelOptsCalls++; throw new Error('model.options must not be called when /vault/accounts succeeds') }
  const onlineStore = m.createStore({
    onDispose() {},
    async rest(path) {
      onlinePaths.push(path)
      if (path === '/vault/accounts') {
        return { accounts: [{ id: 'codex-v1', label: 'vault-codex', provider: 'openai-codex', status: 'active', quota_snapshot: { remaining_5h_pct: 88, remaining_7d_pct: 70 } }] }
      }
      throw new Error(`unexpected legacy endpoint ${path}`)
    }
  })
  await onlineStore.refresh()
  assert.equal(onlineStore.$state.get().vaultAvailable, true)
  assert.equal(onlineStore.$state.get().error, null)
  assert.equal(onlineStore.$state.get().groups[0].accounts[0].vaultId, 'codex-v1')
  assert.equal(onlineStore.$state.get().groups[0].forecast?.verdict, 'ok')
  assert.equal(onlineStore.$state.get().groups[0].forecast?.left, 70)
  assert.equal(onlineStore.$state.get().groups[0].forecast?.curve?.length, 169)
  assert.deepEqual(onlinePaths, ['/vault/accounts'])
  assert.equal(modelOptsCalls, 0)

  const nowMs = Date.UTC(2026, 11, 11, 12, 0, 0)
  const burnFc = m.vaultForecast({
    ready: 2,
    accounts: [
      { disabled: false, state: 'ready', windows: [{ label: 'week', used_percent: 60, reset_at: new Date(nowMs + 48 * 3600_000).toISOString() }] },
      { disabled: false, state: 'ready', windows: [{ label: 'week', used_percent: 20, reset_at: new Date(nowMs + 96 * 3600_000).toISOString() }] },
    ],
  }, nowMs)
  assert.equal(burnFc.curve.length, 169)
  assert.ok(burnFc.burn_per_h > 0)
  assert.deepEqual(burnFc.resets_h, [48, 96])
  assert.ok(m.Sparkline({ f: burnFc, w: 64, h: 14 }) !== null)

  // Codex-style accounts expose only a 5h window (no week window); vaultForecast must
  // still compute burn_per_h and a sloping curve instead of a flat 100% line.
  const codexFc = m.vaultForecast({
    ready: 2,
    accounts: [
      { disabled: false, state: 'ready', windows: [{ label: '5h', used_percent: 20, reset_at: new Date(nowMs + 120 * 3600_000).toISOString() }] },
      { disabled: false, state: 'ready', windows: [{ label: '5h', used_percent: 10, reset_at: new Date(nowMs + 120 * 3600_000).toISOString() }] },
    ],
  }, nowMs)
  assert.equal(codexFc.left, 170)
  assert.ok(codexFc.burn_per_h > 0)
  assert.ok(codexFc.curve[10] < codexFc.curve[0])
  assert.deepEqual(codexFc.resets_h, [120])

  // Real hermes-llm quota_snapshot payloads use reset_5h_at / reset_7d_at (singular)
  // and vaultToAccount maps them onto windows[].resets_at; summarize -> vaultForecast
  // must preserve reset timestamps and compute a non-zero burn rate and sloping curve.
  const liveGroups = m.summarize({}, {}, nowMs, null, [
    {
      id: 'ant-live',
      provider: 'anthropic',
      label: 'live-ant',
      status: 'active',
      quota_snapshot: {
        remaining_5h_pct: 24,
        reset_5h_at: new Date(nowMs + 2 * 3600_000).toISOString(),
        remaining_7d_pct: 80,
        reset_7d_at: new Date(nowMs + 120 * 3600_000).toISOString(),
      },
    },
    {
      id: 'codex-live',
      provider: 'openai-codex',
      label: 'live-codex',
      status: 'active',
      quota_snapshot: {
        remaining_5h_pct: 85,
        reset_5h_at: Math.floor((nowMs + 140 * 3600_000) / 1000),
      },
    },
  ])
  const liveAntFc = m.vaultForecast(liveGroups.find(g => g.slug === 'anthropic'), nowMs)
  assert.ok(liveAntFc.burn_per_h > 0)
  assert.ok(liveAntFc.pace > 0)
  assert.ok(liveAntFc.curve[10] < liveAntFc.curve[0])
  assert.deepEqual(liveAntFc.resets_h, [120])
  const liveGptFc = m.vaultForecast(liveGroups.find(g => g.slug === 'openai-codex'), nowMs)
  assert.ok(liveGptFc.burn_per_h > 0)
  assert.ok(liveGptFc.pace > 0)
  assert.ok(liveGptFc.curve[10] < liveGptFc.curve[0])
  assert.deepEqual(liveGptFc.resets_h, [140])
  assert.equal(m.fmtReset(Math.floor((nowMs + 2 * 3600_000) / 1000), nowMs), '2h 00m')
  assert.equal(m.fmtReset(false, nowMs), '—')
  assert.equal(m.fmtReset(0, nowMs), '—')
  const exhausted = m.vaultToAccount({
    id: 'codex-spent',
    provider: 'openai-codex',
    status: 'active',
    quota_snapshot: {
      remaining_5h_pct: 0,
      reset_5h_at: Math.floor((nowMs + 3 * 3600_000) / 1000),
      remaining_7d_pct: 0,
      reset_7d_at: Math.floor((nowMs + 50 * 3600_000) / 1000),
    },
  })
  assert.equal(m.fmtReset(exhausted.resets_at, nowMs), m.fmtReset(new Date(nowMs + 50 * 3600_000).toISOString(), nowMs))
})

test('createVaultStore and AccountRow execute Pause 2h, Pause, Resume, Remove, Add, hide pool-only actions on vault-only rows, and clear on scope change', async () => {
  const connAtom = makeAtom('hub'), profAtom = makeAtom('default')
  host.state = { connectionId: connAtom, profile: profAtom }
  const calls = []
  let refreshes = 0
  const ctx = {
    onDispose() {},
    async rest(path, opts = {}) {
      calls.push({ path, ...opts })
      return { ok: true }
    }
  }
  const vaultStore = m.createVaultStore(ctx, async () => { refreshes++ })
  const disableStore = m.createDisableStore(ctx)
  const reconnectStore = m.createReconnectStore(ctx)
  const g = { slug: 'anthropic', canDisable: true, accounts: [], markId: null }

  // Vault-only row needing reauth: shows VaultLine, hides ReconnectLine & DisableLine (no local auth.json row).
  const vaultOnlyReauth = {
    id: 'ant-only', vaultId: 'ant-only', hasPoolRow: false, selectable: false,
    label: 'vault-only', state: 'unavailable', reason: 'auth', windows: []
  }
  const voBtns = collectButtons(m.AccountRow({
    g, a: vaultOnlyReauth, open: true, onToggle() {},
    selectionStore: { select() {} }, selectionState: {},
    reconnectStore, reconnectState: {}, disableStore, disableState: {},
    vaultStore, vaultState: vaultStore.$state.get()
  }))
  assert.ok(!voBtns.some(b => /Sign in|Reconnect|Disable account/i.test(String(b.children))))
  assert.ok(voBtns.some(b => b.children === 'Pause 2h'))

  const activeAcct = { id: 'ant-1', vaultId: 'ant-1', hasPoolRow: true, label: 'max-1', state: 'ready', windows: [] }
  const activeBtns = collectButtons(m.AccountRow({
    g, a: activeAcct, open: true, onToggle() {},
    selectionStore: { select() {} }, selectionState: {},
    reconnectStore, reconnectState: {}, disableStore, disableState: {},
    vaultStore, vaultState: vaultStore.$state.get()
  }))
  const pause2h = activeBtns.find(b => b.children === 'Pause 2h')
  const pauseIndef = activeBtns.find(b => b.children === 'Pause')
  const removeBtn = activeBtns.find(b => b.children === 'Remove')
  assert.ok(pause2h && pauseIndef && removeBtn)
  assert.ok(activeBtns.some(b => b.children === 'Disable account'))

  await pause2h.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1/pause', method: 'POST', body: { duration_sec: 7200 } })
  await pauseIndef.onClick()
  assert.deepEqual(calls.at(-1), { path: '/vault/accounts/ant-1/pause', method: 'POST', body: {} })

  // Paused row hides DisableLine ("Enable account") so vault pause isn't confused with local auth.json disable.
  const pausedBtns = collectButtons(m.AccountRow({
    g, a: { ...activeAcct, disabled: true, paused: true }, open: true, onToggle() {},
    selectionStore: { select() {} }, selectionState: {},
    reconnectStore, reconnectState: {}, disableStore, disableState: {},
    vaultStore, vaultState: vaultStore.$state.get()
  }))
  assert.ok(!pausedBtns.some(b => /Enable account|Disable account/i.test(String(b.children))))
  const resumeBtn = pausedBtns.find(b => b.children === 'Resume')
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
  assert.ok(Object.keys(vaultStore.$state.get()).length > 0)

  // Changing gateway connection clears stale vault messages.
  connAtom.set('local')
  assert.deepEqual(vaultStore.$state.get(), {})
})
