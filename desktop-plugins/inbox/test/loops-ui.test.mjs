// node --test: Unified Repo & Campaign Progress / Loops UI (`LoopsPage`: exact v2 `build_unified_view` / `collect_snapshot` schema + regression guards).
import { test } from 'node:test'
import assert from 'node:assert/strict'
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
const byAction = (tree, a) => all(tree, n => n.props && n.props['data-action'] === a)

const SAMPLE_LOOPS = {
  available: true,
  cp_available: true,
  workers: [{ name: 'worker-a2', active: 12, max: 16 }],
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
    workers: [{ name: 'worker-a2', active: 12, max: 16 }],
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

test('LoopsPage covers exact v2 build_unified_view schema across portfolio, detail (4 tabs), setup wizard, and matchLoopForEntry', async () => {
  const restCalls = []
  const navCalls = []
  const prevNav = host.navigate
  host.navigate = p => navCalls.push(p)

  const ctx = {
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops' || path.startsWith('/loops?')) return SAMPLE_LOOPS
      if (path.startsWith('/loops/view')) return SAMPLE_VIEW
      if (path === '/loops/bootstrap/preview') {
        return { repo_name: 'metta-eval', suggested_lane: 'metta-eval', stack: 'python', files: ['OPTIMIZE.md', '.repopt/repo-loop.yaml'] }
      }
      if (path === '/loops/bootstrap') return { ok: true, lane: 'metta-eval' }
      return { ok: true }
    }
  }

  const store = m.createStore(ctx)
  try {
    // 1. Portfolio mode (unified deduplicated expandable rows, minimizable 1-line Role Mix, 1h/1d/7d/30d switcher, stuck badges)
    await store.fetchLoops()
    const portTree = render(m.LoopsPage({ store }))
    assert.equal(portTree.props['data-mode'], 'portfolio')
    assert.equal(slot(portTree, 'loops-portfolio-kpis').length, 1)
    assert.match(text(slot(portTree, 'portfolio-kpi-progress')[0]), /49\/120 \(41%\)/)
    assert.match(text(slot(portTree, 'portfolio-kpi-throughput')[0]), /\+18 today/)
    assert.match(text(slot(portTree, 'portfolio-kpi-health')[0]), /2 CB tripped/)
    assert.match(text(slot(portTree, 'portfolio-worker-fleet')[0]), /worker-a2 12\/16/)
    assert.equal(byAction(portTree, 'open-add-repo').length, 1)

    // Timescale switcher (1h | 1d | 7d | 30d)
    const winBtns = all(slot(portTree, 'loops-window-switcher')[0], n => n.props && n.props['data-loop-window'])
    assert.deepEqual(winBtns.map(b => b.props['data-loop-window']), ['1h', '1d', '7d', '30d'])

    // Minimizable Global Work Mix by Role starts collapsed on a single line (no per-role graph rows)
    const roleMixPanel = slot(portTree, 'loops-role-mix-panel')
    assert.equal(roleMixPanel.length, 1)
    assert.equal(roleMixPanel[0].props['data-minimized'], 'true')
    assert.equal(byAction(roleMixPanel[0], 'toggle-role-mix-minimize').length, 1)
    assert.equal(slot(roleMixPanel[0], 'role-mix-inline-summary').length, 1)
    assert.equal(slot(roleMixPanel[0], 'role-mix-row').length, 0)
    assert.match(text(roleMixPanel[0]), /Work Mix \(7d\).*builder 90%.*vetter 10%.*10h · 25\.0M tok · \$42\.50 · 120 runs/)

    // Unified Project Rows: every project/lane listed ONCE (no duplicate card grid below)
    assert.equal(slot(portTree, 'loop-portfolio-card').length, 0)
    assert.equal(slot(portTree, 'loops-portfolio-header').length, 1)
    const rows = slot(portTree, 'loop-portfolio-row')
    assert.equal(rows.length, 4) // babybear, hermes (lane), healthy-prose, unreg-repo
    const rowByLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))
    assert.match(text(rowByLane.babybear), /41\/100 \(41%\)/)
    assert.match(text(rowByLane.babybear), /12\/16↻/)
    assert.equal(slot(rowByLane.babybear, 'loop-throttled-badge').length, 1)
    assert.equal(slot(rowByLane.babybear, 'project-role-stacked-bar').length, 1)
    assert.match(slot(rowByLane.babybear, 'project-role-stacked-bar')[0].props.title, /builder 90\.0% · vetter 10\.0%/)
    // Regression guard: healthy lane whose reason prose mentions "not a throttle trigger" must not trigger throttle UI
    assert.equal(slot(rowByLane['healthy-prose'], 'loop-throttled-badge').length, 0)
    assert.equal(slot(rowByLane['unreg-repo'], 'missing-lane-badge').length, 1)
    // Aurora-only lane (`hermes`) appears once in the same unified table with accelerate/retro colors
    assert.equal(slot(rowByLane.hermes, 'project-lane-badge').length, 1)
    const hermesSegs = all(slot(rowByLane.hermes, 'project-role-stacked-bar')[0], n => n.props && n.props['data-role'])
    assert.equal(hermesSegs[0].props.style.background, '#f97316')
    assert.equal(hermesSegs[1].props.style.background, '#10b981')
    const hermesSparkPoly = all(slot(rowByLane.hermes, 'role-mix-sparkline')[0], n => n.type === 'polyline')[0]
    assert.equal(hermesSparkPoly.props.stroke, '#f97316')
    // Direct Flight Deck jump button opens Loop Detail
    const openDetailBtn = byAction(rowByLane.babybear, 'open-loop-detail')[0]
    openDetailBtn.props.onClick({ stopPropagation() {} })
    assert.equal(store.$loopsMode.get(), 'detail')
    assert.equal(store.$selectedLoopLane.get(), 'babybear')
    store.$loopsMode.set('portfolio')

    // setLoopsWindow('1h') fetches /loops?window=1h
    await store.setLoopsWindow('1h')
    assert.ok(restCalls.some(c => c.path === '/loops?window=1h'))
    store.$loopsWindow.set('7d')

    // Unconfigured repos must NOT clutter the main portfolio view
    assert.equal(slot(portTree, 'unconfigured-repo-row').length, 0)

    // Cross-loop top root blockers table renders and jumps to DAG
    const portBlockers = slot(portTree, 'portfolio-blocker-row')
    assert.equal(portBlockers.length, 1)
    assert.match(text(portBlockers[0]), /babybear.*Unblocks 8.*#412.*GPU Scheduler V2/)

    // 2. Detail mode — Tab 1: Burndown & Tracks (exact v2 keys)
    store.openLoopDetail('babybear', 'progress')
    await store.fetchLoopView('babybear')
    assert.equal(navCalls.at(-1), '/loops')

    // Regression guard: matchLoopForEntry safely handles object `kaizen.specs` without TypeError
    const match = store.matchLoopForEntry({
      card_id: 'c_gate',
      session_id: 'project_inbox_babybear',
      title: 'Approve GPU Scheduler V2',
      raw: { spec_file: 'gpu-v2.md' }
    })
    assert.equal(match.lane, 'babybear')
    assert.equal(match.fanout, 8)
    assert.ok(match.specMatch && match.specMatch.basename === 'gpu-v2.md')

    const progTree = render(m.LoopsPage({ store }))
    assert.equal(progTree.props['data-mode'], 'detail')
    assert.equal(slot(progTree, 'loops-missing-lane-banner').length, 1)
    assert.match(text(slot(progTree, 'loops-r4-pill')[0]), /R4 98%/)
    assert.match(text(slot(progTree, 'loops-worker-fleet')[0]), /worker-a2 12\/16/)
    assert.match(text(slot(progTree, 'loops-spine-pills')[0]), /Aurora CP/)
    assert.match(text(slot(progTree, 'kpi-live-exec')[0]), /12\/16 active/)
    assert.match(text(slot(progTree, 'kpi-live-exec')[0]), /1 CB tripped/)
    assert.match(text(slot(progTree, 'kpi-next-gate')[0]), /Unblocks 8 cards \(runtime\)/)
    assert.match(text(slot(progTree, 'kpi-next-gate')[0]), /Human Hold/)
    assert.match(text(slot(progTree, 'kpi-eta-value')[0]), /3\.2d/)
    assert.equal(slot(progTree, 'settled-3seg-bar').length, 1)
    assert.equal(slot(progTree, 'loops-burn-svg').length, 1)

    // Top Transitive Root Blockers rendered in `progress` subtab & jumps to DAG
    const rbSection = slot(progTree, 'loops-root-blockers')
    assert.equal(rbSection.length, 1)
    assert.match(text(rbSection[0]), /Top Transitive Root Blockers/)
    const rbRows = slot(progTree, 'root-blocker-row')
    assert.equal(rbRows.length, 2)
    assert.match(text(rbRows[0]), /Unblocks 8.*triage · HOLD.*#412.*GPU Scheduler V2/)
    assert.match(text(rbRows[1]), /Unblocks 2.*MQ.*Base Types/)
    rbRows[1].props.onClick()
    assert.equal(store.$selectedLoopTab.get(), 'dag')
    assert.equal(store.$selectedDagKey.get(), 'c_root')
    store.$selectedLoopTab.set('progress')

    // Swimlanes computed directly from compact `telemetry.cards` matching `c.ms === g.id`
    const swimlanes = slot(progTree, 'loops-swimlane-row')
    assert.equal(swimlanes.length, 2)
    assert.match(text(swimlanes[0]), /Scheduler.*1\/2 \(50%\)/)
    assert.match(text(swimlanes[1]), /Runtime.*0\/1 \(0%\)/)

    // In-flight feed reads compact keys (`rc`, `mr`, `pr`, `wk`, `wait.note`)
    const inflightRows = slot(progTree, 'inflight-card-row')
    assert.equal(inflightRows.length, 1)
    assert.match(text(inflightRows[0]), /worker-a2/)
    assert.match(text(inflightRows[0]), /#412/)
    assert.match(text(inflightRows[0]), /CI checks/)
    assert.equal(slot(progTree, 'run-heat-squares').length, 1)

    // Register Aurora Lane button calls PUT /loops/babybear/governor
    await byAction(progTree, 'register-aurora-lane')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/babybear/governor' && c.method === 'PUT'))

    // Concurrency pips replace range slider and fire single PUT /loops/babybear/governor
    const pips = slot(progTree, 'concurrency-pip')
    assert.ok(pips.length >= 7)
    const activePip = pips.find(p => p.props['aria-pressed'] === 'true')
    assert.equal(activePip?.props['data-value'], '16')
    const pip4 = pips.find(p => p.props['data-value'] === '4')
    await pip4.props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/babybear/governor' && c.body?.max_concurrent_runs === 4))

    // Pause button calls PUT /loops/babybear/governor with paused: true
    await byAction(progTree, 'toggle-loop-pause')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/babybear/governor' && c.body?.paused === true))

    // Clicking Next Fan-Out Gate jumps to DAG tab with `nodeKey` (`c_gate`) selected
    byAction(progTree, 'jump-next-gate')[0].props.onClick()
    assert.equal(store.$selectedLoopTab.get(), 'dag')
    assert.equal(store.$selectedDagKey.get(), 'c_gate')

    // 3. Detail mode — Tab 2: Critical-Path DAG
    const dagTree = render(m.LoopsPage({ store }))
    assert.equal(slot(dagTree, 'loops-dag-svg').length, 1)
    const dagNodes = slot(dagTree, 'dag-node')
    assert.equal(dagNodes.length, 3)
    const blastByKey = Object.fromEntries(dagNodes.map(n => [n.props['data-node-key'], n.props['data-blast']]))
    assert.deepEqual(blastByKey, { c_root: 'upstream', c_gate: 'selected', c_child: 'downstream' })
    assert.equal(slot(dagTree, 'loops-dag-inspector').length, 1)
    byAction(dagTree, 'dag-reset')[0].props.onClick()
    assert.equal(store.$selectedDagKey.get(), null)

    // 4. Detail mode — Tab 3: Supply, Specs & Probes (spec_file sends basename ONLY!)
    store.$selectedLoopTab.set('kaizen')
    const kaizenTree = render(m.LoopsPage({ store }))
    assert.equal(slot(kaizenTree, 'loops-waterfall').length, 1)
    assert.equal(slot(kaizenTree, 'spec-row').length, 3)
    const deadEndIdeas = slot(kaizenTree, 'idea-row').filter(n => n.props['data-dead-end'] === 'true')
    assert.equal(deadEndIdeas.length, 2)

    await byAction(kaizenTree, 'run-probes')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/doctor' && c.body?.run_probes === true))

    await byAction(kaizenTree, 'spec-approve')[0].props.onClick()
    assert.ok(
      restCalls.some(c => c.path === '/loops/spec-decision' && c.body?.decision === 'approve' && c.body?.spec_file === 'gpu-v2.md'),
      'spec-decision must send basename only (gpu-v2.md)'
    )

    // 5. Detail mode — Tab 4: Card Explorer (reads compact `st`, `ms`, `rc`, `mr`)
    store.$selectedLoopTab.set('explorer')
    const expTree = render(m.LoopsPage({ store }))
    assert.equal(slot(expTree, 'explorer-card-row').length, 3)
    assert.equal(slot(expTree, 'card-runs-bar').length, 3)
    assert.match(text(slot(expTree, 'card-runs-bar')[1]), /Runs 3\/5/)

    // 5b. Detail mode — Tab 5: Roles & ROI (`roles`)
    const tabButtons = all(expTree, n => n.props && n.props.role === 'tab')
    assert.equal(tabButtons.length, 5)
    assert.equal(tabButtons[4].props['data-loop-tab'], 'roles')
    assert.equal(text(tabButtons[4]), 'Roles & ROI')

    store.$selectedLoopTab.set('roles')
    const rolesTree = render(m.LoopsPage({ store }))
    assert.equal(slot(rolesTree, 'loops-tab-roles').length, 1)
    assert.match(
      text(slot(rolesTree, 'kpi-selective-funnel')[0]),
      /12 Proposed → 7 Passed \/ 5 Killed → 4 Auto-Approved → 2 Inbox → 3 Shipped/
    )
    assert.match(text(slot(rolesTree, 'kpi-discovery-overhead')[0]), /<= 20%.*14\.5%/)
    assert.equal(slot(rolesTree, 'discovery-budget-badge')[0].props.style.color, '#22c55e')
    assert.match(text(slot(rolesTree, 'kpi-pop-quiz')[0]), /6 invariants/)
    assert.match(text(slot(rolesTree, 'kpi-calibration-ratio')[0]), /0\.94x.*100% within P90/)

    const roleRows = slot(rolesTree, 'role-activity-row')
    assert.equal(roleRows.length, 3)
    assert.match(text(roleRows[0]), /scout.*5.*5.*18m.*\$1\.75/)
    assert.match(text(roleRows[2]), /builder.*14.*12.*2\.4h.*\$17\.10/)

    const scannerRows = slot(rolesTree, 'scanner-lens-row')
    assert.equal(scannerRows.length, 2)
    assert.match(text(scannerRows[0]), /perf-hotpath.*repo.*180m.*\.repopt\/lenses\/perf-hotpath\.md/)

    const calRows = slot(rolesTree, 'calibration-row')
    assert.equal(calRows.length, 1)
    assert.match(text(calRows[0]), /SIMD Chunk Batching.*Est \$4\.00–\$7\.50.*Actual \$3\.76.*0\.94x/)

    // Over-budget discovery badge + cold-start calibration + empty `rootBlockers`
    store.$loopViewByLane.set({
      babybear: {
        ...SAMPLE_VIEW,
        telemetry: {
          ...SAMPLE_VIEW.telemetry,
          rootBlockers: [],
          rolesAndRoi: {
            ...SAMPLE_VIEW.telemetry.rolesAndRoi,
            discoveryOverheadPct: 26.4,
            calibrationMedianRatio: null,
            calibration: []
          }
        }
      }
    })
    const rolesOverBudgetTree = render(m.LoopsPage({ store }))
    assert.equal(slot(rolesOverBudgetTree, 'discovery-budget-badge')[0].props.style.color, '#f59e0b')
    assert.match(text(slot(rolesOverBudgetTree, 'kpi-calibration-ratio')[0]), /—.*Cold-start/)
    assert.equal(slot(rolesOverBudgetTree, 'calibration-row').length, 0)

    store.$selectedLoopTab.set('progress')
    const progNoBlockers = render(m.LoopsPage({ store }))
    assert.equal(slot(progNoBlockers, 'loops-root-blockers').length, 0)

    // 6. Setup Wizard mode (`merge_mode` options are `'pr'` and `'merge_queue'`, includes unconfigured repos)
    store.openLoopSetup('/home/ubuntu/code/metta-eval')
    await store.previewLoopBootstrap('/home/ubuntu/code/metta-eval')
    const setupTree = render(m.LoopsPage({ store }))
    assert.equal(setupTree.props['data-mode'], 'setup')
    const unconfRows = slot(setupTree, 'unconfigured-repo-row')
    assert.equal(unconfRows.length, 1)
    assert.match(text(unconfRows[0]), /metta-eval/)
    const mergeOpts = all(slot(setupTree, 'setup-merge-mode')[0], n => n.type === 'option').map(o => o.props.value)
    assert.deepEqual(mergeOpts, ['pr', 'merge_queue'])
    assert.equal(slot(setupTree, 'setup-preview-card').length, 1)
    assert.match(text(slot(setupTree, 'setup-preview-card')[0]), /OPTIMIZE\.md/)
    await byAction(setupTree, 'confirm-loop-bootstrap')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/bootstrap' && c.body?.repo_path === '/home/ubuntu/code/metta-eval'))
  } finally {
    host.navigate = prevNav
    store.dispose()
  }
})

test('roleColor maps accelerate/retro colors and fetchLoops preserves aurora_lanes object dict', async () => {
  assert.equal(m.ROLE_COLOR_MAP.accelerate, '#f97316')
  assert.equal(m.ROLE_COLOR_MAP.retro, '#10b981')
  assert.equal(m.roleColor('accelerate'), '#f97316')
  assert.equal(m.roleColor('RETRO'), '#10b981')

  const store = m.createStore({
    rest: async () => ({
      ...SAMPLE_LOOPS,
      aurora_lanes: { babybear: { lane: 'babybear', running: 12 }, hermes: { lane: 'hermes', running: 2 } }
    })
  })
  try {
    const data = await store.fetchLoops()
    assert.equal(data.aurora_lanes.babybear.running, 12)
    assert.equal(data.aurora_lanes.hermes.running, 2)
  } finally {
    store.dispose()
  }
})

test('fetchLoops does not short-circuit on non-repopt gateway that only has project_role_mixes when hub gateway has loops', async () => {
  const prevState = host.state
  const prevActive = host.activeConnectionId
  host.activeConnectionId = () => 'local-mac'
  host.state = {
    gateways: { get: () => [{ id: 'local-mac' }, { id: 'hermes-hub' }] }
  }
  const store = m.createStore({
    rest: async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local-mac'
      if (gw === 'local-mac') {
        return {
          available: false,
          cp_available: true,
          loops: [],
          project_role_mixes: [{ lane: 'babybear', has_loop: false, totals: { runs: 10, active_minutes: 30, tokens: 1000, cost_usd: 1 }, by_role: [{ role: 'builder', runs: 10 }] }]
        }
      }
      return SAMPLE_LOOPS
    }
  })
  try {
    const data = await store.fetchLoops()
    assert.equal(data.available, true)
    assert.equal(data.loops.length, SAMPLE_LOOPS.loops.length)
    assert.equal(data.project_role_mixes[0].has_loop, true)
    assert.equal(store.$loopsGateway.get(), 'hermes-hub')
  } finally {
    store.dispose()
    host.state = prevState
    host.activeConnectionId = prevActive
  }
})

