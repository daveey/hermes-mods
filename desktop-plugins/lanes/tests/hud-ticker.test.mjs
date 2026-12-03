import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React, host } from './sdk-mock.mjs'

const P = await loadPlugin({
  SIDEBAR_SECTIONS_TOP_AREA: 'sidebar.sections.top',
  SIDEBAR_SECTIONS_AREA: 'sidebar.sections',
  SESSIONS_TAB_STRIP_AREA: 'sessions.tabStrip',
  SESSION_FILTER_AREA: 'sidebar.filter'
})

const auroraSnap = (overrides = {}) => ({
  configured: true,
  source: 'aurora',
  planner: { source: 'aurora', mode: 'control-plane' },
  hours: 24,
  window: '24h',
  status: { you: 1, ext: 2, gate: 0, worker: 8, run: 12, dep: 20, park: 5, triage: 0, other: 0 },
  gates: [],
  totals: { running: 12, ready: 8, held: 0, blocked_on_you: 1, not_ready: 27, open: 48, fleet_cap: 16, fleet_running: 12 },
  sidebar: { idle_lanes: ['askeve', 'hermes', 'research'], fleet_cap: 16, fleet_running: 12, cost_today: null },
  governors: { available: true, state: 'healthy', source: 'aurora', held_total: 0, rows: [], scope: [] },
  flow_complete: true,
  lanes: {
    askeve: { name: 'askeve', share: 15, paused: false, gated: true, admitted_today: 0, admit_per_day: null, require_human_approval: true, running: 0, ready: 0, held: 0, blocked_on_you: 0, not_ready: 0, open: 0, status: { run: 0, you: 0, worker: 0, gate: 0 }, gates: [] },
    babybear: { name: 'babybear', share: 50, paused: false, gated: false, admitted_today: 32, admit_per_day: null, require_human_approval: false, running: 2, ready: 8, held: 0, blocked_on_you: 1, not_ready: 14, open: 25, status: { run: 2, you: 1, worker: 8, dep: 10, park: 4, gate: 0 }, gates: [] },
    coglet: { name: 'coglet', share: 20, paused: false, gated: false, admitted_today: 3, admit_per_day: null, require_human_approval: false, running: 1, ready: 0, held: 0, blocked_on_you: 0, not_ready: 2, open: 3, status: { run: 1, you: 0, worker: 0, ext: 2, gate: 0 }, gates: [] },
    default: { name: 'default', share: 10, paused: false, gated: false, admitted_today: 112, admit_per_day: null, require_human_approval: false, running: 9, ready: 0, held: 0, blocked_on_you: 0, not_ready: 11, open: 20, status: { run: 9, you: 0, worker: 0, dep: 10, park: 1, gate: 0 }, gates: [] },
    hermes: { name: 'hermes', share: 15, paused: false, gated: false, admitted_today: 1, admit_per_day: 50, require_human_approval: false, running: 0, ready: 0, held: 0, blocked_on_you: 0, not_ready: 0, open: 0, status: { run: 0, you: 0, worker: 0, gate: 0 }, gates: [] },
    research: { name: 'research', share: 10, paused: false, gated: false, admitted_today: 0, admit_per_day: null, require_human_approval: false, running: 0, ready: 0, held: 0, blocked_on_you: 0, not_ready: 0, open: 0, status: { run: 0, you: 0, worker: 0, gate: 0 }, gates: [] }
  },
  ...overrides
})

function makeHarness(initial) {
  let current = initial
  let push
  const writes = []
  const ctx = {
    onDispose() {},
    register() { return () => {} },
    rest: async (path, opts) => {
      if (opts?.method === 'PUT') {
        const lane = decodeURIComponent(path.split('/').pop())
        writes.push([lane, opts.body])
        current = {
          ...current,
          lanes: {
            ...current.lanes,
            [lane]: { ...current.lanes[lane], ...opts.body }
          }
        }
        return current
      }
      return current
    }
  }
  P.sourceFor(ctx).subscribe = (_params, cb) => {
    push = cb
    cb(current)
    return Object.assign(() => {}, {
      update() {},
      refresh: async () => { cb(current) }
    })
  }
  return { ctx, writes, push: (next, err) => { current = next; push(next, err) } }
}

