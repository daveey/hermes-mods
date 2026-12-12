import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, text, slot, byAction } from './helpers/loops-ui.mjs'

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
