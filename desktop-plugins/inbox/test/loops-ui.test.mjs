// node --test: Unified Repo & Campaign Progress / Loops UI (`LoopsPage`: portfolio, detail 4 sub-tabs, setup wizard).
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
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[typeof v==="function"?v():v,()=>{}];export const useEffect=fn=>{globalThis.__onUseEffect?.(fn)};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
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
  loops: [
    {
      lane: 'babybear',
      repo_name: 'babybear',
      settled: 41,
      total: 100,
      pct: 41,
      running: 12,
      max_concurrent_runs: 16,
      lane_status: 'active',
      next_gate: { key: 'c_gate', title: 'GPU Scheduler V2', unblocks: 8 }
    },
    {
      lane: 'unreg-repo',
      repo_name: 'unreg-repo',
      settled: 0,
      total: 10,
      pct: 0,
      running: 0,
      max_concurrent_runs: 4,
      lane_status: 'missing_lane'
    }
  ],
  unconfigured_repos: [
    { repo_name: 'metta-eval', repo_path: '/home/ubuntu/code/metta-eval' }
  ]
}

const SAMPLE_VIEW = {
  version: 2,
  lane_status: 'missing_lane',
  header: {
    title: 'BabyBear Coglet Campaign',
    repo_name: 'babybear',
    repo_path: '/home/ubuntu/code/babybear',
    max_concurrent_runs: 12,
    paused: false,
    r4_health: 'R4 98%',
    manager_log: ['[10:00] Dispatched 12 workers', '[10:05] Gate c_gate in CI']
  },
  active: [
    { id: 'c_gate', title: 'GPU Scheduler V2', status: 'running', run_count: 3, max_runs: 5, pr_number: 412, wait_note: 'CI checks' }
  ],
  telemetry: {
    metrics: { settled: 41, running: 12, total: 100, cb_tripped: 1, eta_burst: '1.5d', eta_rolling: '3.2d', soak_days: 2 },
    nextFanoutGate: { key: 'c_gate', card_id: 'c_gate', title: 'GPU Scheduler V2', unblocks: 8 },
    burnSeries: [
      { label: 'T-24h', total: 100, settled: 25, remaining: 75, velocity: 6 },
      { label: 'T-12h', total: 100, settled: 34, remaining: 66, velocity: 9 },
      { label: 'Now', total: 100, settled: 41, remaining: 59, velocity: 7 }
    ],
    spineServices: [{ name: 'aurora-cp', status: 'pass' }, { name: 'merge-train', status: 'warn' }],
    workers: [{ name: 'worker-a2', active: 12, capacity: 16 }],
    groups: [
      { id: 'scheduler', name: 'Scheduler', settled: 14, total: 20 },
      { id: 'runtime', name: 'Runtime', settled: 27, total: 80 }
    ],
    cards: [
      { id: 'c_root', title: 'Base Types', status: 'done', group: 'Scheduler', run_count: 1, max_runs: 5 },
      { id: 'c_gate', title: 'GPU Scheduler V2', status: 'running', group: 'Scheduler', run_count: 3, max_runs: 5 },
      { id: 'c_child', title: 'Multi-GPU Fanout', status: 'dep_gated', group: 'Runtime', run_count: 0, max_runs: 5 }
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
      specs: [
        { file: 'docs/specs/gpu-v2.md', title: 'GPU Scheduler V2', stage: 'proposed' },
        { file: 'docs/specs/telemetry.md', title: 'Telemetry Schema', stage: 'approved' }
      ],
      ideas: [
        { title: 'Zero-copy ring buffer', status: 'open', priority: 'P1' },
        { title: 'Custom TCP framing', status: 'rejected', priority: 'P3' },
        { title: 'Speculative prefetch', status: 'weak-evidence', priority: 'P2' }
      ]
    }
  }
}