test('summarizeHud formats active lane shorthand sorted by running count and omits idle lanes', () => {
  const s = P.summarizeHud(auroraSnap())
  assert.equal(s.ready, true)
  assert.equal(s.text, 'def 9 · bb 2 · cg 1')
  assert.equal(s.exceptions.length, 0)
  assert.equal(s.segments.length, 3)
  assert.equal(Math.round(s.segments[0].pct), 75) // 9 of 12
  assert.equal(Math.round(s.segments[1].pct), 17) // 2 of 12
  assert.equal(Math.round(s.segments[2].pct), 8)  // 1 of 12

  // 4+ active lanes caps inline ticker to top 3 + "+N"
  const four = auroraSnap()
  four.lanes.hermes = { ...four.lanes.hermes, running: 4, status: { run: 4 } }
  const s4 = P.summarizeHud(four)
  assert.equal(s4.text, 'def 9 · hm 4 · bb 2 +1')

  // All idle shows quiet "0 running" with dimmed target segments
  const idle = auroraSnap({ status: { run: 0, worker: 0, you: 0 }, totals: { running: 0, ready: 0, held: 0 } })
  for (const k of Object.keys(idle.lanes)) idle.lanes[k] = { ...idle.lanes[k], running: 0, ready: 0, status: { run: 0, you: 0 } }
  const sIdle = P.summarizeHud(idle)
  assert.equal(sIdle.text, '0 running')
  assert.equal(sIdle.isIdle, true)
  assert.ok(sIdle.segments.every((seg) => seg.dim === true))
})

test('SidebarAlerts renders 0px (null) when healthy, even when fleet host_slots are busy', async () => {
  localStorage.clear()
  const busyFleet = auroraSnap({
    governors: {
      available: true,
      held_total: 2,
      fleet_stop: false,
      fleet: [{ id: 'host_slots', name: 'Host slots', group: 'fleet_dial', count: 2, reading: 16, threshold: 16 }]
    }
  })
  const h = makeHarness(busyFleet)
  const sidebar = await mount(React.createElement(P.SidebarAlerts, { ctx: h.ctx }))
  try {
    assert.equal(sidebar.container.innerHTML, '', 'healthy sidebar renders literally zero DOM elements')
  } finally {
    await sidebar.close()
  }
})