test('fetchLoops preserves primary gateway timeout/5xx error instead of overwriting with fallback 404', async () => {
  const prevState = host.state
  const prevActive = host.activeConnectionId
  host.activeConnectionId = () => 'hermes-hub'
  host.state = {
    gateways: { get: () => [{ id: 'hermes-hub' }, { id: 'local-mac' }] }
  }
  const timeoutsSeen = []
  const store = m.createStore({
    rest: async (_path, opts = {}) => {
      timeoutsSeen.push(opts.timeoutMs)
      const gw = opts.connectionId || 'hermes-hub'
      if (gw === 'hermes-hub') throw new Error('Request timed out')
      throw new Error('404: {"detail":"Not Found"}')
    }
  })
  try {
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), 'Request timed out')
    assert.equal(timeoutsSeen.length, 2)
    assert.ok(timeoutsSeen.every(t => t >= 20_000))
  } finally {
    store.dispose()
    host.state = prevState
    host.activeConnectionId = prevActive
  }
})

test('RolePolicyControlBar renders presets, TTL, Custom badge, 5 dials, and store.updateLaneRolePolicy saves via PUT', async () => {
  assert.equal(m.ROLE_COLOR_MAP.manager, '#6366f1')
  assert.equal(m.roleColor('manager'), '#6366f1')

  // Exact parity with Aurora CP & repoptimizer preset dial tables
  const presetMap = Object.fromEntries(m.ROLE_POLICY_PRESETS.map(p => [p.id, p.dials]))
  assert.deepEqual(presetMap, {
    blitz_build: { build: 'high', accelerate: 'high', retro_hygiene: 'med', judge: 'low', discover: 'off' },
    balanced: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' },
    harden_simplify: { build: 'med', accelerate: 'med', retro_hygiene: 'high', judge: 'high', discover: 'off' },
    explore_ideate: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'high' }
  })

  // Aurora CP default balanced policy (discover: 'low') must resolve as Balanced, NOT Custom
  const cpDefault = { preset: 'balanced', dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' } }
  const defaultResolved = m.resolveRolePolicyState(null, cpDefault)
  assert.equal(defaultResolved.activePreset, 'balanced')
  assert.equal(defaultResolved.isCustom, false)
  const defaultBarTree = render(m.RolePolicyControlBar({ lane: 'babybear', policy: null, effectivePolicy: cpDefault }))
  assert.equal(slot(defaultBarTree, 'role-policy-custom-badge').length, 0)
  const defaultBalancedBtn = byAction(defaultBarTree, 'role-policy-preset').find(b => b.props['data-preset'] === 'balanced')
  assert.equal(defaultBalancedBtn.props['aria-pressed'], 'true')

  const savedCalls = []
  const onSave = async (lane, payload) => {
    savedCalls.push({ lane, payload })
    return { ok: true, lane, role_policy: payload }
  }

  // Custom dials trigger Custom badge and render all 5 dials when expanded
  const customPolicy = {
    preset: 'custom',
    dials: { build: 'high', accelerate: 'med', retro_hygiene: 'high', judge: 'low', discover: 'off' }
  }
  const barTree = render(m.RolePolicyControlBar({
    lane: 'babybear',
    policy: customPolicy,
    effectivePolicy: customPolicy,
    onSave,
    defaultExpanded: true
  }))

  const presetBtns = byAction(barTree, 'role-policy-preset')
  assert.deepEqual(presetBtns.map(b => b.props['data-preset']), ['blitz_build', 'balanced', 'harden_simplify', 'explore_ideate'])
  assert.deepEqual(presetBtns.map(b => text(b)), ['Blitz', 'Balanced', 'Harden', 'Explore'])
  assert.equal(slot(barTree, 'role-policy-custom-badge').length, 1)

  const ttlSel = slot(barTree, 'role-policy-ttl')[0]
  assert.deepEqual(ttlSel.props.children.map(o => text(o)), ['Always', '6h', '24h', '72h'])

  const dials = slot(barTree, 'role-policy-dial')
  assert.deepEqual(dials.map(d => d.props['data-dial']), ['build', 'accelerate', 'retro_hygiene', 'judge', 'discover'])
  assert.match(text(dials[2]), /Retro & Hygiene.*Commit cadence \(Off\/15\/10\/5\)/)
  assert.match(text(dials[4]), /Discover.*proposals cap \(0\/10\/20\/30%\)/)

  // Clicking Blitz preset sends only preset (omits dials so Aurora CP is canonical expander)
  presetBtns[0].props.onClick()
  assert.equal(savedCalls[0].lane, 'babybear')
  assert.deepEqual(savedCalls[0].payload, { preset: 'blitz_build' })

  // Clicking a dial level saves updated dials
  const discoverHigh = all(barTree, n => n.props && n.props['data-action'] === 'role-policy-dial-level' && n.props['data-dial'] === 'discover' && n.props['data-level'] === 'high')[0]
  discoverHigh.props.onClick()
  assert.equal(savedCalls[1].lane, 'babybear')
  assert.equal(savedCalls[1].payload.dials.discover, 'high')

  // Clicking Reset to Default sends clear: true
  byAction(barTree, 'role-policy-reset')[0].props.onClick()
  assert.deepEqual(savedCalls[2], { lane: 'babybear', payload: { clear: true } })

  // Store updateLaneRolePolicy calls PUT /loops/lanes/{lane}/role-policy and patches state
  const restCalls = []
  const updatedPolicy = {
    preset: 'harden_simplify',
    dials: { ...presetMap.harden_simplify }
  }
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops/lanes/babybear/role-policy') {
        return {
          ok: true,
          lane: 'babybear',
          role_policy: updatedPolicy,
          effective_role_policy: updatedPolicy,
          role_policy_set_by: 'david:inbox-ui',
          role_policy_set_at: '2026-12-05T05:00:00Z',
          role_policy_expires_at: null
        }
      }
      if (path === '/loops') {
        return {
          ...SAMPLE_LOOPS,
          project_role_mixes: SAMPLE_LOOPS.project_role_mixes.map(p =>
            p.lane === 'babybear' ? { ...p, role_policy: updatedPolicy, effective_role_policy: updatedPolicy } : p
          )
        }
      }
      return SAMPLE_VIEW
    }
  })
  try {
    store.$loopsData.set({ ...SAMPLE_LOOPS })
    store.$loopViewByLane.set({ babybear: structuredClone(SAMPLE_VIEW) })
    await store.updateLaneRolePolicy('babybear', { preset: 'harden_simplify' })
    const putCall = restCalls.find(c => c.path === '/loops/lanes/babybear/role-policy' && c.method === 'PUT')
    assert.ok(putCall, 'expected PUT /loops/lanes/babybear/role-policy')
    assert.deepEqual(putCall.body, { preset: 'harden_simplify' })
    const patchedProj = store.$loopsData.get().project_role_mixes.find(p => p.lane === 'babybear')
    assert.equal(patchedProj.effective_role_policy.preset, 'harden_simplify')
    const patchedViewRr = store.$loopViewByLane.get().babybear.telemetry.rolesAndRoi
    assert.equal(patchedViewRr.effective_role_policy.preset, 'harden_simplify')
  } finally {
    store.dispose()
  }
})

