import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, render, all, text, slot, byAction, SAMPLE_LOOPS, SAMPLE_VIEW, FLEET_BODY } from './helpers/loops-ui.mjs'

test('LoopsPage covers exact v2 build_unified_view schema across portfolio, detail (4 tabs), setup wizard, and matchLoopForEntry', async () => {
  const restCalls = []
  const navCalls = []
  const prevNav = host.navigate
  host.navigate = p => navCalls.push(p)

  const fleetCalls = []
  const ctx = {
    api: async req => { fleetCalls.push(req); return FLEET_BODY },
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
    await new Promise(r => setTimeout(r, 20)) // fetchLoops starts the fleet read in the background
    const fleetReads = fleetCalls.filter(r => r.path.startsWith('/api/plugins/runners/'))
    assert.equal(fleetReads.length, 1, 'fetchLoops triggers exactly one fleet read')
    assert.equal(fleetReads[0].path, '/api/plugins/runners/v1/fleet?profile=default')
    const portTree = render(m.LoopsPage({ store }))
    assert.equal(portTree.props['data-mode'], 'portfolio')
    assert.equal(slot(portTree, 'loops-portfolio-kpis').length, 1)
    assert.match(text(slot(portTree, 'portfolio-kpi-progress')[0]), /49\/120 \(41%\)/)
    assert.match(text(slot(portTree, 'portfolio-kpi-throughput')[0]), /\+18 today/)
    assert.match(text(slot(portTree, 'portfolio-kpi-health')[0]), /2 CB tripped/)
    assert.match(text(slot(portTree, 'portfolio-worker-fleet')[0]), /worker-a2 12\/16/)
    assert.match(text(slot(portTree, 'portfolio-worker-fleet')[0]), /worker-a3 0\/4 \(draining\)/)
    assert.match(text(slot(portTree, 'portfolio-worker-fleet')[0]), /2 unmatched ready/)
    assert.doesNotMatch(text(slot(portTree, 'portfolio-worker-fleet')[0]), /legacy-loop-worker|registry-only/)
    assert.match(text(slot(portTree, 'portfolio-kpi-execution')[0]), /12\/20 active/)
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

    // A missing lane displays its status without offering a mutation.
    for (const action of ['register-aurora-lane', 'clear-legacy-concurrency', 'toggle-loop-pause']) {
      assert.equal(byAction(progTree, action).length, 0)
    }
    assert.equal(slot(progTree, 'concurrency-pip').length, 0)
    assert.equal(byAction(progTree, 'concurrency-dec').length, 0)
    assert.equal(byAction(progTree, 'concurrency-inc').length, 0)
    store.$loopViewByLane.set({ babybear: { ...SAMPLE_VIEW, lane_summary: { ...SAMPLE_VIEW.lane_summary, available_actions: ['clear_concurrency'] }, lane_status: 'active', gateway: store.$loopsGateway.get() || 'local' } })
    const selectedGateway = store.$loopsGateway.get()
    store.$loopsGateway.set('other-gateway')
    const foreignTree = render(m.LoopsPage({ store }))
    assert.equal(byAction(foreignTree, 'toggle-loop-pause').length, 0)
    store.$loopsGateway.set(selectedGateway)
    const activeTree = render(m.LoopsPage({ store }))
    await byAction(activeTree, 'clear-legacy-concurrency')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/lanes/babybear/throttle' && c.method === 'PUT' && c.body?.mode === 'uncapped'))
    assert.equal(restCalls.some(c => c.body?.max_concurrent_runs != null), false)
    await byAction(activeTree, 'toggle-loop-pause')[0].props.onClick()
    assert.ok(restCalls.some(c => c.path === '/lanes/babybear/pause' && c.method === 'POST'))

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
    // 9 (babybear) + 5 (hermes) + 1 (zero-capped) + 6 (default) + 3 (fresh-active) + 2 (capped-lane) = 26 running.
    // Lane caps are never summed into capacity; without a fleet projection the KPI says so.
    assert.match(kpiExec, /26 active · fleet unavailable/)
    assert.doesNotMatch(kpiExec, /26\/24/)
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
    assert.equal(slot(dagTree, 'loops-dag-legend').length, 1)
    assert.match(text(slot(dagTree, 'loops-dag-legend')[0]), /Running.*Ready.*Scheduled \/ CI.*Blocked.*Dep-gated.*Done/)
    // Boxes use color + legend only (only the title + optional compact →N fanout count render inside boxes)
    assert.deepEqual(
      Object.fromEntries(dagNodes.map(n => [n.props['data-node-key'], text(n)])),
      { c1: 'Upgrade Paper→1', c2: 'Server Write', c3: 'Ready Leaf' }
    )

    // Selecting a node without direct status also shows resolved status in the inspector
    store.$selectedDagKey.set('c1')
    const selectedTree = render(m.LoopsPage({ store }))
    assert.match(text(slot(selectedTree, 'loops-dag-inspector')[0]), /Status: running/)
  } finally {
    store.dispose()
  }
})

