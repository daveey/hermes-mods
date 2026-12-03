// node --test: Auto-Vetter Titlebar Chip, History Panel, Spot-Check Feedback, and Per-Card Vetting Badge.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes"; export const SIDEBAR_NAV_AREA = "sidebar.nav";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = props => ({ type: "SidebarSection", props });' +
    'export const SidebarSectionRow = props => ({ type: "SidebarSectionRow", props });' +
    'export const Popover = props => ({ type: "Popover", props });' +
    'export const PopoverTrigger = props => ({ type: "PopoverTrigger", props });' +
    'export const PopoverContent = props => ({ type: "PopoverContent", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=(f)=>{if(globalThis.__runEffects)f()};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../plugin.js')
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
    card_title: 'Rotate prod Stripe key',
    lane: 'billing',
    owning_session_id: 'local-def',
    pass_number: 1,
    reapproval_count: 0,
    outcome: 'escalated',
    escalation_category: 'spend_approval',
    rationale: 'Production credential rotation requires explicit human approval.',
    original_question: 'Approve rotating live Stripe key now?',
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
    gateways: { get: () => [{ id: 'local', kind: 'local' }] },
    focusedStoredSessionId: { get: () => null, listen: () => () => {} }
  }
  host.activeConnectionId = () => 'local'
  const ctx = {
    calls,
    storage: { get: (k, d) => d, set() {} },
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
      return { items: [], asks: [], social_sessions: [] }
    }
  }
  return ctx
}

test('pure helpers: rate, health, queue, tooltip, outcome, and downstream badges', () => {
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

test('VetterTitlebarChip renders sparkline, rate, optional queue badge, health dot, and tooltip; registers in titleBar.tools.right', async () => {
  const ctx = makeCtx({ '/vetting/summary': SAMPLE_SUMMARY })
  const store = m.createStore(ctx)

  // Loading / empty state -> "— vet/m", no queue badge
  let tree = render(m.VetterTitlebarChip({ store, placement: 'titlebar' }))
  assert.equal(text(slot(tree, 'vetter-rate')[0]), '— vet/m')
  assert.equal(slot(tree, 'vetter-queue').length, 0)
  assert.equal(slot(tree, 'vetter-spark').length, 1)

  // Loaded state -> "0.42 vet/m", "· 2q", green health dot, rich tooltip
  await store.fetchVettingSummary('6h')
  tree = render(m.VetterTitlebarChip({ store, placement: 'titlebar' }))
  assert.equal(text(slot(tree, 'vetter-rate')[0]), '0.42 vet/m')
  assert.equal(text(slot(tree, 'vetter-queue')[0]), '· 2q')
  assert.equal(slot(tree, 'vetter-health-dot')[0].props['data-health'], 'healthy')
  assert.match(slot(tree, 'vetter-titlebar-chip')[0].props.title, /Deflection: 80%/)

  // Registration check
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
  assert.ok(palReg, 'registers command palette entry')
  assert.equal(palReg.area, 'palette')
  store.dispose()
})

test('VetterHistoryPanel: range selector, 5-metric health strip, filter pills, expand details, and Agree/Disagree spot-check', async () => {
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

  // 7. 👎 Disagree opens inline form with note + Recall checkbox + Submit -> updates row + refreshes inbox
  const itemsCallsBefore = ctx.calls.filter(([p]) => p === '/items').length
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
  assert.ok(ctx.calls.filter(([p]) => p === '/items').length > itemsCallsBefore, 'recall_to_inbox refreshes inbox')
  store.dispose()
})

test('Per-card Vetting Badge in AttentionCardDetail renders inline context and expandable rationale, or fetches by card_id', async () => {
  const ctx = makeCtx({
    '/vetting/history': { items: [SAMPLE_RUNS[1]] }
  })
  const store = m.createStore(ctx)

  // Case A: ask with inline context vetting metadata
  const askWithContext = {
    ask_id: 'ask-vet-1',
    card_id: 'c_102',
    session_id: 'local-def',
    title: 'Rotate prod Stripe key',
    question: 'Approve rotating live Stripe key now?',
    context: {
      vetting_passes: 2,
      vetted_by: 'auto-vetter',
      escalation_category: 'spend_approval',
      why_agent_could_not_decide: 'Production credential rotation exceeds autonomous authority.'
    }
  }
  const [entry] = m.buildAttentionItems({ asks: [askWithContext] })
  let tree = render(m.AttentionCardDetail({ store, entry }))
  const badge = slot(tree, 'card-vetting-badge')
  assert.equal(badge.length, 1)
  assert.equal(text(slot(tree, 'card-vetting-passes')[0]), 'Auto-vetted 2×')
  assert.equal(text(slot(tree, 'card-vetting-category')[0]), 'spend approval')
  assert.equal(slot(tree, 'card-vetting-rationale').length, 0)

  // Toggle rationale open
  action(tree, 'toggle-card-vetting-rationale')[0].props.onClick()
  tree = render(m.AttentionCardDetail({ store, entry }))
  assert.equal(slot(tree, 'card-vetting-rationale').length, 1)
  assert.match(text(slot(tree, 'card-vetting-rationale')[0]), /Production credential rotation exceeds autonomous authority\./)

  // Case B: ask without inline context -> fetched via /vetting/history?card_id=c_102
  const askNoContext = {
    ask_id: 'ask-vet-2',
    card_id: 'c_102',
    session_id: 'local-def',
    title: 'Rotate prod Stripe key'
  }
  const [entry2] = m.buildAttentionItems({ asks: [askNoContext] })
  await store.fetchCardVetting('c_102')
  assert.ok(ctx.calls.some(([p]) => p === '/vetting/history?card_id=c_102&limit=10'))
  tree = render(m.AttentionCardDetail({ store, entry: entry2 }))
  assert.equal(slot(tree, 'card-vetting-badge').length, 1)
  assert.equal(text(slot(tree, 'card-vetting-passes')[0]), 'Auto-vetted 1×')
  assert.equal(text(slot(tree, 'card-vetting-category')[0]), 'spend approval')
  store.dispose()
})