test('RoleRoiStrip renders judge catch rate, signed retro LOC, proposals/friction deltas, integrates into ProjectWorkMixPanel, and hides when empty', () => {
  // Empty / absent / all-zero role_roi renders nothing
  assert.equal(render(m.RoleRoiStrip({ roleRoi: null })), null)
  assert.equal(render(m.RoleRoiStrip({ roleRoi: {} })), null)
  assert.equal(
    render(m.RoleRoiStrip({
      roleRoi: {
        judge: { reviews_total: 0, revisions_requested: 0, catch_rate_pct: null },
        retro: { cards_done: 0, net_loc_delta: null },
        scout: { proposals_total: 0, proposals_shipped: 0, ship_rate_pct: null, friction_runs_24h: 0, friction_delta_pct: null }
      }
    })),
    null
  )

  // Full Aurora CP role_roi payload: Judge catch, Retro negative LOC (emerald), Scout proposals + negative friction delta (green)
  const fullRoi = {
    judge: { reviews_total: 8, revisions_requested: 3, catch_rate_pct: 37.5 },
    retro: { cards_done: 4, net_loc_delta: -42 },
    scout: {
      proposals_total: 5,
      proposals_shipped: 3,
      ship_rate_pct: 60.0,
      friction_runs_24h: 4,
      friction_runs_prev_24h: 8,
      friction_delta_pct: -50.0
    }
  }
  const fullTree = render(m.RoleRoiStrip({ roleRoi: fullRoi, compact: true }))
  const pills = slot(fullTree, 'role-roi-pill')
  assert.equal(pills.length, 3)
  assert.equal(text(pills[0]), 'Judge catch: 37.5% (3/8)')
  assert.equal(text(pills[1]), 'Retro: -42 LOC · 4 done')
  assert.equal(pills[1].props.style.color, '#10b981')
  assert.match(text(pills[2]), /Proposals: 3\/5 \(60%\)/)
  assert.match(text(pills[2]), /24h friction: 4 \(-50%\)/)
  const frictionSpan = all(pills[2], n => n.props && n.props['data-roi-part'] === 'friction')[0]
  assert.equal(frictionSpan.props.style.color, '#10b981')

  // Positive LOC (amber), null net_loc_delta fallback, and positive friction delta (amber/red)
  const posTree = render(m.RoleRoiStrip({
    roleRoi: {
      retro: { cards_done: 2, net_loc_delta: 18 },
      scout: { friction_runs_24h: 9, friction_delta_pct: 50.0 }
    }
  }))
  const posPills = slot(posTree, 'role-roi-pill')
  assert.equal(posPills.length, 2)
  assert.equal(text(posPills[0]), 'Retro: +18 LOC · 2 done')
  assert.equal(posPills[0].props.style.color, '#f59e0b')
  assert.equal(text(posPills[1]), '24h friction: 9 (+50%)')
  assert.equal(posPills[1].props.style.color, '#ef4444')

  const nullLocTree = render(m.RoleRoiStrip({
    roleRoi: { retro: { cards_done: 3, net_loc_delta: null } }
  }))
  assert.equal(text(slot(nullLocTree, 'role-roi-pill')[0]), 'Retro: 3 done')
})

test('fetchLoops stores live role_policy_presets from CP and RolePolicyControlBar uses them over built-in defaults', async () => {
  const cpPresets = {
    blitz_build: { build: 'high', accelerate: 'high', retro_hygiene: 'off', judge: 'low', discover: 'off' },
    balanced: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' },
    turbo_ship: { build: 'high', accelerate: 'high', retro_hygiene: 'off', judge: 'off', discover: 'off' }
  }
  const savedCalls = []
  const store = m.createStore({
    rest: async (path, opts) => {
      if (path === '/loops') {
        return {
          ...SAMPLE_LOOPS,
          role_policy_presets: cpPresets
        }
      }
      if (path.startsWith('/loops/lanes/') && opts?.method === 'PUT') {
        savedCalls.push({ path, body: opts.body })
        return { ok: true, lane: 'babybear', role_policy: opts.body }
      }
      return {}
    },
    getConnectionId: () => 'gw-hub'
  })

  try {
    const data = await store.fetchLoops()
    assert.deepEqual(data.role_policy_presets, cpPresets)
    assert.deepEqual(data.rolePolicyPresets, cpPresets)

    // RolePolicyControlBar uses live CP presets (including custom 'turbo_ship' and updated 'blitz_build' dials)
    const bar = render(m.RolePolicyControlBar({
      lane: 'babybear',
      rolePolicyPresets: data.rolePolicyPresets,
      policy: { preset: 'turbo_ship', dials: cpPresets.turbo_ship },
      effectivePolicy: { preset: 'turbo_ship', dials: cpPresets.turbo_ship },
      onSave: (lane, payload) => store.updateLaneRolePolicy(lane, payload),
      defaultExpanded: true
    }))
    const presetBtns = byAction(bar, 'role-policy-preset')
    assert.deepEqual(presetBtns.map(b => b.props['data-preset']), ['blitz_build', 'balanced', 'turbo_ship'])
    assert.equal(text(presetBtns[2]), 'Turbo Ship')
    assert.equal(presetBtns[2].props['aria-pressed'], 'true')
    // Not marked Custom because turbo_ship matches a live CP preset
    assert.equal(slot(bar, 'role-policy-custom-badge').length, 0)

    // Clicking live preset sends preset id to PUT /loops/lanes/babybear/role-policy
    presetBtns[2].props.onClick()
    await new Promise(r => setTimeout(r, 0))
    assert.equal(savedCalls.length, 1)
    assert.equal(savedCalls[0].body.preset, 'turbo_ship')

    // Fallback: when role_policy_presets is omitted/null, built-in ROLE_POLICY_PRESETS are rendered
    const fallbackBar = render(m.RolePolicyControlBar({
      lane: 'babybear',
      rolePolicyPresets: null,
      policy: null,
      effectivePolicy: null
    }))
    const fbBtns = byAction(fallbackBar, 'role-policy-preset')
    assert.deepEqual(
      fbBtns.map(b => b.props['data-preset']),
      m.ROLE_POLICY_PRESETS.map(p => p.id)
    )
  } finally {
    store.dispose()
  }
})

test('Portfolio table renders fixed traffic-light Status column and updates Throughput KPI + burnup filter across time windows', async () => {
  const now = 1_800_000_000_000
  const HOUR = 3_600_000
  const DAY = 86_400_000
  const stampedBurn = [
    { t: now - 25 * DAY, label: 'D-25', scope: 10, done: 1, rem: 9 },
    { t: now - 5 * DAY, label: 'D-5', scope: 50, done: 20, rem: 30 },
    { t: now - 12 * HOUR, label: 'H-12', scope: 80, done: 40, rem: 40 },
    { t: now - 30 * 60_000, label: 'M-30', scope: 100, done: 60, rem: 40 },
    { t: now, label: 'Now', scope: 100, done: 65, rem: 35 }
  ]
  assert.equal(m.filterBurnSeriesByWindow(stampedBurn, '1h').length, 2)
  assert.equal(m.filterBurnSeriesByWindow(stampedBurn, '1d').length, 3)
  assert.equal(m.filterBurnSeriesByWindow(stampedBurn, '7d').length, 4)
  assert.equal(m.filterBurnSeriesByWindow(stampedBurn, '30d').length, 5)
  // Unsorted input is sorted ascending and null/empty/boolean t values are not coerced to epoch 0
  const reversed = [...stampedBurn].reverse()
  assert.deepEqual(m.filterBurnSeriesByWindow(reversed, '1h').map(p => p.label), ['M-30', 'Now'])
  const nullStamped = [
    { t: null, label: 'A', scope: 10, done: 2, rem: 8 },
    { t: '', label: 'B', scope: 10, done: 5, rem: 5 },
    { t: false, label: 'C', scope: 10, done: 8, rem: 2 }
  ]
  assert.equal(m.filterBurnSeriesByWindow(nullStamped, '1h').length, 3)

  const makePayload = win => ({
    ...SAMPLE_LOOPS,
    window: win,
    role_mix: {
      ...SAMPLE_LOOPS.role_mix,
      totals: win === '1h'
        ? { runs: 14, active_minutes: 45, tokens: 1_200_000, cost_usd: 1.8 }
        : SAMPLE_LOOPS.role_mix.totals,
      series: [
        { bucket: 0, runs: win === '1h' ? 4 : 40, active_minutes: win === '1h' ? 15 : 200, tokens: 500_000, cost_usd: 0.6 },
        { bucket: 1, runs: win === '1h' ? 10 : 80, active_minutes: win === '1h' ? 30 : 400, tokens: 700_000, cost_usd: 1.2 }
      ]
    },
    factory_share: {
      window: win,
      hermes_minutes: win === '1h' ? 15 : 180,
      product_minutes: win === '1h' ? 30 : 420,
      default_minutes: 0,
      total_minutes: win === '1h' ? 45 : 600,
      hermes_runs: win === '1h' ? 4 : 36,
      product_runs: win === '1h' ? 10 : 84,
      default_runs: 0,
      total_runs: win === '1h' ? 14 : 120,
      hermes_pct: win === '1h' ? 33.3 : 30.0,
      product_pct: win === '1h' ? 66.7 : 70.0,
      default_pct: 0.0
    },
    loops: [
      ...SAMPLE_LOOPS.loops,
      {
        lane: 'idle-blocked',
        repo_name: 'idle-blocked',
        done: 4,
        total: 10,
        pct: 40,
        running: 0,
        blocked: 3,
        max_concurrent_runs: 4,
        status: 'active'
      }
    ]
  })

  const store = m.createStore({
    rest: async path => (path.includes('window=1h') ? makePayload('1h') : makePayload('7d'))
  })

  try {
    await store.fetchLoops()
    const tree7d = render(m.LoopsPage({ store }))

    // Header has separate Project + Status columns
    const hdr = slot(tree7d, 'loops-portfolio-header')[0]
    const hdrLabels = hdr.props.children.map(c => text(c))
    assert.equal(hdrLabels[0], 'Project')
    assert.equal(hdrLabels[1], 'Status')
    assert.equal(hdrLabels.length, 11)

    // Traffic-light status tones: red (throttled), yellow (no lane, blocked), green (running, lane)
    const rows = slot(tree7d, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))
    const statusOf = lane => {
      const cell = slot(byLane[lane], 'project-status-cell')[0]
      const pill = cell.props.children
      return { tone: pill.props['data-status-tone'], label: text(pill) }
    }
    assert.deepEqual(statusOf('babybear'), { tone: 'red', label: 'throttled' })
    assert.deepEqual(statusOf('unreg-repo'), { tone: 'yellow', label: 'no lane' })
    assert.deepEqual(statusOf('idle-blocked'), { tone: 'yellow', label: 'blocked' })
    assert.deepEqual(statusOf('healthy-prose'), { tone: 'green', label: 'running' })
    assert.deepEqual(statusOf('hermes'), { tone: 'green', label: 'lane' })

    // Throughput KPI reflects 7d window + inline sparkline
    const kpi7d = slot(tree7d, 'portfolio-kpi-throughput')[0]
    assert.equal(kpi7d.props['data-window'], '7d')
    assert.match(text(kpi7d), /Throughput \(7d\).*120 runs · 10h/)
    assert.equal(slot(kpi7d, 'role-mix-sparkline').length, 1)

    // Switching window to 1h updates Throughput KPI headline + data-window
    await store.setLoopsWindow('1h')
    const tree1h = render(m.LoopsPage({ store }))
    const kpi1h = slot(tree1h, 'portfolio-kpi-throughput')[0]
    assert.equal(kpi1h.props['data-window'], '1h')
    assert.match(text(kpi1h), /Throughput \(1h\).*14 runs · 45m/)

    // Factory (Hermes) Share KPI renders when project_role_mixes has hermes + product lanes
    const shareKpi = slot(tree7d, 'portfolio-kpi-factory-share')[0]
    assert.ok(shareKpi, 'Expected portfolio-kpi-factory-share KPI card')
    assert.equal(shareKpi.props['data-window'], '7d')
    assert.match(text(shareKpi), /Hermes Share \(7d\).*Hermes · .*Product/)
  } finally {
    store.dispose()
  }
})