test('LoopsDagView & Swimlanes collapse completed tasks and completed milestones into clickable stacks by default', async () => {
  const store = m.createStore({
    rest: async path => {
      if (path === '/loops' || path.startsWith('/loops?')) {
        return { loops: [{ lane: 'craftmax', running: 2, ready: 1, blocked: 1, max_concurrent_runs: null, status: 'active' }] }
      }
      if (path.startsWith('/loops/view')) {
        return {
          ...SAMPLE_VIEW,
          lane: 'craftmax',
          telemetry: {
            ...SAMPLE_VIEW.telemetry,
            groups: [
              { id: 'M0', name: 'M0 Foundation', done: 4, total: 4 },
              { id: 'M1', name: 'M1 Packaging', done: 6, total: 6 },
              { id: 'M2', name: 'M2 Runtime', done: 1, running: 2, total: 5 }
            ],
            cards: [
              { id: 'd1', title: 'Package Bundle', st: 'done', ms: 'M0' },
              { id: 'd2', title: 'Prereq D1', st: 'done', ms: 'M0' },
              { id: 'd3', title: 'Restore Green', st: 'settled', ms: 'M1' },
              { id: 'r1', title: '#45 Closeout', st: 'running', ms: 'M2' },
              { id: 's1', title: '#71 Leaf Act', st: 'scheduled', ms: 'M2' },
              { id: 'b1', title: 'Filter Output', st: 'blocked', ms: 'M2' }
            ],
            dagNodes: [
              { key: 'd1', title: 'Package Bundle', depth: 0, deps: [] },
              { key: 'd2', title: 'Prereq D1', depth: 0, deps: [] },
              { key: 'd3', title: 'Restore Green', depth: 1, deps: ['d1'] },
              { key: 'r1', title: '#45 Closeout', depth: 2, deps: ['d1', 'd3'] },
              { key: 's1', title: '#71 Leaf Act', depth: 1, deps: ['d2'] },
              { key: 'b1', title: 'Filter Output', depth: 3, deps: ['r1', 's1'] }
            ]
          }
        }
      }
      return { ok: true }
    }
  })

  try {
    await store.fetchLoops()
    store.openLoopDetail('craftmax', 'progress')
    await store.fetchLoopView('craftmax')

    // 1. Flight Deck Swimlanes: M0 & M1 (100% done) collapse into a single stack by default; M2 stays visible
    const progStacked = render(m.LoopsPage({ store }))
    // Uncapped lane (max_concurrent_runs: null) formats Live Execution as "N active" (never "N/null active")
    const liveExecText = text(slot(progStacked, 'kpi-live-exec')[0])
    assert.doesNotMatch(liveExecText, /\/null/)
    assert.match(liveExecText, /\d+ active/)
    const swimStacks = slot(progStacked, 'loops-swimlane-done-stack')
    assert.equal(swimStacks.length, 1, 'completed swimlanes collapse into one stack')
    assert.equal(swimStacks[0].props['data-completed-count'], 2)
    assert.match(text(swimStacks[0]), /✓ 2 done.*3\/3 \(100%\)/)
    assert.equal(slot(progStacked, 'loops-swimlane-row').length, 1, 'only incomplete swimlane M2 renders individually while stacked')
    assert.match(text(slot(progStacked, 'loops-swimlane-row')[0]), /M2 Runtime/)

    // Clicking the swimlane stack unstacks M0, M1, M2; clicking header toggle re-stacks
    swimStacks[0].props.onClick()
    const progUnstacked = render(m.LoopsPage({ store }))
    assert.equal(slot(progUnstacked, 'loops-swimlane-done-stack').length, 0)
    assert.equal(slot(progUnstacked, 'loops-swimlane-row').length, 3)
    byAction(progUnstacked, 'toggle-completed-milestones-stack')[0].props.onClick()
    assert.equal(slot(render(m.LoopsPage({ store })), 'loops-swimlane-done-stack').length, 1)

    // 2. DAG View: 3 done nodes (d1, d2, d3) collapse into one stack by default; 3 active nodes (r1, s1, b1) render individually
    store.$selectedLoopTab.set('dag')
    const dagStacked = render(m.LoopsPage({ store }))
    const doneStacks = slot(dagStacked, 'dag-done-stack')
    assert.equal(doneStacks.length, 1, 'completed DAG nodes aggregate into one stack by default')
    assert.equal(doneStacks[0].props['data-done-count'], 3)
    assert.match(text(doneStacks[0]), /✓ 3 done/)
    const visibleActiveNodes = slot(dagStacked, 'dag-node')
    assert.deepEqual(visibleActiveNodes.map(n => n.props['data-node-key']).sort(), ['b1', 'r1', 's1'])
    for (const n of visibleActiveNodes) {
      assert.doesNotMatch(text(n), /\b(running|scheduled|blocked|done|settled)\b/i)
    }

    // Selecting r1 highlights the Done Stack as upstream (since d1 & d3 feed r1) and b1 as downstream
    store.$selectedDagKey.set('r1')
    const dagWithActiveSel = render(m.LoopsPage({ store }))
    assert.equal(slot(dagWithActiveSel, 'dag-done-stack')[0].props['data-blast'], 'upstream')
    const b1Node = slot(dagWithActiveSel, 'dag-node').find(n => n.props['data-node-key'] === 'b1')
    assert.equal(b1Node.props['data-blast'], 'downstream')
    store.$selectedDagKey.set(null)

    // Clicking the Done Stack unstacks all 6 individual nodes
    doneStacks[0].props.onClick()
    const dagUnstacked = render(m.LoopsPage({ store }))
    assert.equal(slot(dagUnstacked, 'dag-done-stack').length, 0)
    assert.equal(slot(dagUnstacked, 'dag-node').length, 6)

    // Clicking "Stack 3 done" collapses them back into the single stack
    const toggleBtn = byAction(dagUnstacked, 'dag-toggle-done-stack')[0]
    assert.match(text(toggleBtn), /Stack 3 done/)
    toggleBtn.props.onClick()
    const dagRestacked = render(m.LoopsPage({ store }))
    assert.equal(slot(dagRestacked, 'dag-done-stack').length, 1)
    assert.equal(slot(dagRestacked, 'dag-node').length, 3)

    // Externally jumping to an individual done node reveals it unstacked; clicking "Stack 3 done" clears selection & re-stacks
    store.$selectedDagKey.set('d2')
    const dagAutoRevealed = render(m.LoopsPage({ store }))
    assert.equal(slot(dagAutoRevealed, 'dag-done-stack').length, 0)
    assert.equal(slot(dagAutoRevealed, 'dag-node').find(n => n.props['data-node-key'] === 'd2').props['data-blast'], 'selected')
    byAction(dagAutoRevealed, 'dag-toggle-done-stack')[0].props.onClick()
    assert.equal(store.$selectedDagKey.get(), null)
    assert.equal(slot(render(m.LoopsPage({ store })), 'dag-done-stack').length, 1)
  } finally {
    store.dispose()
  }
})