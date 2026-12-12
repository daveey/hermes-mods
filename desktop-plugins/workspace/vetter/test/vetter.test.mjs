// node --test: Standalone Auto-Vetter plugin (`desktop-plugins/workspace/vetter/view.js`) —
// Titlebar Chip, History Panel, Spot-Check Feedback, Cross-Plugin Recall Refresh, and `/api/plugins/inbox/vetting/*` routing.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const PALETTE_AREA = "palette";' +
    'export const Popover = props => ({ type: "Popover", props });' +
    'export const PopoverTrigger = props => ({ type: "PopoverTrigger", props });' +
    'export const PopoverContent = props => ({ type: "PopoverContent", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=(f)=>{if(globalThis.__runEffects)f()};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../view.js')
const host = globalThis.__host

function render(node) {
  if (node == null || node === false || typeof node === 'string' || typeof node === 'number') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  const kids = node.props && node.props.children
  return { type: node.type, props: { ...node.props, children: Array.isArray(kids) ? kids.map(render) : render(kids) } }
}

function all(tree, pred, out = []) {
  if (tree == null || typeof tree !== 'object') return out
  if (Array.isArray(tree)) { for (const t of tree) all(t, pred, out); return out }
  if (pred(tree)) out.push(tree)
  all(tree.props && tree.props.children, pred, out)
  return out
}

function text(tree) {
  if (tree == null || tree === false) return ''
  if (typeof tree === 'string' || typeof tree === 'number') return String(tree)
  if (Array.isArray(tree)) return tree.map(text).join('')
  return text(tree.props && tree.props.children)
}

const slot = (tree, s) => all(tree, n => n.props && n.props['data-slot'] === s)
const action = (tree, a) => all(tree, n => n.props && n.props['data-action'] === a)

const SAMPLE_SUMMARY = {
  range: '6h',
  auto_resolved_per_min: 0.42,
  sparkline: [0, 1, 2, 1, 3, 2, 4],
  totals: {
    total: 20,
    auto_resolved: 16,
    escalated: 3,
    failed: 1,
    deflection_pct: 80.0,
    reapproved_2plus_cards: 2,
    stick_rate_pct: 87.5,
    agreed: 9,
    disagreed: 1,
    agreement_pct: 90.0
  },
  queue: {
    queued: 1,
    in_flight: 1,
    oldest_queued_seconds: 12.0
  },
  latency: {
    p50_ms: 14000,
    p95_ms: 28000
  },
  spend: {
    input_tokens: 100000,
    output_tokens: 24500,
    total_tokens: 124500,
    cost_usd: 0.36,
    avg_tokens_per_decision: 6225,
    avg_cost_usd_per_decision: 0.018
  },
  health: 'healthy'
}

const SAMPLE_RUNS = [
  {
    run_id: 'run-1',
    card_id: 'c_101',
    card_title: 'Migrate legacy webhook signer',
    lane: 'acme-api',
    owning_session_id: 'local-abc',
    pass_number: 2,
    reapproval_count: 2,
    outcome: 'auto_resolved',
    action_taken: 'approve',
    rationale: 'Tests pass and diff matches migration checklist.',
    original_question: 'Should I keep dual-signing enabled during rollout?',
    context_sources: ['git:diff', 'card:c_101', 'ci:pytest'],
    input_tokens: 6800,
    output_tokens: 1400,
    cost_usd: 0.018,
    latency_ms: 14000,
    downstream_status: 'done',
    human_verdict: null,
    human_note: null,
    started_at: '2026-12-03T08:00:00Z',
    ended_at: '2026-12-03T08:00:14Z'
  },
  {
    run_id: 'run-2',
    card_id: 'c_102',
    card_title: 'Rotate prod billing key',
    lane: 'billing',
    owning_session_id: 'local-def',
    pass_number: 1,
    reapproval_count: 0,
    outcome: 'escalated',
    escalation_category: 'spend_approval',
    rationale: 'Production credential rotation requires explicit human approval.',
    original_question: 'Approve rotating live billing key now?',
    context_sources: ['policy:secrets'],
    input_tokens: 3100,
    output_tokens: 500,
    cost_usd: 0.008,
    latency_ms: 6200,
    downstream_status: 're_blocked',
    human_verdict: null,
    human_note: null,
    started_at: '2026-12-03T08:05:00Z',
    ended_at: '2026-12-03T08:05:06Z'
  }
]

