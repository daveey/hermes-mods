// Shared Loops UI harness. Node runs each *.test.mjs in its own process,
// so SDK/React mocks, plugin state, and sample payloads stay file-local.
// node --test: Unified Repo & Campaign Progress / Loops UI (`LoopsPage`: exact v2 `build_unified_view` / `collect_snapshot` schema + regression guards).
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes"; export const PANES_AREA = "panes";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = props => ({ type: "SidebarSection", props });' +
    'export const SidebarSectionRow = props => ({ type: "SidebarSectionRow", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>(globalThis.__useState?globalThis.__useState(v):[typeof v==="function"?v():v,()=>{}]);export const useEffect=fn=>{globalThis.__onUseEffect?.(fn)};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../../plugin.js')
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
const byAction = (tree, a) => all(tree, n => n.props && n.props['data-action'] === a)

const SAMPLE_LOOPS = {
  available: true,
  cp_available: true,
  workers: [{ name: 'legacy-loop-worker', active: 99, max: 99 }],
  role_mix: {
    window_days: 7,
    totals: { runs: 120, active_minutes: 600, tokens: 25_000_000, cost_usd: 42.5 },
    by_role: [
      {
        role: 'builder',
        runs: 100,
        active_minutes: 540,
        tokens: 20_000_000,
        cost_usd: 38.0,
        time_pct: 90.0,
        tokens_pct: 80.0,
        cost_pct: 89.4,
        series: [
          { bucket: 0, active_minutes: 120, tokens: 5_000_000, cost_usd: 10.0, runs: 25 },
          { bucket: 1, active_minutes: 420, tokens: 15_000_000, cost_usd: 28.0, runs: 75 }
        ]
      },
      {
        role: 'vetter',
        runs: 20,
        active_minutes: 60,
        tokens: 5_000_000,
        cost_usd: 4.5,
        time_pct: 10.0,
        tokens_pct: 20.0,
        cost_pct: 10.6,
        series: [
          { bucket: 0, active_minutes: 20, tokens: 1_500_000, cost_usd: 1.5, runs: 6 },
          { bucket: 1, active_minutes: 40, tokens: 3_500_000, cost_usd: 3.0, runs: 14 }
        ]
      }
    ]
  },
  project_role_mixes: [
    {
      lane: 'babybear',
      title: 'babybear',
      has_loop: true,
      status: 'active',
      window_days: 7,
      totals: { runs: 120, active_minutes: 600, tokens: 25_000_000, cost_usd: 42.5 },
      by_role: [
        { role: 'builder', runs: 100, active_minutes: 540, tokens: 20_000_000, cost_usd: 38.0, time_pct: 90.0, tokens_pct: 80.0, cost_pct: 89.4 },
        { role: 'vetter', runs: 20, active_minutes: 60, tokens: 5_000_000, cost_usd: 4.5, time_pct: 10.0, tokens_pct: 20.0, cost_pct: 10.6 }
      ],
      series: Array.from({ length: 14 }, (_, i) => ({ bucket: i, runs: 8 + (i % 3), active_minutes: 40 + i, tokens: 1_700_000, cost_usd: 3.0 }))
    },
    {
      lane: 'hermes',
      title: 'hermes',
      has_loop: false,
      status: 'active',
      window_days: 7,
      totals: { runs: 45, active_minutes: 200, tokens: 30_000_000, cost_usd: 12.0 },
      by_role: [
        { role: 'accelerate', runs: 30, active_minutes: 150, tokens: 24_000_000, cost_usd: 9.0, time_pct: 75.0, tokens_pct: 80.0, cost_pct: 75.0 },
        { role: 'retro', runs: 15, active_minutes: 50, tokens: 6_000_000, cost_usd: 3.0, time_pct: 25.0, tokens_pct: 20.0, cost_pct: 25.0 }
      ],
      series: Array.from({ length: 14 }, (_, i) => ({ bucket: i, runs: 3, active_minutes: 14, tokens: 2_100_000, cost_usd: 0.85 }))
    }
  ],
  loops: [
    {
      lane: 'babybear',
      repo_name: 'babybear',
      done: 41,
      total: 100,
      pct: 41,
      running: 12,
      scheduled: 5,
      blocked: 14,
      closed_today: 18,
      closed_72h: 41,
      rolling_rate_per_day: 22.5,
      rolling_eta_days: 2.6,
      cb_tripped: 2,
      r4_health: 'R4 OK',
      max_concurrent_runs: 16,
      available_actions: ['clear_concurrency'],
      concurrency_capped: true,
      max_concurrent_runs_reason: 'Throttle red_main_cap=1',
      status: 'active',
      role_mix: {
        window_days: 7,
        totals: { runs: 120, active_minutes: 600, tokens: 25_000_000, cost_usd: 42.5 },
        by_role: [
          { role: 'builder', runs: 100, active_minutes: 540, tokens: 20_000_000, cost_usd: 38.0, time_pct: 90.0, tokens_pct: 80.0, cost_pct: 89.4 },
          { role: 'vetter', runs: 20, active_minutes: 60, tokens: 5_000_000, cost_usd: 4.5, time_pct: 10.0, tokens_pct: 20.0, cost_pct: 10.6 }
        ]
      },
      burn_series: [
        { label: 'T-24h', scope: 100, done: 23, rem: 77 },
        { label: 'Now', scope: 100, done: 41, rem: 59 }
      ],
      next_gate: { nodeKey: 'c_gate', title: 'GPU Scheduler V2', downstreamCount: 8, hasHumanHold: true },
      root_blockers_count: 1,
      top_blockers: [{ id: 'c_gate', nodeKey: 'c_gate', title: 'GPU Scheduler V2', st: 'triage', hold: true, fanout: 8, pr: 412 }]
    },
    {
      lane: 'healthy-prose',
      repo_name: 'healthy-prose',
      done: 8,
      total: 10,
      pct: 80,
      running: 2,
      max_concurrent_runs: 8,
      concurrency_capped: false,
      max_concurrent_runs_reason: 'Active train queue depth is not a throttle trigger.',
      status: 'active'
    },
    {
      lane: 'unreg-repo',
      repo_name: 'unreg-repo',
      done: 0,
      total: 10,
      pct: 0,
      running: 0,
      max_concurrent_runs: 4,
      status: 'missing_lane'
    }
  ],
  unconfigured_repos: [
    { repo_name: 'metta-eval', repo_path: '/home/ubuntu/code/metta-eval' }
  ]
}