test('SidebarAlerts surfaces paused lanes, named lane gates, safety stops, and faults, with 1-click Resume and HUD open', async () => {
  localStorage.clear()
  const excSnap = auroraSnap({
    gates: [{ lane: 'hermes', kind: 'lane_gate', count: 9, admitted_today: 2, admit_per_day: 50, unlinked: {} }],
    governors: {
      available: true,
      held_total: 9,
      fleet_stop: true,
      fleet: [{ id: 'core_update_drain', name: 'Core update drain', group: 'safety', stop: true, count: 0 }]
    }
  })
  excSnap.lanes.babybear = { ...excSnap.lanes.babybear, paused: true }
  excSnap.lanes.coglet = {
    ...excSnap.lanes.coglet,
    holds: [{ id: 'unassigned', name: 'Unassigned', group: 'fault', count: 2 }]
  }

  const h = makeHarness(excSnap)
  await P.sourceFor(h.ctx).read(24, '24h', true)
  let showFired = 0
  const onShow = () => { showFired++ }
  window.addEventListener('hermes-show-lanes', onShow)
  const sidebar = await mount(React.createElement(P.SidebarAlerts, { ctx: h.ctx }))
  try {
    const alerts = [...sidebar.container.querySelectorAll('[data-lanes-alert]')].map((el) => el.dataset.lanesAlert)
    assert.deepEqual(alerts, ['fleet_stop', 'fault', 'paused', 'gate'])
    assert.match(sidebar.container.querySelector('[data-lanes-alert="fleet_stop"]').textContent, /Fleet stopped · Core update drain/)
    assert.match(sidebar.container.querySelector('[data-lanes-alert="fault"]').textContent, /2 can't start \(coglet\)/)
    assert.match(sidebar.container.querySelector('[data-lanes-paused-banner="babybear"]').textContent, /LANE PAUSED · babybear/)
    // Gate banner names both the lane and the gate + admitted/budget per user spec (never bare "9 held")
    assert.match(sidebar.container.querySelector('[data-lanes-alert="gate"]').textContent, /hermes lane gate: 9 \(2\/50 admitted today\)/)

    // Clicking a banner dispatches hermes-show-lanes to open the HUD popover
    await sidebar.click(sidebar.container.querySelector('[data-lanes-alert="gate"] .lanes-alert-main'))
    assert.equal(showFired, 1)

    // Clicking Resume on the paused alert writes { paused: false } and clears the paused banner
    await sidebar.click(sidebar.container.querySelector('[data-lanes-alert="paused"] .lanes-alert-action'))
    assert.deepEqual(h.writes, [['babybear', { paused: false }]])
    assert.equal(sidebar.container.querySelector('[data-lanes-alert="paused"]'), null)
  } finally {
    window.removeEventListener('hermes-show-lanes', onShow)
    await sidebar.close()
  }
})

test('LanesHud chip opens Aurora-clean popover without dead spend dashes or unsupported limit fields, and steers shares/pause', async () => {
  localStorage.clear()
  host.navigated.length = 0
  const h = makeHarness(auroraSnap())
  await P.sourceFor(h.ctx).read(24, '24h', true)
  const hud = await mount(React.createElement(P.LanesHud, { ctx: h.ctx }))
  try {
    const chip = hud.container.querySelector('[data-slot="lanes-hud-chip"]')
    assert.ok(chip)
    assert.match(chip.textContent, /Lanes: def 9 · bb 2 · cg 1/)

    // Open via palette/shortcut event
    await React.act(async () => window.dispatchEvent(new CustomEvent('hermes-show-lanes')))
    await hud.flush()
    const pop = document.querySelector('[data-slot="lanes-popover"]')
    assert.ok(pop, 'popover renders in portal')
    assert.match(pop.querySelector('[data-hud-totals]').textContent, /12 running · 8 ready · 1 you/)

    // No fake 6h/24h/7d window buttons or spend "—" columns in Aurora mode
    assert.equal(pop.querySelector('.lanes-sb-window'), null, 'no dead window toolbar in Aurora mode')
    assert.equal(pop.querySelector('.lanes-cost'), null, 'no "—" spend columns when spend is null')

    // Active lanes shown; 3 idle lanes tucked behind toggle
    assert.equal(pop.querySelectorAll('[data-hud-lane]').length, 3)
    const idleBtn = pop.querySelector('.lanes-pop-idlebtn')
    assert.match(idleBtn.textContent, /3 idle lanes \(askeve, hermes, research\)/)
    await hud.click(idleBtn)
    assert.equal(pop.querySelectorAll('[data-hud-lane]').length, 6)

    // Pause babybear directly from its row
    await hud.click(pop.querySelector('[aria-label="Pause babybear"]'))
    assert.deepEqual(h.writes.at(-1), ['babybear', { paused: true }])
    assert.ok(pop.querySelector('[data-lanes-paused-banner="babybear"]'))

    // Expand babybear details: Aurora mode exposes share + admit / day, never unsupported max_workers / usd_per_day
    await hud.click(pop.querySelector('[aria-label="More babybear controls"]'))
    assert.ok(pop.querySelector('[aria-label="babybear admit / day"]'))
    assert.equal(pop.querySelector('[aria-label="babybear max workers"]'), null, 'unsupported max_workers omitted in Aurora mode')
    assert.equal(pop.querySelector('[aria-label="babybear $ / day"]'), null, 'unsupported usd_per_day omitted in Aurora mode')

    // Adjust babybear share slider and commit on pointerup
    const slider = pop.querySelector('[aria-label="babybear share weight"]')
    await React.act(async () => {
      Object.getOwnPropertyDescriptor(globalThis.HTMLInputElement.prototype, 'value').set.call(slider, '65')
      slider.dispatchEvent(new globalThis.window.Event('change', { bubbles: true }))
    })
    await hud.event(slider, 'pointerup')
    assert.deepEqual(h.writes.at(-1), ['babybear', { share: 65 }])

    // Board button navigates to /kanban and closes popover
    await hud.click(pop.querySelector('.lanes-pop-board'))
    assert.deepEqual(host.navigated, ['/kanban'])
    assert.equal(document.querySelector('[data-slot="lanes-popover"]'), null)
  } finally {
    await hud.close()
    localStorage.clear()
  }
})