function makeCtx(routes = {}) {
  const calls = []
  host.state = {
    gateways: { get: () => [{ id: 'local', kind: 'local' }] }
  }
  host.activeConnectionId = () => 'local'
  const ctx = {
    calls,
    storage: { get: (_k, d) => d, set() {} },
    setInterval() {},
    onDispose() {},
    register() {},
    async rest(path, opts = {}) {
      calls.push([path, opts])
      for (const [prefix, handler] of Object.entries(routes)) {
        if (path.startsWith(prefix)) {
          return typeof handler === 'function' ? handler(path, opts) : handler
        }
      }
      return {}
    }
  }
  return ctx
}

test('pure helpers: rate, health, queue, tooltip, outcome, and downstream badges', () => {
  assert.equal(m.default.id, 'vetter')
  assert.equal(m.default.name, 'Auto-Vetter')

  assert.equal(m.formatVetRate(null), '— vet/m')
  assert.equal(m.formatVetRate({ auto_resolved_per_min: 0 }), '0 vet/m')
  assert.equal(m.formatVetRate(SAMPLE_SUMMARY), '0.42 vet/m')

  assert.equal(m.vettingHealthStatus(SAMPLE_SUMMARY), 'healthy')
  assert.equal(m.vettingHealthStatus({ health: 'degraded' }), 'degraded')
  assert.equal(m.vettingHealthStatus({ health: 'unhealthy' }), 'unhealthy')
  assert.equal(m.vettingHealthStatus(null, { error: 'timeout' }), 'unhealthy')

  assert.deepEqual(m.vettingQueueCounts(SAMPLE_SUMMARY), { queued: 1, inFlight: 1, total: 2 })

  const tip = m.vettingTooltipText(SAMPLE_SUMMARY)
  assert.match(tip, /Deflection: 80%/)
  assert.match(tip, /124\.5k/)
  assert.match(tip, /\$0\.360/)
  assert.match(tip, /p50: 14s/)
  assert.match(tip, /Stick rate: 88%/)

  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'auto_resolved', action_taken: 'approve' }), { label: 'Approved', tone: 'green' })
  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'auto_resolved', action_taken: 'reroute' }), { label: 'Re-routed', tone: 'blue' })
  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'auto_resolved', action_taken: 'link_dep' }), { label: 'Linked dep', tone: 'purple' })
  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'auto_resolved', action_taken: 'archive' }), { label: 'Archived', tone: 'muted' })
  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'escalated' }), { label: 'Escalated', tone: 'amber' })
  assert.deepEqual(m.vettingOutcomeMeta({ outcome: 'failed' }), { label: 'Failed', tone: 'red' })

  assert.deepEqual(m.vettingDownstreamMeta({ downstream_status: 'done' }), { label: '→ Done', tone: 'green' })
  assert.deepEqual(m.vettingDownstreamMeta({ downstream_status: 'running' }), { label: '→ Running', tone: 'blue' })
  assert.deepEqual(m.vettingDownstreamMeta({ downstream_status: 'waiting' }), { label: '→ Waiting', tone: 'muted' })
  assert.deepEqual(m.vettingDownstreamMeta({ downstream_status: 're_blocked' }), { label: '→ Re-blocked', tone: 'amber' })
})

test('VetterTitlebarChip renders sparkline, rate, optional queue badge, health dot, and tooltip; registers titlebar + inbox.showVetter palette', async () => {
  const ctx = makeCtx({ '/vetting/summary': SAMPLE_SUMMARY })
  const store = m.createStore(ctx)

  let tree = render(m.VetterTitlebarChip({ store, placement: 'titlebar' }))
  assert.equal(text(slot(tree, 'vetter-rate')[0]), '— vet/m')
  assert.equal(slot(tree, 'vetter-queue').length, 0)
  assert.equal(slot(tree, 'vetter-spark').length, 1)

  await store.fetchVettingSummary('6h')
  tree = render(m.VetterTitlebarChip({ store, placement: 'titlebar' }))
  assert.equal(text(slot(tree, 'vetter-rate')[0]), '0.42 vet/m')
  assert.equal(text(slot(tree, 'vetter-queue')[0]), '· 2q')
  assert.equal(slot(tree, 'vetter-health-dot')[0].props['data-health'], 'healthy')
  assert.match(slot(tree, 'vetter-titlebar-chip')[0].props.title, /Deflection: 80%/)

  const regs = []
  m.default.register({
    ...ctx,
    register: r => regs.push(r)
  })
  const tbReg = regs.find(r => r.id === 'vetter-titlebar-chip')
  assert.ok(tbReg, 'registers titlebar chip')
  assert.equal(tbReg.area, 'titleBar.tools.right')
  assert.equal(tbReg.order, 45)
  assert.equal(tbReg.data.id, 'vetter')
  const palReg = regs.find(r => r.id === 'show-vetter')
  assert.ok(palReg, 'registers backwards-compatible inbox.showVetter command palette entry')
  assert.equal(palReg.area, 'palette')
  assert.equal(palReg.data.id, 'inbox.showVetter')
  store.dispose()
})

