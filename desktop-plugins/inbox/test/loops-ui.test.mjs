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
      done: 41,
      total: 100,
      pct: 41,
      running: 12,
      max_concurrent_runs: 16,
      status: 'active',
      next_gate: { nodeKey: 'c_gate', title: 'GPU Scheduler V2', downstreamCount: 8 }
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
    // 1. Portfolio mode (checks status === 'missing_lane')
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

    // 6. Setup Wizard mode (`merge_mode` options are `'pr'` and `'merge_queue'`)
    store.openLoopSetup('/home/ubuntu/code/metta-eval')
    await store.previewLoopBootstrap('/home/ubuntu/code/metta-eval')
    const setupTree = render(m.LoopsPage({ store }))
    assert.equal(setupTree.props['data-mode'], 'setup')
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

test('syncProjectHeaderPills disconnects observer around mutations and avoids redundant DOM writes', async () => {
  const prevDoc = globalThis.document
  const prevMO = globalThis.MutationObserver
  let observeCalls = 0
  let disconnectCalls = 0
  let textWrites = 0
  let observerCb = null

  const fakeBtn = {
    type: 'button',
    _attrs: {},
    _title: '',
    _text: '',
    get title() { return this._title },
    set title(v) { this._title = v },
    get textContent() { return this._text },
    set textContent(v) { textWrites += 1; this._text = v; if (observeCalls > disconnectCalls) observerCb?.() },
    getAttribute(k) { return this._attrs[k] ?? null },
    hasAttribute(k) { return k in this._attrs },
    setAttribute(k, v) { this._attrs[k] = String(v) },
    removeAttribute(k) { delete this._attrs[k] },
    remove() {}
  }
  const fakeHeader = {
    _pill: null,
    getAttribute(k) { return k === 'data-sessions-project' ? 'babybear' : null },
    querySelector(sel) { return sel === '[data-slot="project-loop-pill"]' ? this._pill : null },
    appendChild(el) { this._pill = el }
  }
  globalThis.MutationObserver = class {
    constructor(cb) { observerCb = cb }
    observe() { observeCalls += 1 }
    disconnect() { disconnectCalls += 1 }
  }
  globalThis.document = {
    body: {},
    createElement: () => fakeBtn,
    querySelectorAll: sel => (sel === '[data-sessions-project]' ? [fakeHeader] : [])
  }

  const store = m.createStore({ rest: async () => SAMPLE_LOOPS })
  try {
    await store.fetchLoops()
    const dispose = m.syncProjectHeaderPills(store)
    assert.equal(fakeBtn.textContent, '41% · 12↻')
    assert.equal(textWrites, 1)
    assert.ok(disconnectCalls >= 1 && observeCalls >= 1, 'observer disconnected before mutating and reconnected after')
    // Triggering observer callback with unchanged data must NOT rewrite textContent
    observerCb?.()
    await new Promise(r => setTimeout(r, 140))
    assert.equal(textWrites, 1, 'no redundant textContent writes on unchanged pill')
    dispose()
  } finally {
    globalThis.document = prevDoc
    globalThis.MutationObserver = prevMO
    store.dispose()
  }
})

test('syncProjectHeaderPills scopes observer to sidebar, ignores chat mutations, and debounces bursts', async () => {
  const prevDoc = globalThis.document
  const prevMO = globalThis.MutationObserver
  const observedTargets = []
  let queryAllCalls = 0
  let observerCb = null

  const sidebarParent = { id: 'shell' }
  const sidebarRoot = { id: 'sidebar', parentNode: sidebarParent }
  const fakeBtn = {
    type: 'button',
    _attrs: {},
    title: '',
    textContent: '',
    getAttribute(k) { return this._attrs[k] ?? null },
    hasAttribute(k) { return k in this._attrs },
    setAttribute(k, v) { this._attrs[k] = String(v) },
    removeAttribute(k) { delete this._attrs[k] },
    remove() {}
  }
  const fakeHeader = {
    _pill: null,
    getAttribute(k) { return k === 'data-sessions-project' ? 'babybear' : null },
    querySelector(sel) { return sel === '[data-slot="project-loop-pill"]' ? this._pill : null },
    closest(sel) { return sel.includes('aside') ? sidebarRoot : null },
    appendChild(el) { this._pill = el }
  }
  globalThis.MutationObserver = class {
    constructor(cb) { observerCb = cb }
    observe(target, opts) { observedTargets.push({ target, opts }) }
    disconnect() {}
  }
  globalThis.document = {
    body: { id: 'body' },
    createElement: () => fakeBtn,
    querySelector: sel => (sel === '[data-sessions-project]' ? fakeHeader : null),
    querySelectorAll: sel => {
      if (sel === '[data-sessions-project]') {
        queryAllCalls += 1
        return [fakeHeader]
      }
      return []
    }
  }

  const store = m.createStore({ rest: async () => SAMPLE_LOOPS })
  try {
    await store.fetchLoops()
    const dispose = m.syncProjectHeaderPills(store, { debounceMs: 30 })
    assert.ok(
      observedTargets.some(o => o.target === sidebarRoot && o.opts?.subtree === true),
      'observer should scope subtree observation to sidebar container when present'
    )
    assert.ok(
      observedTargets.some(o => o.target === sidebarParent && !o.opts?.subtree),
      'observer should also watch sidebar parent childList (subtree=false) to catch sidebar remount'
    )
    const initialQueries = queryAllCalls

    // Chat transcript mutations must be ignored completely (zero DOM scans)
    const chatNode = { closest: sel => (sel.includes('chat-panel') ? {} : null) }
    observerCb?.([{ type: 'childList', target: chatNode, addedNodes: [{}], removedNodes: [] }])
    await new Promise(r => setTimeout(r, 50))
    assert.equal(queryAllCalls, initialQueries, 'irrelevant chat mutations must not trigger DOM scans')

    // Rapid burst of 20 sidebar mutations must coalesce into a single debounced scan
    const sidebarNode = { closest: () => null }
    for (let i = 0; i < 20; i++) {
      observerCb?.([{ type: 'childList', target: sidebarNode, addedNodes: [{}], removedNodes: [] }])
    }
    await new Promise(r => setTimeout(r, 60))
    assert.equal(queryAllCalls, initialQueries + 1, '20 rapid mutations should coalesce into 1 debounced scan')
    dispose()
  } finally {
    globalThis.document = prevDoc
    globalThis.MutationObserver = prevMO
    store.dispose()
  }
})