test('LoopsPage covers portfolio, detail (all 4 sub-tabs + governor/probes/specs), and setup wizard', async () => {
  const restCalls = []
  const navCalls = []
  const prevNav = host.navigate
  host.navigate = p => navCalls.push(p)

  const ctx = {
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops') return SAMPLE_LOOPS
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
    // 1. Portfolio mode
    await store.fetchLoops()
    const portTree = render(m.LoopsPage({ store }))
    assert.equal(portTree.props['data-mode'], 'portfolio')
    const cards = slot(portTree, 'loop-portfolio-card')
    assert.equal(cards.length, 2)
    assert.match(text(cards[0]), /41\/100 \(41%\)/)
    assert.match(text(cards[0]), /12\/16↻/)
    assert.match(text(cards[0]), /Next Gate: GPU Scheduler V2/)
    assert.equal(slot(cards[1], 'missing-lane-badge').length, 1)

    const unconfRows = slot(portTree, 'unconfigured-repo-row')
    assert.equal(unconfRows.length, 1)
    assert.match(text(unconfRows[0]), /metta-eval/)

    // 2. Detail mode — Tab 1: Burndown & Tracks (progress)
    store.openLoopDetail('babybear', 'progress')
    await store.fetchLoopView('babybear')
    assert.equal(navCalls.at(-1), '/loops')
    const progTree = render(m.LoopsPage({ store }))
    assert.equal(progTree.props['data-mode'], 'detail')
    assert.equal(slot(progTree, 'loops-missing-lane-banner').length, 1)
    assert.match(text(slot(progTree, 'loops-r4-pill')[0]), /R4 98%/)
    assert.match(text(slot(progTree, 'loops-worker-fleet')[0]), /worker-a2 12\/16/)
    assert.equal(slot(progTree, 'loops-spine-pills').length, 1)
    assert.equal(slot(progTree, 'settled-3seg-bar').length, 1)
    assert.equal(slot(progTree, 'loops-burn-svg').length, 1)
    assert.equal(slot(progTree, 'loops-swimlane-row').length, 2)
    assert.equal(slot(progTree, 'inflight-card-row').length, 1)
    assert.equal(slot(progTree, 'run-heat-squares').length, 1)

    // Register Aurora Lane button calls PUT /loops/babybear/governor
    await byAction(progTree, 'register-aurora-lane')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/babybear/governor' && c.method === 'PUT'))

    // Pause button calls PUT /loops/babybear/governor with paused: true
    await byAction(progTree, 'toggle-loop-pause')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/babybear/governor' && c.body?.paused === true))

    // Clicking Next Fan-Out Gate jumps to DAG tab with c_gate selected
    byAction(progTree, 'jump-next-gate')[0].props.onClick()
    assert.equal(store.$selectedLoopTab.get(), 'dag')
    assert.equal(store.$selectedDagKey.get(), 'c_gate')

    // 3. Detail mode — Tab 2: Critical-Path DAG (blast radius highlight + inspector)
    const dagTree = render(m.LoopsPage({ store }))
    assert.equal(slot(dagTree, 'loops-dag-svg').length, 1)
    const dagNodes = slot(dagTree, 'dag-node')
    assert.equal(dagNodes.length, 3)
    const blastByKey = Object.fromEntries(dagNodes.map(n => [n.props['data-node-key'], n.props['data-blast']]))
    assert.deepEqual(blastByKey, { c_root: 'upstream', c_gate: 'selected', c_child: 'downstream' })
    assert.equal(slot(dagTree, 'loops-dag-inspector').length, 1)
    byAction(dagTree, 'dag-reset')[0].props.onClick()
    assert.equal(store.$selectedDagKey.get(), null)

    // 4. Detail mode — Tab 3: Supply, Specs & Probes (kaizen)
    store.$selectedLoopTab.set('kaizen')
    const kaizenTree = render(m.LoopsPage({ store }))
    assert.equal(slot(kaizenTree, 'loops-waterfall').length, 1)
    assert.equal(slot(kaizenTree, 'spec-row').length, 2)
    const deadEndIdeas = slot(kaizenTree, 'idea-row').filter(n => n.props['data-dead-end'] === 'true')
    assert.equal(deadEndIdeas.length, 2, 'highlights preserved rejected & weak-evidence dead ends')

    await byAction(kaizenTree, 'run-probes')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/doctor' && c.body?.run_probes === true))

    await byAction(kaizenTree, 'spec-approve')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/spec-decision' && c.body?.decision === 'approve' && c.body?.spec_file === 'docs/specs/gpu-v2.md'))

    // 5. Detail mode — Tab 4: Card Explorer
    store.$selectedLoopTab.set('explorer')
    const expTree = render(m.LoopsPage({ store }))
    assert.equal(slot(expTree, 'explorer-card-row').length, 3)
    assert.equal(slot(expTree, 'card-runs-bar').length, 3)
    assert.match(text(slot(expTree, 'card-runs-bar')[1]), /Runs 3\/5/)

    // 6. Setup Wizard mode
    store.openLoopSetup('/home/ubuntu/code/metta-eval')
    await store.previewLoopBootstrap('/home/ubuntu/code/metta-eval')
    const setupTree = render(m.LoopsPage({ store }))
    assert.equal(setupTree.props['data-mode'], 'setup')
    assert.equal(slot(setupTree, 'setup-preview-card').length, 1)
    assert.match(text(slot(setupTree, 'setup-preview-card')[0]), /OPTIMIZE\.md/)
    await byAction(setupTree, 'confirm-loop-bootstrap')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/loops/bootstrap' && c.body?.repo_path === '/home/ubuntu/code/metta-eval'))
  } finally {
    host.navigate = prevNav
    store.dispose()
  }
})