test('VetterHistoryPanel: range selector, 5-metric health strip, filter pills, expand details, Agree/Disagree spot-check, and cross-plugin Inbox recall refresh', async () => {
  const ctx = makeCtx({
    '/vetting/summary': SAMPLE_SUMMARY,
    '/vetting/history': { items: SAMPLE_RUNS },
    '/vetting/run-1/feedback': (_p, opts) => ({ ok: true, run_id: 'run-1', ...opts.body }),
    '/vetting/run-2/feedback': (_p, opts) => ({ ok: true, run_id: 'run-2', ...opts.body })
  })
  const store = m.createStore(ctx)
  store.setVettingOpen(true)
  await store.fetchVettingSummary('6h')
  await store.fetchVettingHistory()

  let tree = render(m.VetterHistoryPanel({ store }))

  // 1. Health strip: all 5 compact metrics present
  assert.match(text(slot(tree, 'vetter-metric-autoresolved')[0]), /80%.*16\/20.*3 esc.*1 fail/)
  assert.match(text(slot(tree, 'vetter-metric-queue')[0]), /14s.*1q · 1 active/)
  assert.match(text(slot(tree, 'vetter-metric-cost')[0]), /\$0\.360.*124\.5k/)
  assert.match(text(slot(tree, 'vetter-metric-stick')[0]), /88%.*2 re-approved 2×\+/)
  assert.match(text(slot(tree, 'vetter-metric-agreement')[0]), /90%.*👍 9 · 👎 1/)

  // 2. Range selector triggers /vetting/summary?range=24h
  action(tree, 'vetter-range-24h')[0].props.onClick()
  assert.equal(store.$vettingRange.get(), '24h')
  assert.ok(ctx.calls.some(([p]) => p === '/vetting/summary?range=24h'))

  // 3. Filter pill triggers /vetting/history?filter=reapproved
  action(tree, 'vetter-filter-reapproved')[0].props.onClick()
  assert.equal(store.$vettingFilter.get(), 'reapproved')
  assert.ok(ctx.calls.some(([p]) => p.startsWith('/vetting/history?') && p.includes('filter=reapproved')))

  // 4. History rows show outcome, re-approval, downstream, cost/latency
  const rows = slot(tree, 'vetter-history-row')
  assert.equal(rows.length, 2)
  assert.match(text(rows[0]), /Migrate legacy webhook signer/)
  assert.match(text(rows[0]), /Approved/)
  assert.match(text(rows[0]), /2× re-approved/)
  assert.match(text(rows[0]), /→ Done/)
  assert.match(text(rows[0]), /14s · 8\.2k tok · \$0\.018/)
  assert.match(text(rows[1]), /Escalated/)
  assert.match(text(rows[1]), /1st pass/)
  assert.match(text(rows[1]), /→ Re-blocked/)

  // 5. Click-to-expand details shows worker question, rationale, and context sources
  assert.equal(slot(tree, 'vetter-row-details').length, 0)
  action(rows[0], 'vetter-toggle-row')[0].props.onClick()
  tree = render(m.VetterHistoryPanel({ store }))
  const details = slot(tree, 'vetter-row-details')
  assert.equal(details.length, 1)
  assert.match(text(details[0]), /Should I keep dual-signing enabled during rollout\?/)
  assert.match(text(details[0]), /Tests pass and diff matches migration checklist\./)
  assert.match(text(details[0]), /git:diff/)

  // 6. 👍 Agree posts feedback and updates row state immediately
  await store.submitVettingFeedback('run-1', { verdict: 'agree' })
  assert.ok(ctx.calls.some(([p, o]) => p === '/vetting/run-1/feedback' && o.method === 'POST' && o.body.verdict === 'agree'))
  tree = render(m.VetterHistoryPanel({ store }))
  assert.match(text(slot(tree, 'vetter-history-row')[0]), /👍 Agreed/)

  // 7. 👎 Disagree + recall_to_inbox calls window.__inbox.refresh() AND dispatches hermes-inbox-refresh
  let inboxRefreshCalls = 0
  const dispatchedEvents = []
  const prevWin = globalThis.window
  globalThis.window = {
    __inbox: { refresh: () => { inboxRefreshCalls++ } },
    Event: class FakeEvent { constructor(type) { this.type = type } },
    dispatchEvent: ev => dispatchedEvents.push(ev)
  }
  try {
    store.openVettingDisagree('run-2')
    tree = render(m.VetterHistoryPanel({ store }))
    assert.equal(slot(tree, 'vetter-disagree-form').length, 1)
    store.updateVettingDisagree({ note: 'Should have checked staging first', recall_to_inbox: true })
    await store.submitVettingFeedback('run-2', {
      verdict: 'disagree',
      note: 'Should have checked staging first',
      recall_to_inbox: true
    })
    const disagreeCall = ctx.calls.find(([p, o]) => p === '/vetting/run-2/feedback' && o.method === 'POST')
    assert.ok(disagreeCall)
    assert.equal(disagreeCall[1].body.verdict, 'disagree')
    assert.equal(disagreeCall[1].body.note, 'Should have checked staging first')
    assert.equal(disagreeCall[1].body.recall_to_inbox, true)
    tree = render(m.VetterHistoryPanel({ store }))
    assert.match(text(slot(tree, 'vetter-history-row')[1]), /👎 Disagreed/)
    assert.match(text(slot(tree, 'vetter-history-row')[1]), /Should have checked staging first/)
    assert.match(text(slot(tree, 'vetter-history-row')[1]), /Recalled to Inbox/)
    assert.equal(inboxRefreshCalls, 1, 'calls window.__inbox.refresh() on recall')
    assert.equal(dispatchedEvents.length, 1)
    assert.equal(dispatchedEvents[0].type, m.INBOX_REFRESH_EVENT)
    assert.equal(dispatchedEvents[0].__alreadyRefreshed, true)
  } finally {
    globalThis.window = prevWin
    store.dispose()
  }
})