// Exact `repoptimizer.loop_view.build_unified_view()` / `collect_snapshot()` v2 payload shape
const SAMPLE_VIEW = {
  version: 2,
  lane_status: 'missing_lane',
  header: {
    title: 'BabyBear Coglet Campaign',
    repo_name: 'babybear',
    repo_path: '/home/ubuntu/code/babybear',
    concurrency: { active: 12, max: 16 },
    lane_paused: false,
    r4_health: 'R4 98%',
    manager_log: ['[10:00] Dispatched 12 workers', '[10:05] Gate c_gate in CI']
  },
  active: [
    { id: 'c_gate', title: 'GPU Scheduler V2', st: 'running', ms: 'scheduler', rc: 3, mr: 5, wk: 'worker-a2', pr: 412, wait: { note: 'CI checks' } }
  ],
  queue: {
    proposed_specs: [
      { file: 'docs/specs/proposed/gpu-v2.md', title: 'GPU Scheduler V2', sections: [{ heading: 'Goal', text: 'Unblock GPU lane' }] }
    ],
    active_specs: [
      { file: 'docs/specs/active/telemetry.md', title: 'Telemetry Schema' }
    ]
  },
  telemetry: {
    metrics: { done: 41, running: 12, total: 100, cbTrippedCount: 1, burstEtaDays: 1.5, rollingEtaDays: 3.2, soakDays: 2 },
    nextFanoutGate: { nodeKey: 'c_gate', cardId: 'c_gate', title: 'GPU Scheduler V2', downstreamCount: 8, unlockedGroups: ['runtime'], hasHumanHold: true },
    rootBlockers: [
      { id: 'c_gate', title: 'GPU Scheduler V2', st: 'triage', hold: true, fanout: 8, pr: 412 },
      { nodeKey: 'c_root', title: 'Base Types', status: 'scheduled', transitiveUnblocks: 2, wait: { kind: 'merge_queue' } }
    ],
    burnSeries: [
      { label: 'T-24h', scope: 100, done: 25, rem: 75, closedWindow: 6, addedWindow: 2 },
      { label: 'T-12h', scope: 100, done: 34, rem: 66, closedWindow: 9, addedWindow: 1 },
      { label: 'Now', scope: 100, done: 41, rem: 59, closedWindow: 7, addedWindow: 0 }
    ],
    spineServices: [{ id: 'aurora-cp', label: 'Aurora CP', ok: true }, { id: 'merge-train', name: 'merge-train', status: 'warn', ok: false }],
    workers: [{ name: 'legacy-view-worker', active: 98, max: 98 }],
    groups: [
      { id: 'scheduler', name: 'Scheduler' },
      { id: 'runtime', name: 'Runtime' }
    ],
    cards: [
      { id: 'c_root', title: 'Base Types', st: 'done', ms: 'scheduler', rc: 1, mr: 5 },
      { id: 'c_gate', title: 'GPU Scheduler V2', st: 'running', ms: 'scheduler', rc: 3, mr: 5, wk: 'worker-a2', pr: 412, wait: { note: 'CI checks' } },
      { id: 'c_child', title: 'Multi-GPU Fanout', st: 'dep_gated', ms: 'runtime', rc: 0, mr: 5 }
    ],
    dagNodes: [
      { key: 'c_root', card_id: 'c_root', title: 'Base Types', status: 'done', depth: 0, deps: [] },
      { key: 'c_gate', card_id: 'c_gate', title: 'GPU Scheduler V2', status: 'running', depth: 1, deps: ['c_root'], unblocks: 1 },
      { key: 'c_child', card_id: 'c_child', title: 'Multi-GPU Fanout', status: 'dep_gated', depth: 2, deps: ['c_gate'] }
    ],
    kaizen: {
      waterfall: [
        { tier: 'T1', label: 'Bugs', count: 2 },
        { tier: 'T2', label: 'Specs', count: 3 },
        { tier: 'T3', label: 'Probes', count: 1 },
        { tier: 'T4', label: 'Ideas', count: 4 }
      ],
      probes: [{ name: 'latency-p99', status: 'pass', message: '42ms < 50ms' }],
      // Object shape `{ proposed, active, implemented }` matching real telemetry.py!
      specs: {
        proposed: ['gpu-v2.md'],
        active: ['telemetry.md'],
        implemented: ['bootstrap.md']
      },
      specDetails: {
        proposed: [{ file: 'docs/specs/proposed/gpu-v2.md', title: 'GPU Scheduler V2' }],
        active: [{ file: 'docs/specs/active/telemetry.md', title: 'Telemetry Schema' }]
      },
      ideas: [
        { title: 'Zero-copy ring buffer', status: 'open', priority: 'P1' },
        { title: 'Custom TCP framing', status: 'rejected', priority: 'P3' },
        { title: 'Speculative prefetch', status: 'weak-evidence', priority: 'P2' }
      ]
    },
    rolesAndRoi: {
      funnel: {
        proposed: 12,
        passed: 7,
        rejected: 5,
        auto_approved: 4,
        inbox_escalated: 2,
        shipped: 3
      },
      discoveryOverheadPct: 14.5,
      discoveryTargetPct: 20,
      popQuizCount: 6,
      byRole: [
        { role: 'scout', category: 'discovery', runs: 5, completed: 5, active_minutes: 18.0, cost_usd: 1.75, share_pct: 8.8 },
        { role: 'critic', category: 'discovery', runs: 4, completed: 4, active_minutes: 11.5, cost_usd: 1.15, share_pct: 5.8 },
        { role: 'builder', category: 'execution', runs: 14, completed: 12, active_minutes: 142.0, cost_usd: 17.10, share_pct: 85.5 }
      ],
      byLens: [
        { id: 'perf-hotpath', source: 'repo', cadence_minutes: 180, lens: '.repopt/lenses/perf-hotpath.md', proposals: 4, cost_usd: 1.10 },
        { id: 'reliability', source: 'builtin', cadence_minutes: 360, lens: '.repopt/lenses/reliability.md', proposals: 2, cost_usd: 0.65 }
      ],
      calibrationMedianRatio: 0.94,
      calibration: [
        { id: 'P-101', title: 'SIMD Chunk Batching', cost_p50: 4.0, cost_p90: 7.5, actual_cost_usd: 3.76, cost_ratio_vs_p50: 0.94 }
      ]
    }
  }
}

const FLEET_BODY = {
  contract_version: 1,
  ci: { state: 'ready', machines: [] },
  gateways: {
    state: 'ready', capacity_schema: 'fleet-capacity/v1', complete: true,
    online_worker_slots: 24, total_busy_slots: 12, total_schedulable_slots: 20, total_free_schedulable_slots: 8,
    unmatched_ready_cards: 2,
    get snapshot_at() { return new Date().toISOString() },
    // Deliberately inconsistent with any max/slots arithmetic: the UI must show the contract values.
    machines: [
      { name: 'worker-a2', slots_source: 'fleet-capacity/v1', slots: 16, max_slots: 24, busy_slots: 12, schedulable_slots: 16, free_schedulable_slots: 4, waiting: 5, trouble_reason: null },
      { name: 'worker-a3', slots_source: 'fleet-capacity/v1', slots: 8, max_slots: 8, busy_slots: 0, schedulable_slots: 4, free_schedulable_slots: 4, waiting: 0, trouble_reason: 'draining' },
      { name: 'registry-only', slots: 99, running: [{}], state: 'active' }
    ]
  }
}

export { m, host, render, all, text, slot, byAction, SAMPLE_LOOPS, SAMPLE_VIEW, FLEET_BODY }