test('isHumanConcurrencyPin and LoopsPage render human pin badge for david and hide it for repopt: / repo-manager:', async () => {
  // Unit assertions on helper
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 12, max_concurrent_runs_set_by: 'david' }), true)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 0, max_concurrent_runs_set_by: 'david' }), true)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 1, max_concurrent_runs_set_by: 'repopt:watch-main' }), false)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 6, max_concurrent_runs_set_by: 'repo-manager:coglet' }), false)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 12, max_concurrent_runs_set_by: '' }), false)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: 12, max_concurrent_runs_set_by: null }), false)
  assert.equal(m.isHumanConcurrencyPin({ max_concurrent_runs: null, max_concurrent_runs_set_by: 'david' }), false)
  assert.equal(m.isHumanConcurrencyPin(null), false)

  const futureExpiry = new Date(Date.now() + 2 * 3600_000).toISOString()
  const payload = {
    ...SAMPLE_LOOPS,
    project_role_mixes: [
      {
        ...SAMPLE_LOOPS.project_role_mixes[0],
        lane: 'babybear',
        max_concurrent_runs: 12,
        max_concurrent_runs_set_by: 'david',
        max_concurrent_runs_reason: 'burst for release',
        max_concurrent_runs_expires_at: null
      },
      {
        ...SAMPLE_LOOPS.project_role_mixes[1],
        lane: 'hermes',
        max_concurrent_runs: 8,
        max_concurrent_runs_set_by: 'david',
        max_concurrent_runs_reason: 'temporary override',
        max_concurrent_runs_expires_at: futureExpiry
      },
      {
        lane: 'watch-throttled',
        title: 'watch-throttled',
        has_loop: false,
        status: 'active',
        window_days: 7,
        max_concurrent_runs: 1,
        max_concurrent_runs_set_by: 'repopt:watch-main',
        max_concurrent_runs_reason: 'red_main_cap=1',
        max_concurrent_runs_expires_at: null,
        totals: { runs: 10, active_minutes: 30, tokens: 1_000_000, cost_usd: 1.0 },
        by_role: [{ role: 'builder', runs: 10, active_minutes: 30, tokens: 1_000_000, cost_usd: 1.0, time_pct: 100, tokens_pct: 100, cost_pct: 100 }]
      },
      {
        lane: 'coglet',
        title: 'coglet',
        has_loop: false,
        status: 'active',
        window_days: 7,
        max_concurrent_runs: 6,
        max_concurrent_runs_set_by: 'repo-manager:coglet',
        max_concurrent_runs_reason: 'auto scale',
        max_concurrent_runs_expires_at: null,
        totals: { runs: 8, active_minutes: 20, tokens: 500_000, cost_usd: 0.5 },
        by_role: [{ role: 'builder', runs: 8, active_minutes: 20, tokens: 500_000, cost_usd: 0.5, time_pct: 100, tokens_pct: 100, cost_pct: 100 }]
      }
    ]
  }

  const store = m.createStore({ rest: async () => payload })
  try {
    await store.fetchLoops()
    const tree = render(m.LoopsPage({ store }))
    const rows = slot(tree, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))

    const bbBadges = slot(byLane.babybear, 'human-concurrency-pin-badge')
    assert.equal(bbBadges.length, 1)
    assert.equal(text(bbBadges[0]), 'pin 12 (no TTL)')
    assert.match(bbBadges[0].props.title, /Pinned: 12 by david · watch-main paused \(no TTL\)/)
    assert.equal(bbBadges[0].props.style.color, '#f59e0b')

    const hermesBadges = slot(byLane.hermes, 'human-concurrency-pin-badge')
    assert.equal(hermesBadges.length, 1)
    assert.match(text(hermesBadges[0]), /^pin 8 \(\d+[mhd]\)$/)
    assert.match(hermesBadges[0].props.title, /Pinned: 8 by david · watch-main paused \(expires in \d+[mhd]\)/)

    assert.equal(slot(byLane['watch-throttled'], 'human-concurrency-pin-badge').length, 0)
    assert.equal(slot(byLane.coglet, 'human-concurrency-pin-badge').length, 0)
  } finally {
    store.dispose()
  }
})

test('Aurora-only lanes and uncapped loops display live counts and roll into Live Execution KPI', async () => {
  const payload = {
    available: true,
    cp_available: true,
    window: '7d',
    loops: [
      {
        lane: 'babybear',
        repo_name: 'babybear',
        done: 40,
        total: 50,
        pct: 80,
        running: 9,
        scheduled: 2,
        blocked: 10,
        max_concurrent_runs: 16,
        status: 'active'
      },
      {
        lane: 'hermes',
        repo_name: 'daveey-hermes',
        done: 853,
        total: 881,
        pct: 97,
        running: 5,
        scheduled: 2,
        blocked: 21,
        max_concurrent_runs: null,
        status: 'active'
      },
      {
        lane: 'zero-capped',
        repo_name: 'zero-capped',
        done: 2,
        total: 5,
        pct: 40,
        running: 1,
        scheduled: 0,
        blocked: 0,
        max_concurrent_runs: 0,
        status: 'active'
      },
      {
        lane: 'unlinked-loop',
        repo_name: 'unlinked-loop',
        done: 0,
        total: 4,
        pct: 0,
        running: 0,
        scheduled: 0,
        blocked: 0,
        max_concurrent_runs: null,
        status: 'missing_lane'
      }
    ],
    lanes_without_loop: [
      // Duplicate of a configured loop must not double-count KPIs
      { lane: 'babybear', name: 'babybear', running: 9, scheduled: 2, blocked: 10, max_concurrent_runs: 16, status: 'active' },
      // Duplicate entries inside lanes_without_loop must not double-count
      { lane: 'default', name: 'default', running: 6, scheduled: 1, blocked: 31, max_concurrent_runs: null, status: 'active' },
      { lane: 'default', name: 'default', running: 6, scheduled: 1, blocked: 31, max_concurrent_runs: null, status: 'active' },
      // Active Aurora-only lane absent from project_role_mixes (e.g. 1h window with no completed runs yet)
      { lane: 'fresh-active', name: 'fresh-active', running: 3, scheduled: 0, blocked: 0, max_concurrent_runs: null, status: 'active' },
      { lane: 'research', name: 'research', running: 0, scheduled: 0, blocked: 0, max_concurrent_runs: null, status: 'active' },
      { lane: 'capped-lane', name: 'capped-lane', running: 2, scheduled: 0, blocked: 0, max_concurrent_runs: 8, status: 'active' }
    ],
    project_role_mixes: [
      { lane: 'babybear', title: 'babybear', has_loop: true, status: 'active', totals: { runs: 100, active_minutes: 300, tokens: 1000, cost_usd: 1 }, by_role: [{ role: 'builder', runs: 100, active_minutes: 300 }] },
      { lane: 'hermes', title: 'hermes', has_loop: true, status: 'active', totals: { runs: 80, active_minutes: 250, tokens: 1000, cost_usd: 1 }, by_role: [{ role: 'builder', runs: 80, active_minutes: 250 }] },
      { lane: 'default', title: 'default', has_loop: false, status: 'active', totals: { runs: 60, active_minutes: 200, tokens: 1000, cost_usd: 1 }, by_role: [{ role: 'builder', runs: 60, active_minutes: 200 }] },
      { lane: 'research', title: 'research', has_loop: false, status: 'active', totals: { runs: 5, active_minutes: 10, tokens: 100, cost_usd: 0 }, by_role: [{ role: 'builder', runs: 5, active_minutes: 10 }] },
      { lane: 'capped-lane', title: 'capped-lane', has_loop: false, status: 'active', totals: { runs: 10, active_minutes: 20, tokens: 100, cost_usd: 0 }, by_role: [{ role: 'builder', runs: 10, active_minutes: 20 }] }
    ]
  }

  const store = m.createStore({ rest: async () => payload })
  try {
    await store.fetchLoops()
    const tree = render(m.LoopsPage({ store }))
    const kpiExec = text(slot(tree, 'portfolio-kpi-execution')[0])
    // 9 (babybear) + 5 (hermes) + 1 (zero-capped) + 6 (default) + 3 (fresh-active) + 2 (capped-lane) = 26 active out of 16 + 0 + 8 = 24 capped slots
    assert.match(kpiExec, /26\/24 active/)
    // scheduled: 2 + 2 + 1 = 5; blocked: 10 + 21 + 31 = 62
    assert.match(kpiExec, /5 scheduled · 62 blocked/)

    const rows = slot(tree, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))
    assert.equal(text(slot(byLane.babybear, 'project-live-cell')[0]), '9/16↻')
    assert.equal(text(slot(byLane.hermes, 'project-live-cell')[0]), '5↻')
    assert.equal(slot(byLane.hermes, 'project-status-badge')[0].props.title, '5 active')
    assert.equal(text(slot(byLane['zero-capped'], 'project-live-cell')[0]), '1/0↻')
    assert.equal(slot(byLane['zero-capped'], 'loop-throttled-badge').length, 1)
    assert.equal(text(slot(byLane['unlinked-loop'], 'project-live-cell')[0]), '—')
    assert.equal(text(slot(byLane.default, 'project-live-cell')[0]), '6↻')
    assert.equal(text(slot(byLane.default, 'project-lane-badge')[0]), 'running')
    assert.ok(byLane['fresh-active'], 'active Aurora-only lane absent from project_role_mixes still renders a row')
    assert.equal(text(slot(byLane['fresh-active'], 'project-live-cell')[0]), '3↻')
    assert.equal(text(slot(byLane['capped-lane'], 'project-live-cell')[0]), '2/8↻')
    assert.equal(text(slot(byLane.research, 'project-live-cell')[0]), '—')
    assert.equal(text(slot(byLane.research, 'project-lane-badge')[0]), 'lane')
  } finally {
    store.dispose()
  }

  // All-uncapped payload formats KPI as "N active" rather than "N/0 active"
  const uncappedStore = m.createStore({
    rest: async () => ({
      available: true,
      cp_available: true,
      window: '7d',
      loops: [{ lane: 'hermes', done: 10, total: 12, pct: 83, running: 4, scheduled: 0, blocked: 0, max_concurrent_runs: null, status: 'active' }],
      lanes_without_loop: [{ lane: 'default', running: 2, scheduled: 0, blocked: 0, max_concurrent_runs: null, status: 'active' }],
      project_role_mixes: []
    })
  })
  try {
    await uncappedStore.fetchLoops()
    const tree = render(m.LoopsPage({ store: uncappedStore }))
    const kpiExec = text(slot(tree, 'portfolio-kpi-execution')[0])
    assert.match(kpiExec, /Live Execution6 active/)
    assert.doesNotMatch(kpiExec, /6\/0 active/)
  } finally {
    uncappedStore.dispose()
  }
})