test('inboxVettingRest routes to /api/plugins/inbox/* via window.hermesDesktop.api with active connectionId, and VetterHistoryPanel opts into selectable text + Mod+A', async () => {
  const apiCalls = []
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const selectedNodes = []
  try {
    host.activeConnectionId = () => 'acme-remote'
    globalThis.window = {
      hermesDesktop: {
        api: async req => {
          apiCalls.push(req)
          return SAMPLE_SUMMARY
        }
      },
      getSelection: () => ({
        removeAllRanges() {},
        addRange(r) { selectedNodes.push(r.node) }
      })
    }
    globalThis.document = {
      head: { children: [], querySelector: () => null, appendChild(el) { this.children.push(el) } },
      createElement: tag => ({ tag, dataset: {}, setAttribute(k, v) { this[k] = v }, remove() {} }),
      createRange: () => ({ node: null, selectNodeContents(n) { this.node = n } })
    }

    const store = m.createStore({})
    await store.fetchVettingSummary('1h')
    assert.equal(apiCalls.length, 1)
    assert.equal(apiCalls[0].path, '/api/plugins/inbox/vetting/summary?range=1h')
    assert.equal(apiCalls[0].connectionId, 'acme-remote')
    assert.equal('profile' in apiCalls[0], false)

    // Explicit 'local' connectionId must be preserved (not stripped) + non-default active profile forwarded
    host.activeConnectionId = () => 'local'
    host.state = { ...host.state, profile: { get: () => 'acme-team' } }
    await store.fetchVettingSummary('6h')
    assert.equal(apiCalls.length, 2)
    assert.equal(apiCalls[1].connectionId, 'local')
    assert.equal(apiCalls[1].profile, 'acme-team')

    // Null activeConnectionId + default profile omits both keys
    host.activeConnectionId = () => null
    host.state = { ...host.state, profile: { get: () => 'default' } }
    await store.fetchVettingSummary('24h')
    assert.equal(apiCalls.length, 3)
    assert.equal('connectionId' in apiCalls[2], false)
    assert.equal('profile' in apiCalls[2], false)

    const styleEl = m.syncVetterStyle(true)
    assert.match(styleEl.textContent, /\[data-slot="vetter-history-panel"\].*user-select:text/)

    const vetTree = render(m.VetterHistoryPanel({ store }))
    assert.equal(vetTree.props['data-selectable-text'], 'true')
    assert.equal(vetTree.props.style.userSelect, 'text')

    const mountEl = { id: 'mount-vetter' }
    let prevented = false
    vetTree.props.onKeyDown({
      key: 'a',
      metaKey: true,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      target: { tagName: 'SPAN' },
      currentTarget: mountEl,
      preventDefault: () => { prevented = true }
    })
    assert.equal(prevented, true)
    assert.deepEqual(selectedNodes, [mountEl])
    store.dispose()
  } finally {
    globalThis.window = prevWin
    globalThis.document = prevDoc
  }
})
