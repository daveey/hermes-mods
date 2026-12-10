import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, all, text, slot, SAMPLE_LOOPS, SAMPLE_VIEW } from './helpers/loops-ui.mjs'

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