test('LoopsPage renders loops-health-banner on stalled/failing health, hides when healthy, and renders per-row loop-heartbeat-pills', async () => {
  // 1. Healthy payload: banner hidden, per-row heartbeat pills show OK states
  const healthyStore = m.createStore({
    rest: async () => ({
      available: true,
      cp_available: true,
      window: '7d',
      system_health: {
        gateway: { service: 'hermes-gateway.service', active_state: 'active', sub_state: 'running', n_restarts: 0, crash_looping: false, degraded: false },
        watch_main: { present: true, age_s: 120, stale: false, lanes: {} },
        degraded_count: 0,
        alerts: []
      },
      loops: [
        {
          lane: 'babybear',
          repo_name: 'babybear',
          done: 40,
          total: 100,
          pct: 40,
          running: 4,
          max_concurrent_runs: 8,
          status: 'active',
          health: {
            manager: {
              job_id: 'job-bb',
              enabled: true,
              interval_minutes: 120,
              last_status: 'ok',
              last_run_age_s: 1080,
              last_success_age_s: 1080,
              last_error: null,
              consecutive_failures: 0,
              stale: false
            },
            watch_main: {
              ok: true,
              action: 'steady',
              main_state: 'green',
              error: null,
              consecutive_errors: 0,
              age_s: 120,
              stale: false
            },
            stalled: false,
            status: 'ok'
          }
        }
      ],
      project_role_mixes: []
    })
  })
  try {
    await healthyStore.fetchLoops()
    const tree = render(m.LoopsPage({ store: healthyStore }))
    assert.equal(slot(tree, 'loops-health-banner').length, 0)
    const pillsWrap = slot(tree, 'loop-heartbeat-pills')
    assert.equal(pillsWrap.length, 1)
    const mgrPill = slot(pillsWrap[0], 'heartbeat-pill-manager')[0]
    const wmPill = slot(pillsWrap[0], 'heartbeat-pill-watch-main')[0]
    assert.equal(mgrPill.props['data-health-state'], 'ok')
    assert.equal(text(mgrPill), 'mgr 18m')
    assert.match(mgrPill.props.title, /Mgr: OK 18m ago/)
    assert.equal(wmPill.props['data-health-state'], 'ok')
    assert.equal(text(wmPill), 'ci 2m')
    assert.match(wmPill.props.title, /CI Guard: OK 2m ago/)
  } finally {
    healthyStore.dispose()
  }

  // 2. Degraded payload: banner visible with gateway + manager + watch-main alerts, per-row FAIL/ERR/STALE pills
  const degradedStore = m.createStore({
    rest: async () => ({
      available: true,
      cp_available: true,
      window: '7d',
      system_health: {
        gateway: { service: 'hermes-gateway.service', active_state: 'active', sub_state: 'running', n_restarts: 7, uptime_s: 25, crash_looping: true, degraded: true },
        watch_main: { present: true, age_s: 900, stale: true, lanes: {} },
        degraded_count: 3,
        alerts: [
          { id: 'gateway', severity: 'error', source: 'gateway', lane: null, title: 'hermes-gateway.service crash-looping', detail: 'state=active/running, restarts=7, uptime=25s' },
          { id: 'manager:babybear', severity: 'error', source: 'manager', lane: 'babybear', title: 'repo-manager-babybear failing (x3) · 6h stale', detail: 'Subscription quota unavailable' },
          { id: 'watch-main:hermes', severity: 'warn', source: 'watch_main', lane: 'hermes', title: 'watch-main stale on hermes', detail: 'last run 15m ago (>10m)' }
        ]
      },
      loops: [
        {
          lane: 'babybear',
          repo_name: 'babybear',
          done: 40,
          total: 100,
          pct: 40,
          running: 0,
          max_concurrent_runs: 8,
          status: 'active',
          health: {
            manager: {
              job_id: 'job-bb',
              enabled: true,
              interval_minutes: 120,
              last_status: 'error',
              last_run_age_s: 3600,
              last_success_age_s: 21600,
              last_error: 'Subscription quota unavailable',
              consecutive_failures: 3,
              stale: true
            },
            watch_main: {
              ok: false,
              action: 'error',
              main_state: 'unknown',
              error: 'gh api rate limit exceeded',
              consecutive_errors: 1,
              age_s: 120,
              stale: false
            },
            stalled: true,
            status: 'error'
          }
        },
        {
          lane: 'hermes',
          repo_name: 'hermes',
          done: 10,
          total: 20,
          pct: 50,
          running: 1,
          max_concurrent_runs: 4,
          status: 'active',
          health: {
            manager: null,
            watch_main: {
              ok: true,
              action: 'steady',
              main_state: 'green',
              error: null,
              consecutive_errors: 0,
              age_s: 900,
              stale: true
            },
            stalled: true,
            status: 'warn'
          }
        }
      ],
      project_role_mixes: []
    })
  })
  const hookSlots = []
  let hookCursor = 0
  const renderStateful = fn => {
    hookCursor = 0
    globalThis.__useState = init => {
      const idx = hookCursor++
      if (!(idx in hookSlots)) hookSlots[idx] = typeof init === 'function' ? init() : init
      const set = next => {
        hookSlots[idx] = typeof next === 'function' ? next(hookSlots[idx]) : next
      }
      return [hookSlots[idx], set]
    }
    try {
      return render(fn())
    } finally {
      globalThis.__useState = undefined
    }
  }
  const prevGetSelection = globalThis.getSelection
  try {
    await degradedStore.fetchLoops()
    // Starts minimized on a single line
    let tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    let banners = slot(tree, 'loops-health-banner')
    assert.equal(banners.length, 1)
    assert.equal(banners[0].props['data-severity'], 'error')
    assert.equal(banners[0].props['data-minimized'], 'true')
    const toggleBtnMin = byAction(banners[0], 'toggle-health-banner')
    assert.equal(toggleBtnMin.length, 1)
    assert.equal(toggleBtnMin[0].props['aria-expanded'], 'false')
    assert.equal(slot(banners[0], 'loops-health-alert-item').length, 0)
    const inlineSummary = slot(banners[0], 'loops-health-inline-summary')
    assert.equal(inlineSummary.length, 1)
    assert.equal(inlineSummary[0].props.style.whiteSpace, 'nowrap')
    assert.equal(inlineSummary[0].props.style.overflow, 'hidden')
    assert.equal(inlineSummary[0].props.style.textOverflow, 'ellipsis')
    assert.match(text(inlineSummary[0]), /hermes-gateway\.service crash-looping · repo-manager-babybear failing \(x3\) · 6h stale · watch-main stale on hermes/)
    assert.match(banners[0].props.title, /Subscription quota unavailable/)

    // Click minimized banner -> expands full multi-line alert list
    banners[0].props.onClick()
    tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'false')
    const toggleBtnExp = byAction(banners[0], 'toggle-health-banner')
    assert.equal(toggleBtnExp.length, 1)
    assert.equal(toggleBtnExp[0].props['aria-expanded'], 'true')
    assert.equal(slot(banners[0], 'loops-health-inline-summary').length, 0)
    assert.match(text(banners[0]), /hermes-gateway\.service crash-looping/)
    assert.match(text(banners[0]), /Subscription quota unavailable/)
    assert.match(text(banners[0]), /watch-main stale on hermes/)
    assert.equal(slot(banners[0], 'loops-health-alert-item').length, 3)

    // Drag-selecting error text inside expanded banner must not accidentally collapse it
    globalThis.getSelection = () => 'Subscription quota unavailable'
    banners[0].props.onClick()
    tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'false')

    // Click expanded banner (with no text selection) -> collapses back to single line
    globalThis.getSelection = () => ''
    banners[0].props.onClick()
    tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'true')
    assert.equal(slot(banners[0], 'loops-health-alert-item').length, 0)
    assert.equal(slot(banners[0], 'loops-health-inline-summary').length, 1)

    // Header toggle button also expands and collapses cleanly without double-toggling
    byAction(banners[0], 'toggle-health-banner')[0].props.onClick({ stopPropagation() {} })
    tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'false')
    byAction(banners[0], 'toggle-health-banner')[0].props.onClick({ stopPropagation() {} })
    tree = renderStateful(() => m.LoopsPage({ store: degradedStore }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'true')

    const rows = slot(tree, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))

    const bbMgr = slot(byLane.babybear, 'heartbeat-pill-manager')[0]
    assert.equal(bbMgr.props['data-health-state'], 'error')
    assert.equal(text(bbMgr), 'mgr FAIL x3 · 6h')
    assert.match(bbMgr.props.title, /Mgr: FAIL x3 · 6h stale/)
    assert.match(bbMgr.props.title, /Subscription quota unavailable/)

    const bbWm = slot(byLane.babybear, 'heartbeat-pill-watch-main')[0]
    assert.equal(bbWm.props['data-health-state'], 'error')
    assert.equal(text(bbWm), 'ci ERR')
    assert.match(bbWm.props.title, /CI Guard: ERR/)
    assert.match(bbWm.props.title, /gh api rate limit exceeded/)

    const hermesWm = slot(byLane.hermes, 'heartbeat-pill-watch-main')[0]
    assert.equal(hermesWm.props['data-health-state'], 'warn')
    assert.match(text(hermesWm), /ci stale/)
    assert.match(hermesWm.props.title, /CI Guard: STALE/)
  } finally {
    globalThis.getSelection = prevGetSelection
    degradedStore.dispose()
  }
})

test('LoopsPage renders fleet-saturation-bar with utilization thresholds and per-row loop-starved-pill / loop-burst-pill', async () => {
  // 1. Amber (<50%) with starved + red-main badges and per-row STARVED / BURST pills
  const amberStore = m.createStore({
    rest: async () => ({
      available: true,
      cp_available: true,
      window: '7d',
      fleet_saturation: {
        active_runs: 7,
        ready_cards: 4,
        total_cap: 20,
        utilization_pct: 35.0,
        starved_lanes: ['alpha'],
        throttled_lanes: ['gamma']
      },
      loops: [
        {
          lane: 'alpha',
          repo_name: 'alpha-repo',
          done: 5,
          total: 10,
          pct: 50,
          running: 1,
          ready: 0,
          max_concurrent_runs: 4,
          status: 'active',
          saturation: {
            running: 1,
            ready: 0,
            cap: 4,
            min_active_runs: 2,
            research_cap: 2,
            starved: true,
            tier: 'ideate',
            burst_active: false
          }
        },
        {
          lane: 'beta',
          repo_name: 'beta-repo',
          done: 8,
          total: 10,
          pct: 80,
          running: 6,
          ready: 2,
          max_concurrent_runs: 8,
          status: 'active',
          saturation: {
            running: 6,
            ready: 2,
            cap: 8,
            min_active_runs: 2,
            research_cap: 2,
            starved: false,
            tier: 'build',
            burst_active: true
          }
        },
        {
          lane: 'gamma',
          repo_name: 'gamma-repo',
          done: 2,
          total: 10,
          pct: 20,
          running: 0,
          ready: 0,
          max_concurrent_runs: 2,
          status: 'active',
          saturation: {
            running: 0,
            ready: 0,
            cap: 2,
            min_active_runs: 2,
            research_cap: 2,
            starved: false,
            tier: 'fix_main',
            burst_active: false
          }
        }
      ],
      project_role_mixes: []
    })
  })
  try {
    await amberStore.fetchLoops()
    assert.deepEqual(amberStore.$loopsData.get().fleet_saturation.starved_lanes, ['alpha'])
    const tree = render(m.LoopsPage({ store: amberStore }))
    const bars = slot(tree, 'fleet-saturation-bar')
    assert.equal(bars.length, 1)
    assert.equal(bars[0].props['data-tone'], 'amber')
    assert.equal(text(slot(bars[0], 'fleet-saturation-label')[0]), 'Fleet Saturation: 7 / 20 (35%)')
    const fill = slot(bars[0], 'fleet-saturation-fill')[0]
    assert.equal(fill.props.style.background, '#f59e0b')
    assert.equal(fill.props.style.width, '35%')
    assert.equal(slot(bars[0], 'fleet-saturation-starved-badge').length, 0)
    assert.equal(text(slot(bars[0], 'fleet-saturation-throttled-badge')[0]), '1 red-main')
    assert.equal(slot(bars[0], 'fleet-saturate-btn').length, 1)
    assert.equal(text(slot(bars[0], 'fleet-saturate-btn')[0]), 'Saturate')

    const rows = slot(tree, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))

    assert.equal(slot(byLane.alpha, 'loop-starved-pill').length, 0)
    assert.equal(slot(byLane.alpha, 'loop-burst-pill').length, 0)

    const betaBurst = slot(byLane.beta, 'loop-burst-pill')
    assert.equal(betaBurst.length, 1)
    assert.equal(text(betaBurst[0]), 'BURST')
    assert.equal(betaBurst[0].props.style.color, '#06b6d4')
    assert.equal(slot(byLane.beta, 'loop-starved-pill').length, 0)

    assert.equal(slot(byLane.gamma, 'loop-starved-pill').length, 0)
    assert.equal(slot(byLane.gamma, 'loop-burst-pill').length, 0)
  } finally {
    amberStore.dispose()
  }

  // 2. Green (50-85%) and Blue (>85%) color bands, plus hidden when total_cap == 0
  for (const [pct, expectedTone, expectedColor] of [
    [70, 'green', '#22c55e'],
    [92.5, 'blue', '#3b82f6']
  ]) {
    const s = m.createStore({
      rest: async () => ({
        available: true,
        cp_available: true,
        window: '7d',
        fleet_saturation: {
          active_runs: Math.round((pct / 100) * 20),
          ready_cards: 2,
          total_cap: 20,
          utilization_pct: pct,
          starved_lanes: [],
          throttled_lanes: []
        },
        loops: [],
        project_role_mixes: []
      })
    })
    try {
      await s.fetchLoops()
      const tree = render(m.LoopsPage({ store: s }))
      const bar = slot(tree, 'fleet-saturation-bar')[0]
      assert.equal(bar.props['data-tone'], expectedTone)
      assert.equal(slot(bar, 'fleet-saturation-fill')[0].props.style.background, expectedColor)
      assert.equal(slot(bar, 'fleet-saturation-starved-badge').length, 0)
      assert.equal(slot(bar, 'fleet-saturation-throttled-badge').length, 0)
    } finally {
      s.dispose()
    }
  }

  const zeroCapStore = m.createStore({
    rest: async () => ({
      available: true,
      cp_available: true,
      window: '7d',
      fleet_saturation: { active_runs: 2, ready_cards: 0, total_cap: 0, utilization_pct: null, starved_lanes: [], throttled_lanes: [] },
      loops: [],
      project_role_mixes: []
    })
  })
  try {
    await zeroCapStore.fetchLoops()
    const tree = render(m.LoopsPage({ store: zeroCapStore }))
    assert.equal(slot(tree, 'fleet-saturation-bar').length, 0)
  } finally {
    zeroCapStore.dispose()
  }
})

test('Lane detail renders compact layout with pipeline running and PR/CI counts', async () => {
  const store = m.createStore({
    rest: async path => {
      if (path.startsWith('/loops/view')) {
        return {
          version: 2,
          header: {
            title: 'craftmax',
            repo_name: 'craftmax',
            concurrency: { running: 3, max: 4 },
            pipeline: { running: 3, pr_ci: 2, merge_queue: 1, next_up: 4, waiting: 12 },
            lane_paused: false
          },
          active: [
            { id: 'c_pr_obj', title: 'Object PR Card', st: 'running', rc: 2, mr: 5, pr: { number: 2148, url: 'https://github.com/org/repo/pull/2148' } }
          ],
          telemetry: {
            metrics: { done: 176, running: 11, total: 209, cbTrippedCount: 0, rollingEtaDays: 0.7, soakDays: 2 },
            burnSeries: [
              { label: 'T-12h', scope: 209, done: 160, rem: 49 },
              { label: 'Now', scope: 209, done: 176, rem: 33 }
            ],
            groups: [
              { id: 'M0', name: 'M0', done: 15, total: 17 },
              { id: 'M1', name: 'M1', done: 20, total: 22 }
            ],
            cards: []
          }
        }
      }
      return { available: true, cp_available: true, loops: [] }
    }
  })
  try {
    store.openLoopDetail('craftmax', 'progress')
    await store.fetchLoopView('craftmax')
    const tree = render(m.LoopsPage({ store }))
    const liveKpi = slot(tree, 'kpi-live-exec')[0]
    assert.match(text(liveKpi), /3\/4 active/)
    assert.match(text(slot(liveKpi, 'kpi-running-count')[0]), /3 running/)
    assert.match(text(slot(liveKpi, 'kpi-ci-count')[0]), /2 PR\/CI · 1 MQ/)
    const svg = slot(tree, 'loops-burn-svg')[0]
    assert.equal(svg.props.style.height, 76)
    const swimContainer = slot(tree, 'loops-swimlanes')[0]
    const swimGrid = swimContainer.props.children[1]
    assert.equal(swimGrid.props.style.display, 'grid')
    const inflightRow = slot(tree, 'inflight-card-row')[0]
    assert.match(text(inflightRow), /#2148/)
    assert.doesNotMatch(text(inflightRow), /\[object Object\]/)
  } finally {
    store.dispose()
  }
})

test('fetchLoops passes refresh=1 when force is true', async () => {
  const seen = []
  const store = m.createStore({
    rest: async path => {
      seen.push(path)
      return { available: true, cp_available: true, window: '7d', loops: [] }
    }
  })
  try {
    await store.fetchLoops({ force: true })
    await store.fetchLoops({ window: '1d', force: true })
    assert.deepEqual(seen, ['/loops?refresh=1', '/loops?window=1d&refresh=1'])
  } finally {
    store.dispose()
  }
})

test('LoopsPage shows loops-health-banner in header on loop detail and setup pages when alerts exist, and hides when healthy', async () => {
  const alertsPayload = {
    available: true,
    cp_available: true,
    window: '7d',
    system_health: {
      degraded_count: 2,
      alerts: [
        { id: 'manager:babybear', severity: 'error', source: 'manager', lane: 'babybear', title: 'repo-manager-babybear failing (x1) · 1h stale', detail: 'GatewayUnavailableError: Gateway draining: not_ready' },
        { id: 'starved:chromax', severity: 'warn', source: 'saturation', lane: 'chromax', title: 'chromax starved (0+0 < floor 2)', detail: 'running=0, ready=0, floor=2' }
      ]
    },
    loops: [{ lane: 'babybear', repo_name: 'babybear', done: 10, total: 20, pct: 50, running: 1, max_concurrent_runs: 4, status: 'active' }],
    project_role_mixes: []
  }
  const viewPayload = {
    version: 2,
    header: { title: 'babybear', repo_name: 'babybear', concurrency: { running: 1, max: 4 }, lane_paused: false },
    active: [],
    telemetry: { metrics: { done: 10, running: 1, total: 20 }, burnSeries: [], groups: [], cards: [] }
  }
  const store = m.createStore({
    rest: async path => (path.startsWith('/loops/view') ? viewPayload : alertsPayload)
  })
  const hookSlots = []
  let hookCursor = 0
  const renderStateful = fn => {
    hookCursor = 0
    globalThis.__useState = init => {
      const idx = hookCursor++
      if (!(idx in hookSlots)) hookSlots[idx] = typeof init === 'function' ? init() : init
      const set = next => { hookSlots[idx] = typeof next === 'function' ? next(hookSlots[idx]) : next }
      return [hookSlots[idx], set]
    }
    try {
      return render(fn())
    } finally {
      globalThis.__useState = undefined
    }
  }
  try {
    await store.fetchLoops()
    store.openLoopDetail('babybear', 'progress')
    await store.fetchLoopView('babybear')

    // Detail mode: banner renders immediately below loops-detail-topbar, starts minimized
    let tree = renderStateful(() => m.LoopsPage({ store }))
    assert.equal(tree.props['data-mode'], 'detail')
    const topChildren = tree.props.children.filter(Boolean)
    assert.equal(topChildren[0].props['data-slot'], 'loops-detail-topbar')
    assert.equal(topChildren[1].props['data-slot'], 'loops-health-banner')
    let banners = slot(tree, 'loops-health-banner')
    assert.equal(banners.length, 1)
    assert.equal(banners[0].props['data-severity'], 'error')
    assert.equal(banners[0].props['data-minimized'], 'true')
    assert.match(text(banners[0]), /repo-manager-babybear failing/)

    // Clicking banner on detail page expands full alert list
    banners[0].props.onClick()
    tree = renderStateful(() => m.LoopsPage({ store }))
    banners = slot(tree, 'loops-health-banner')
    assert.equal(banners[0].props['data-minimized'], 'false')
    assert.equal(slot(banners[0], 'loops-health-alert-item').length, 2)

    // Setup mode also renders the health banner when alerts exist
    store.openLoopSetup('')
    tree = renderStateful(() => m.LoopsPage({ store }))
    assert.equal(tree.props['data-mode'], 'setup')
    assert.equal(slot(tree, 'loops-health-banner').length, 1)

    // Healthy payload hides banner on detail page
    store.$loopsData.set({ ...alertsPayload, system_health: { degraded_count: 0, alerts: [] } })
    store.openLoopDetail('babybear', 'progress')
    tree = renderStateful(() => m.LoopsPage({ store }))
    assert.equal(tree.props['data-mode'], 'detail')
    assert.equal(slot(tree, 'loops-health-banner').length, 0)
  } finally {
    store.dispose()
  }
})

test('Rich saturation telemetry, [restore_cap=N] burst attribution, one-click Saturate/Refill controls, and Aurora-only lane parity', async () => {
  // 1. Unit helpers for [restore_cap=N] & attribution
  assert.equal(m.parseConcurrencyRestoreCap('saturation_burst: util=0.32 ready=6 [restore_cap=4]'), 4)
  assert.equal(m.parseConcurrencyRestoreCap('no restore tag'), null)

  const humanAttr = m.describeConcurrencyAttribution({
    max_concurrent_runs: 10,
    max_concurrent_runs_set_by: 'david',
    max_concurrent_runs_reason: 'release sprint'
  })
  assert.equal(humanAttr.kind, 'human')
  assert.match(humanAttr.badgeLabel, /Human ceiling: 10 \(david\)/)

  const burstAttr = m.describeConcurrencyAttribution(
    {
      max_concurrent_runs: 8,
      max_concurrent_runs_set_by: 'repopt:saturate',
      max_concurrent_runs_reason: 'saturation_burst: util=0.35 ready=5 [restore_cap=4]'
    },
    { cap: 8, burst_active: true, restore_cap: 4, tier: 'burst_build' }
  )
  assert.equal(burstAttr.kind, 'burst')
  assert.equal(burstAttr.restoreCap, 4)
  assert.equal(burstAttr.badgeLabel, 'BURST 4→8 [restore_cap=4]')
  assert.match(burstAttr.tooltip, /repopt:saturate.*\[restore_cap=4\]/)

  // 2. End-to-end Portfolio + Detail Header + Saturate/Refill loading & store refresh + Aurora-only parity
  const calls = []
  let resolveSaturate = null
  let loopsFetchCount = 0
  let viewFetchCount = 0

  const makeLoopsPayload = (starvedResolved = false) => ({
    available: true,
    cp_available: true,
    window: '7d',
    fleet_saturation: {
      active_runs: starvedResolved ? 12 : 10,
      ready_cards: starvedResolved ? 8 : 5,
      total_cap: 26,
      utilization_pct: starvedResolved ? 46.2 : 38.5,
      starved_lanes: starvedResolved ? [] : ['fix-lane', 'ideate-lane'],
      throttled_lanes: ['fix-lane']
    },
    loops: [
      {
        lane: 'fix-lane',
        repo_name: 'fix-lane',
        done: 5,
        total: 10,
        pct: 50,
        running: 1,
        ready: starvedResolved ? 1 : 0,
        max_concurrent_runs: 1,
        max_concurrent_runs_set_by: 'repopt:watch-main',
        max_concurrent_runs_reason: 'red_main_cap=1 [restore_cap=6]',
        status: 'active',
        saturation: {
          running: 1,
          ready: starvedResolved ? 1 : 0,
          cap: 1,
          utilization_pct: 100.0,
          min_active_runs: 2,
          research_cap: 2,
          starved: !starvedResolved,
          tier: 'fix_main',
          main_state: 'red',
          red_main_research_active: true,
          burst_active: false,
          restore_cap: 6,
          ideas_count: 14,
          proposed_count: 2,
          active_specs_count: 3
        }
      },
      {
        lane: 'burst-lane',
        repo_name: 'burst-lane',
        done: 8,
        total: 12,
        pct: 67,
        running: 6,
        ready: 3,
        max_concurrent_runs: 8,
        max_concurrent_runs_set_by: 'repopt:saturate',
        max_concurrent_runs_reason: 'saturation_burst: util=0.35 ready=5 [restore_cap=4]',
        status: 'active',
        saturation: {
          running: 6,
          ready: 3,
          cap: 8,
          utilization_pct: 75.0,
          min_active_runs: 2,
          research_cap: 2,
          starved: false,
          tier: 'burst_build',
          main_state: 'green',
          red_main_research_active: false,
          burst_active: true,
          restore_cap: 4,
          ideas_count: 9,
          proposed_count: 1,
          active_specs_count: 2
        }
      },
      {
        lane: 'decomp-lane',
        repo_name: 'decomp-lane',
        done: 3,
        total: 10,
        pct: 30,
        running: 1,
        ready: 1,
        max_concurrent_runs: 4,
        status: 'active',
        saturation: {
          running: 1,
          ready: 1,
          cap: 4,
          min_active_runs: 2,
          research_cap: 2,
          starved: false,
          tier: 'decompose',
          burst_active: false,
          ideas_count: 6,
          proposed_count: 0,
          active_specs_count: 4
        }
      },
      {
        lane: 'promote-lane',
        repo_name: 'promote-lane',
        done: 4,
        total: 10,
        pct: 40,
        running: 1,
        ready: 1,
        max_concurrent_runs: 4,
        status: 'active',
        saturation: {
          running: 1,
          ready: 1,
          cap: 4,
          min_active_runs: 2,
          research_cap: 2,
          starved: false,
          tier: 'promote',
          burst_active: false,
          ideas_count: 20,
          proposed_count: 3,
          active_specs_count: 0
        }
      },
      {
        lane: 'ideate-lane',
        repo_name: 'ideate-lane',
        done: 1,
        total: 5,
        pct: 20,
        running: 0,
        ready: starvedResolved ? 2 : 0,
        max_concurrent_runs: 3,
        status: 'active',
        saturation: {
          running: 0,
          ready: starvedResolved ? 2 : 0,
          cap: 3,
          min_active_runs: 2,
          research_cap: 3,
          starved: !starvedResolved,
          tier: 'ideate_research',
          burst_active: false,
          ideas_count: 1,
          proposed_count: 0,
          active_specs_count: 0
        }
      }
    ],
    lanes_without_loop: [
      {
        lane: 'ops-aurora',
        name: 'ops-aurora',
        title: 'Ops Aurora',
        has_loop: false,
        status: 'active',
        running: 3,
        ready: 2,
        scheduled: 1,
        blocked: 0,
        max_concurrent_runs: 6,
        max_concurrent_runs_set_by: 'repopt:saturate',
        max_concurrent_runs_reason: 'saturation_burst: util=0.40 ready=4 [restore_cap=2]',
        saturation: {
          running: 3,
          ready: 2,
          cap: 6,
          utilization_pct: 50.0,
          min_active_runs: 2,
          starved: false,
          floor_met: true,
          burst_active: true,
          restore_cap: 2
        }
      }
    ],
    project_role_mixes: []
  })

  let saturated = false
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      calls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops' || path.startsWith('/loops?')) {
        loopsFetchCount++
        return makeLoopsPayload(saturated)
      }
      if (path.startsWith('/loops/view')) {
        viewFetchCount++
        return {
          ...SAMPLE_VIEW,
          lane_status: 'active',
          header: {
            ...SAMPLE_VIEW.header,
            title: 'Burst Lane',
            repo_name: 'burst-lane',
            concurrency: {
              running: 6,
              max: 8,
              set_by: 'repopt:saturate',
              reason: 'saturation_burst: util=0.35 ready=5 [restore_cap=4]',
              restore_cap: 4,
              burst_active: true
            }
          },
          saturation: {
            running: 6,
            ready: 3,
            cap: 8,
            utilization_pct: 75.0,
            min_active_runs: 2,
            research_cap: 2,
            starved: true,
            tier: 'fix_main',
            main_state: 'red',
            red_main_research_active: true,
            burst_active: true,
            restore_cap: 4,
            ideas_count: 9,
            proposed_count: 1,
            active_specs_count: 2
          }
        }
      }
      if (path === '/loops/saturate') {
        return await new Promise(resolve => {
          resolveSaturate = val => {
            saturated = Boolean(val?.clearStarved)
            resolve({ ok: true, spawned_count: 1, spawned_cards: [{ lane: opts.body?.lane || 'all', tier: 'ideate_research' }] })
          }
        })
      }
      return { ok: true }
    }
  })

  try {
    await store.fetchLoops()
    let tree = render(m.LoopsPage({ store }))
    const rows = slot(tree, 'loop-portfolio-row')
    const byLane = Object.fromEntries(rows.map(r => [r.props['data-lane'], r]))

    // All 5 active cascade tiers rendered cleanly
    assert.equal(text(slot(byLane['fix-lane'], 'loop-tier-pill')[0]), 'fix_main')
    assert.equal(text(slot(byLane['burst-lane'], 'loop-tier-pill')[0]), 'burst_build')
    assert.equal(text(slot(byLane['decomp-lane'], 'loop-tier-pill')[0]), 'decompose')
    assert.equal(text(slot(byLane['promote-lane'], 'loop-tier-pill')[0]), 'promote')
    assert.equal(text(slot(byLane['ideate-lane'], 'loop-tier-pill')[0]), 'ideate_research')

    // Floor, R:<research_cap> (highlighted on red main), and backlog depth (ideas / proposed / active)
    assert.equal(text(slot(byLane['fix-lane'], 'loop-floor-pill')[0]), 'floor 2')
    assert.equal(slot(byLane['fix-lane'], 'loop-floor-pill')[0].props['data-floor-met'], 'false')
    const fixResearchPill = slot(byLane['fix-lane'], 'loop-research-cap-pill')[0]
    assert.equal(text(fixResearchPill), 'R:2')
    assert.equal(fixResearchPill.props['data-red-main'], 'true')
    assert.equal(fixResearchPill.props.style.color, '#14b8a6')
    assert.equal(text(slot(byLane['fix-lane'], 'loop-backlog-pill')[0]), 'backlog 14/2/3')

    const greenResearchPill = slot(byLane['ideate-lane'], 'loop-research-cap-pill')[0]
    assert.equal(text(greenResearchPill), 'R:3')
    assert.equal(greenResearchPill.props['data-red-main'], 'false')

    // [restore_cap=4] / repopt:saturate elastic burst attribution on burst-lane
    const burstPill = slot(byLane['burst-lane'], 'loop-burst-pill')[0]
    assert.equal(text(burstPill), 'BURST 4→8')
    assert.equal(burstPill.props['data-restore-cap'], '4')
    assert.match(burstPill.props.title, /repopt:saturate.*\[restore_cap=4\]/)

    // Aurora-only lane parity: running/cap utilization, floor status, and burst attribution
    assert.equal(text(slot(byLane['ops-aurora'], 'project-live-cell')[0]), '3/6↻')
    assert.equal(text(slot(byLane['ops-aurora'], 'loop-utilization-pill')[0]), '3/6 (50%)')
    assert.equal(text(slot(byLane['ops-aurora'], 'loop-floor-pill')[0]), 'floor 2')
    assert.equal(slot(byLane['ops-aurora'], 'loop-floor-pill')[0].props['data-floor-met'], 'true')
    assert.equal(text(slot(byLane['ops-aurora'], 'loop-burst-pill')[0]), 'BURST 2→6')
    assert.equal(slot(byLane['ops-aurora'], 'loop-refill-btn').length, 0)

    // LanesSidebarSection parity: running/cap utilization, no STARVED badge, BURST [restore_cap=N], rich tooltip, and header Saturate button
    const lanesSec = render(m.LanesSidebarSection({ store }))
    assert.equal(slot(lanesSec, 'lanes-header-saturate').length, 1)
    assert.equal(text(slot(lanesSec, 'lanes-header-saturate')[0]), 'Saturate')
    const sidebarRows = slot(lanesSec, 'lane-table-row')
    const sbByLane = Object.fromEntries(sidebarRows.map(r => [r.props['data-lane'], r]))
    assert.equal(sbByLane['ops-aurora'].props['data-burst'], 'true')
    assert.equal(text(slot(sbByLane['ops-aurora'], 'lane-col-run')[0]), '3')
    assert.equal(text(slot(sbByLane['ops-aurora'], 'lane-col-max')[0]), '6')
    assert.equal(text(slot(sbByLane['ops-aurora'], 'lane-row-burst')[0]), '2→6')
    assert.match(slot(sbByLane['ops-aurora'], 'lane-row-burst')[0].props.title, /Elastic burst.*cap=6.*\[restore_cap=2\]/)
    assert.match(sbByLane['ops-aurora'].props.title, /3\/6 running \(50%\).*floor 2 \(3\+2\).*repopt:saturate.*\[restore_cap=2\]/)
    assert.equal(sbByLane['fix-lane'].props['data-starved'], undefined)
    assert.equal(text(slot(sbByLane['fix-lane'], 'lane-col-run')[0]), '1')
    assert.equal(text(slot(sbByLane['fix-lane'], 'lane-col-max')[0]), '1')
    assert.equal(slot(sbByLane['fix-lane'], 'lane-row-starved').length, 0)
    assert.equal(slot(byLane['fix-lane'], 'loop-starved-pill').length, 0)
    assert.equal(slot(tree, 'fleet-saturation-starved-badge').length, 0)
    assert.match(sbByLane['fix-lane'].props.title, /tier: fix_main.*R:2 \(red-main active\).*backlog 14\/2\/3/)

    // Per-row Refill button on starved lane: loading state + POST /loops/saturate { lane } + immediate refresh
    const refillBtns = slot(byLane['ideate-lane'], 'loop-refill-btn')
    assert.equal(refillBtns.length, 1)
    assert.equal(text(refillBtns[0]), 'Refill')
    let stopped = false
    refillBtns[0].props.onClick({ stopPropagation() { stopped = true } })
    assert.equal(stopped, true)
    // Calling saturateLoops while in-flight coalesces onto the same request
    const refillPromise = store.saturateLoops({ lane: 'ideate-lane' })

    // While in-flight, button renders loading label "Refilling…"
    tree = render(m.LoopsPage({ store }))
    const busyRow = slot(tree, 'loop-portfolio-row').find(r => r.props['data-lane'] === 'ideate-lane')
    assert.equal(text(slot(busyRow, 'loop-refill-btn')[0]), 'Refilling…')
    assert.equal(slot(busyRow, 'loop-refill-btn')[0].props.disabled, true)

    const prevLoopsFetches = loopsFetchCount
    resolveSaturate({ clearStarved: false })
    await refillPromise
    assert.ok(calls.some(c => c.path === '/loops/saturate' && c.method === 'POST' && c.body?.lane === 'ideate-lane'))
    assert.ok(loopsFetchCount > prevLoopsFetches, 'saturateLoops immediately refreshes fetchLoops')

    // Fleet-level Saturate button on fleet-saturation-bar: loading state + POST /loops/saturate {} + hides when starved_lanes becomes empty
    const barBefore = slot(render(m.LoopsPage({ store })), 'fleet-saturation-bar')[0]
    const fleetBtn = slot(barBefore, 'fleet-saturate-btn')[0]
    assert.equal(text(fleetBtn), 'Saturate')

    const fleetSatPromise = store.saturateLoops()
    const barBusy = slot(render(m.LoopsPage({ store })), 'fleet-saturation-bar')[0]
    assert.equal(text(slot(barBusy, 'fleet-saturate-btn')[0]), 'Saturating…')
    resolveSaturate({ clearStarved: true })
    await fleetSatPromise
    assert.ok(calls.some(c => c.path === '/loops/saturate' && c.method === 'POST' && Object.keys(c.body || {}).length === 0))

    const barAfter = slot(render(m.LoopsPage({ store })), 'fleet-saturation-bar')[0]
    assert.equal(slot(barAfter, 'fleet-saturate-btn').length, 0)

    // 3. Detail Header: concurrency attribution badge, [restore_cap=4] base pip, saturation strip, and detail Refill
    store.openLoopDetail('burst-lane', 'progress')
    await store.fetchLoopView('burst-lane')
    const detailTree = render(m.LoopsPage({ store }))
    const attrBadges = slot(detailTree, 'loops-concurrency-attribution')
    assert.equal(attrBadges.length, 1)
    assert.equal(attrBadges[0].props['data-attribution'], 'burst')
    assert.equal(text(attrBadges[0]), 'BURST 4→8 [restore_cap=4]')

    const concGroup = slot(detailTree, 'loops-concurrency-pips')[0]
    assert.equal(concGroup.props['data-attribution'], 'burst')
    assert.match(concGroup.props.title, /repopt:saturate.*\[restore_cap=4\]/)
    const restorePip = slot(concGroup, 'concurrency-pip').find(p => p.props['data-value'] === '4')
    assert.equal(restorePip.props['data-restore-cap'], 'true')

    const detailSatStrip = slot(detailTree, 'loops-detail-saturation')[0]
    assert.equal(text(slot(detailSatStrip, 'detail-tier-pill')[0]), 'tier: fix_main')
    assert.equal(text(slot(detailSatStrip, 'detail-floor-pill')[0]), 'floor 2')
    assert.equal(text(slot(detailSatStrip, 'detail-research-cap-pill')[0]), 'R:2 · red-main active')
    assert.equal(slot(detailSatStrip, 'detail-research-cap-pill')[0].props['data-red-main'], 'true')
    assert.equal(text(slot(detailSatStrip, 'detail-backlog-pill')[0]), 'backlog 9/1/2')
    assert.equal(slot(detailSatStrip, 'detail-refill-btn').length, 1)

    const prevViews = viewFetchCount
    const detailRefillP = store.saturateLoops({ lane: 'burst-lane' })
    resolveSaturate({ clearStarved: true })
    await detailRefillP
    assert.ok(viewFetchCount > prevViews, 'refilling selected detail lane also refreshes fetchLoopView')

    // Verify summarizeSaturateResult formats spawned, decomposed, burst, and skipped outcomes cleanly
    const sumActive = m.summarizeSaturateResult({
      spawned_count: 1,
      spawned_cards: [{ lane: 'chromax', tier: 'promote' }],
      decomposed_count: 4,
      decomposed_specs: [{ lane: 'repoptimizer', posted_count: 4 }],
      burst_actions: [{ lane: 'repoptimizer', from_cap: 4, to_cap: 6 }]
    })
    assert.equal(sumActive.kind, 'success')
    assert.match(sumActive.message, /Saturated fleet: spawned 1 card \(chromax\), decomposed 4 slice cards \(repoptimizer\), burst repoptimizer 4→6/)

    const sumNoop = m.summarizeSaturateResult({
      spawned_count: 0,
      decomposed_count: 0,
      repos: {
        chromax: {
          starved: true,
          skipped: [{ tier: 'promote', reason: 'open_card_exists' }, { tier: 'ideate_research', reason: 'cooldown_active' }]
        }
      }
    })
    assert.equal(sumNoop.kind, 'info')
    assert.match(sumNoop.message, /No new saturation cards spawned \(chromax: card already open, cooldown active\)/)

    // 4. Regression guards:
    // (a) Stale saturation.burst_active=true in status file never overrides live CI Guard throttle, saturate-restore, or human pin
    const staleThrottleAttr = m.describeConcurrencyAttribution(
      {
        max_concurrent_runs: 1,
        max_concurrent_runs_set_by: 'repopt:watch-main',
        max_concurrent_runs_reason: 'red_main_cap=1 [restore_cap=6]'
      },
      { cap: 1, burst_active: true, restore_cap: 6, tier: 'fix_main' }
    )
    assert.equal(staleThrottleAttr.kind, 'throttle')
    assert.equal(staleThrottleAttr.burstActive, false)
    assert.equal(staleThrottleAttr.badgeLabel, 'CI Guard 1 [restore_cap=6]')

    const staleRestoreAttr = m.describeConcurrencyAttribution(
      {
        max_concurrent_runs: 4,
        max_concurrent_runs_set_by: 'repopt:saturate-restore',
        max_concurrent_runs_reason: 'step down [restore_cap=4]'
      },
      { cap: 4, burst_active: true, restore_cap: 4 }
    )
    assert.equal(staleRestoreAttr.kind, 'restored')
    assert.equal(staleRestoreAttr.burstActive, false)
    assert.equal(staleRestoreAttr.badgeLabel, 'Restored cap 4')

    const staleHumanAttr = m.describeConcurrencyAttribution(
      {
        max_concurrent_runs: 5,
        max_concurrent_runs_set_by: 'david',
        max_concurrent_runs_reason: 'manual ceiling'
      },
      { cap: 5, burst_active: true, restore_cap: 4 }
    )
    assert.equal(staleHumanAttr.kind, 'human')
    assert.equal(staleHumanAttr.burstActive, false)

    // (b) Aurora-only starved detail view renders floor + utilization + burst attribution, but omits .repopt-only Refill CTA, tier, and R:<cap>
    store.$loopViewByLane.set({
      ...store.$loopViewByLane.get(),
      'ops-aurora': {
        ...SAMPLE_VIEW,
        lane_status: 'active',
        header: {
          ...SAMPLE_VIEW.header,
          title: 'Ops Aurora',
          repo_name: 'ops-aurora',
          concurrency: {
            running: 1,
            max: 4,
            set_by: 'repopt:saturate',
            reason: 'saturation_burst: util=0.30 [restore_cap=2]',
            restore_cap: 2,
            burst_active: true
          }
        },
        saturation: {
          has_loop: false,
          running: 1,
          ready: 0,
          cap: 4,
          utilization_pct: 25.0,
          min_active_runs: 2,
          research_cap: 2,
          starved: true,
          tier: 'ideate',
          burst_active: true,
          restore_cap: 2
        }
      }
    })
    store.$selectedLoopLane.set('ops-aurora')
    store.$loopsMode.set('detail')
    const auroraDetailTree = render(m.LoopsPage({ store }))
    const auroraSatStrip = slot(auroraDetailTree, 'loops-detail-saturation')[0]
    assert.equal(slot(auroraSatStrip, 'detail-starved-pill').length, 0, 'detail view must not render STARVED pill')
    assert.equal(slot(auroraSatStrip, 'detail-refill-btn').length, 0, 'Aurora-only detail must not render clickable Refill CTA')
    assert.equal(slot(auroraSatStrip, 'detail-tier-pill').length, 0, 'Aurora-only detail omits .repopt tier pill')
    assert.equal(slot(auroraSatStrip, 'detail-research-cap-pill').length, 0, 'Aurora-only detail omits .repopt R:<cap> pill')
    assert.equal(text(slot(auroraSatStrip, 'detail-utilization-pill')[0]), '1/4 (25%)')
    assert.equal(text(slot(auroraSatStrip, 'detail-floor-pill')[0]), 'floor 2')
  } finally {
    store.dispose()
  }
})

test('summarizeLaneGuardian covers off, accelerating, retro_running, drag signals, healthy, and defaults', () => {
  const def = m.summarizeLaneGuardian(null)
  assert.equal(def.mode, 'advise')
  assert.equal(def.label, 'Healthy')
  assert.equal(def.tone, 'ok')
  assert.equal(def.retroCommitThreshold, 15)
  assert.equal(def.retroFrictionThreshold, 4)

  const off = m.summarizeLaneGuardian({ guardian_mode: 'off', guardian_state: { anomalies: [{ id: 'a1' }] } })
  assert.equal(off.mode, 'off')
  assert.equal(off.label, 'Guardian off')
  assert.equal(off.tone, 'muted')

  const accel = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: { status: 'accelerating', active_accelerate_card_id: 'c-acc-1' }
  })
  assert.equal(accel.mode, 'auto')
  assert.equal(accel.status, 'accelerating')
  assert.equal(accel.label, 'Accelerating')
  assert.equal(accel.tone, 'info')
  assert.equal(accel.activeAccelerateCardId, 'c-acc-1')

  const retro = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: { status: 'retro_running', active_retro_card_id: 'c-ret-1' }
  })
  assert.equal(retro.status, 'retro_running')
  assert.equal(retro.label, 'Retro running')
  assert.equal(retro.tone, 'info')

  const oneSignal = m.summarizeLaneGuardian({
    guardian_mode: 'advise',
    guardian_state: {
      anomalies: [{ id: 'a1', summary: 'CI bottleneck', fanout: 4 }],
      pending_suggestions: [{ id: 's1', summary: 'Apply fix', status: 'applied' }]
    }
  })
  assert.equal(oneSignal.anomalyCount, 1)
  assert.equal(oneSignal.suggestionCount, 0)
  assert.equal(oneSignal.label, '1 drag signal')
  assert.equal(oneSignal.tone, 'warn')

  const multiSignal = m.summarizeLaneGuardian({
    guardian: {
      guardian_mode: 'advise',
      guardian_state: {
        anomalies: [{ id: 'a1' }],
        pending_suggestions: [{ id: 's1' }, { id: 's2' }],
        retro_commits: 9,
        retro_commit_threshold: 15,
        retro_friction: 3,
        retro_friction_threshold: 4
      }
    }
  })
  assert.equal(multiSignal.label, '2 drag signals')
  assert.equal(multiSignal.tone, 'warn')
  assert.equal(multiSignal.retroCommits, 9)
  assert.equal(multiSignal.retroFriction, 3)
})

test('Lane Guardian renders glanceable pills on loops & lanes_without_loop and wires panel mode/trigger/suggestion REST actions', async () => {
  const restCalls = []
  const loopsPayload = {
    available: true,
    cp_available: true,
    loops: [
      {
        lane: 'babybear',
        title: 'babybear',
        repo_name: 'babybear',
        done: 10,
        total: 20,
        pct: 50,
        running: 3,
        max_concurrent_runs: 8,
        status: 'active',
        guardian_mode: 'advise',
        guardian_state: {
          status: 'healthy',
          retro_commits: 7,
          retro_commit_threshold: 15,
          retro_friction: 2,
          retro_friction_threshold: 4,
          anomalies: [{ id: 'an-1', summary: 'Root blocker stalling merge train', root_blocker: 'card-42', fanout: 6 }],
          pending_suggestions: [
            { id: 'sug-auto', summary: 'Bump concurrency to 10', action: 'set_concurrency' },
            { id: 'sug-manual', summary: 'Coordinate release cut', action: 'manual' }
          ],
          recent_actions: [
            { id: 'act-1', summary: 'Unblocked card-11', at: '2026-12-08T00:10:00Z', outcome: 'ok' },
            { id: 'act-2', summary: 'Ran retro sweep', at: '2026-12-07T22:00:00Z', outcome: 'ok' }
          ]
        }
      }
    ],
    lanes_without_loop: [
      {
        lane: 'hermes',
        name: 'hermes',
        title: 'hermes',
        running: 2,
        scheduled: 0,
        blocked: 0,
        max_concurrent_runs: 6,
        status: 'active',
        guardian_mode: 'off',
        guardian_state: {}
      }
    ],
    project_role_mixes: []
  }
  const viewPayload = {
    ...SAMPLE_VIEW,
    lane_status: 'active',
    guardian: {
      guardian_mode: 'advise',
      guardian_state: loopsPayload.loops[0].guardian_state
    },
    lane_summary: {
      guardian_mode: 'advise',
      guardian_state: loopsPayload.loops[0].guardian_state
    }
  }

  const store = m.createStore({
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops' || path.startsWith('/loops?')) return loopsPayload
      if (path.startsWith('/loops/view')) return viewPayload
      if (path === '/loops/lanes/babybear/guardian') {
        const nextMode = opts.body?.guardian_mode || 'auto'
        loopsPayload.loops[0].guardian_mode = nextMode
        viewPayload.guardian.guardian_mode = nextMode
        viewPayload.lane_summary.guardian_mode = nextMode
        return { ok: true, lane: 'babybear', guardian_mode: nextMode }
      }
      if (path === '/loops/lanes/babybear/guardian/trigger') {
        const k = opts.body?.kind
        const nextState = {
          ...loopsPayload.loops[0].guardian_state,
          status: k === 'accelerate' ? 'accelerating' : 'retro_running'
        }
        loopsPayload.loops[0].guardian_state = nextState
        viewPayload.guardian.guardian_state = nextState
        viewPayload.lane_summary.guardian_state = nextState
        return { ok: true, lane: 'babybear', guardian_state: nextState }
      }
      if (path.endsWith('/apply') || path.endsWith('/dismiss')) {
        return { ok: true, lane: 'babybear' }
      }
      return { ok: true }
    }
  })

  try {
    await store.fetchLoops()
    const portfolioTree = render(m.LoopsPage({ store }))
    const pills = all(portfolioTree, n => n.props && n.props['data-testid'] === 'lane-guardian-pill')
    assert.equal(pills.length, 2)
    const pillByLane = Object.fromEntries(pills.map(p => [p.props['data-lane'], p]))
    assert.equal(text(pillByLane.babybear), '2 drag')
    assert.match(pillByLane.babybear.props.title, /2 drag signals \(Advise\)/)
    assert.equal(text(pillByLane.hermes), 'guardian off')
    assert.match(pillByLane.hermes.props.title, /Guardian off \(Off\)/)
    assert.equal(slot(portfolioTree, 'loop-guardian-pill-row').length, 0)
    assert.equal(slot(portfolioTree, 'human-concurrency-pin-row').length, 0)

    // Open detail view for babybear and inspect LaneGuardianPanel
    store.openLoopDetail('babybear', 'progress')
    await store.fetchLoopView('babybear')
    let detailTree = render(m.LoopsPage({ store }))
    const panel = all(detailTree, n => n.props && n.props['data-testid'] === 'lane-guardian-panel')[0]
    assert.ok(panel, 'expected data-testid="lane-guardian-panel" in detail view')
    assert.match(text(panel), /Retro: 7 \/ 15 settled · 2 \/ 4 friction/)
    assert.match(text(panel), /Root blocker stalling merge train/)
    assert.match(text(panel), /fanout 6/)
    assert.match(text(panel), /Unblocked card-11/)

    // Non-manual suggestion has Apply + Dismiss; manual suggestion has Dismiss only
    const applyBtns = byAction(panel, 'guardian-apply-suggestion')
    const dismissBtns = byAction(panel, 'guardian-dismiss-suggestion')
    assert.equal(applyBtns.length, 1)
    assert.equal(applyBtns[0].props['data-suggestion-id'], 'sug-auto')
    assert.equal(dismissBtns.length, 2)

    // Mode toggle -> PUT /loops/lanes/babybear/guardian + optimistic update
    const autoBtn = byAction(panel, 'guardian-mode').find(b => b.props['data-mode'] === 'auto')
    assert.ok(autoBtn)
    await store.updateLaneGuardian('babybear', { guardian_mode: 'auto' })
    const putCall = restCalls.find(c => c.method === 'PUT' && c.path === '/loops/lanes/babybear/guardian')
    assert.ok(putCall)
    assert.deepEqual(putCall.body, { guardian_mode: 'auto' })
    assert.equal(store.$loopViewByLane.get().babybear.guardian.guardian_mode, 'auto')

    // Trigger buttons -> POST /loops/lanes/babybear/guardian/trigger
    const accelBtn = all(panel, n => n.props && n.props['data-testid'] === 'guardian-trigger-accelerate')[0]
    const retroBtn = all(panel, n => n.props && n.props['data-testid'] === 'guardian-trigger-retro')[0]
    assert.ok(accelBtn && !accelBtn.props.disabled)
    assert.ok(retroBtn && !retroBtn.props.disabled)

    await store.triggerLaneGuardian('babybear', 'accelerate')
    const trigAccel = restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/trigger' && c.body?.kind === 'accelerate')
    assert.ok(trigAccel)

    // After accelerating status patch, Accelerate button is disabled
    detailTree = render(m.LoopsPage({ store }))
    const accelBtnAfter = all(detailTree, n => n.props && n.props['data-testid'] === 'guardian-trigger-accelerate')[0]
    assert.equal(accelBtnAfter.props.disabled, true)

    await store.triggerLaneGuardian('babybear', 'retro')
    const trigRetro = restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/trigger' && c.body?.kind === 'retro')
    assert.ok(trigRetro)

    // Apply & Dismiss suggestion REST calls
    await store.applyGuardianSuggestion('babybear', 'sug-auto')
    assert.ok(restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/suggestions/sug-auto/apply'))

    await store.dismissGuardianSuggestion('babybear', 'sug-manual')
    assert.ok(restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/suggestions/sug-manual/dismiss'))
  } finally {
    store.dispose()
  }
})

test('summarizeLaneGuardian and LaneGuardianPanel honor nested guardian_state.retro keys and anomaly.message', () => {
  const accelNested = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: {
      retro: {
        commits_since_retro: 11,
        friction_runs_24h: 3,
        active_accelerate_card_id: 'card-acc-77'
      }
    }
  })
  assert.equal(accelNested.retroCommits, 11)
  assert.equal(accelNested.retroFriction, 3)
  assert.equal(accelNested.activeAccelerateCardId, 'card-acc-77')
  assert.equal(accelNested.status, 'accelerating')
  assert.equal(accelNested.label, 'Accelerating')

  const retroNested = m.summarizeLaneGuardian({
    guardian_mode: 'advise',
    guardian_state: {
      retro: {
        commits_since_retro: 15,
        friction_runs_24h: 4,
        active_retro_card_id: 'card-ret-88'
      },
      anomalies: [
        { id: 'an-msg', kind: 'starved', message: 'Merge queue stalled for 45m', fanout: 3 }
      ]
    }
  })
  assert.equal(retroNested.activeRetroCardId, 'card-ret-88')
  assert.equal(retroNested.status, 'retro_running')
  assert.equal(retroNested.label, 'Retro running')

  const panelTree = render(m.LaneGuardianPanel({
    lane: 'babybear',
    guardian: {
      guardian_mode: 'advise',
      guardian_state: {
        retro: {
          commits_since_retro: 12,
          friction_runs_24h: 3,
          active_retro_card_id: 'card-ret-88'
        },
        anomalies: [
          { id: 'an-msg', kind: 'starved', message: 'Merge queue stalled for 45m', fanout: 3 }
        ]
      }
    }
  }))
  assert.match(text(panelTree), /Retro: 12 \/ 15 settled · 3 \/ 4 friction/)
  assert.match(text(panelTree), /Merge queue stalled for 45m/)
  const retroBtn = all(panelTree, n => n.props && n.props['data-testid'] === 'guardian-trigger-retro')[0]
  assert.equal(retroBtn.props.disabled, true)
})

test('LoopsDagView resolves node status from telemetry.cards when dagNodes omit status', async () => {
  const store = m.createStore({
    rest: async path => {
      if (path === '/loops' || path.startsWith('/loops?')) {
        return { loops: [{ lane: 'craftmax', running: 1, ready: 1, blocked: 1, max_concurrent_runs: 8, status: 'active' }] }
      }
      if (path.startsWith('/loops/view')) {
        return {
          ...SAMPLE_VIEW,
          lane: 'craftmax',
          telemetry: {
            ...SAMPLE_VIEW.telemetry,
            cards: [
              { id: 'c1', title: 'Upgrade Paper', st: 'running', ms: 'core' },
              { id: 'c2', title: 'Server Write', st: 'blocked', ms: 'core' },
              { id: 'c3', title: 'Ready Leaf', st: 'ready', ms: 'core' }
            ],
            dagNodes: [
              { key: 'c1', col: 0, row: 0, title: 'Upgrade Paper', sub: 'core', cardIds: ['c1'], deps: [] },
              { key: 'c2', col: 1, row: 0, title: 'Server Write', sub: 'core', cardIds: ['c2'], deps: ['c1'] },
              { key: 'c3', col: 0, row: 1, title: 'Ready Leaf', sub: 'core', cardIds: ['c3'], deps: [] }
            ]
          }
        }
      }
      return { ok: true }
    }
  })

  try {
    await store.fetchLoops()
    store.openLoopDetail('craftmax', 'dag')
    await store.fetchLoopView('craftmax')

    const dagTree = render(m.LoopsPage({ store }))
    const dagNodes = slot(dagTree, 'dag-node')
    assert.equal(dagNodes.length, 3)
    const statusByKey = Object.fromEntries(dagNodes.map(n => [n.props['data-node-key'], n.props['data-node-status']]))
    assert.deepEqual(statusByKey, { c1: 'running', c2: 'blocked', c3: 'ready' })
    assert.doesNotMatch(text(dagTree), /\bqueued\b/)
    const c1Node = dagNodes.find(n => n.props['data-node-key'] === 'c1')
    assert.match(text(c1Node), /running · unblocks 1/)

    // Selecting a node without direct status also shows resolved status in the inspector
    store.$selectedDagKey.set('c1')
    const selectedTree = render(m.LoopsPage({ store }))
    assert.match(text(slot(selectedTree, 'loops-dag-inspector')[0]), /Status: running/)
  } finally {
    store.dispose()
  }
})
