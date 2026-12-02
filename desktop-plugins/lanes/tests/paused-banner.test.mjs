import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin({ SIDEBAR_SECTIONS_TOP_AREA: 'sidebar.sections.top', SIDEBAR_SECTIONS_AREA: 'sidebar.sections' })

const makeSnap = (lanes) => ({
  configured: true,
  planner: { notes: [] },
  status: { run: 1, you: 0 },
  totals: { not_ready: 4, running: 1, open: 5 },
  spend: { hour: 0.5, day: 2.0, week: 10.0 },
  sidebar: { cost_today: 2.0, idle_lanes: [] },
  governors: { holds: {}, fleet: [], stale_sources: [], held_total: 0, fleet_stop: false },
  lanes
})

test('pausedLaneNames extracts paused lane names cleanly', () => {
  assert.deepEqual(P.pausedLaneNames(null), [])
  assert.deepEqual(P.pausedLaneNames(makeSnap({ work: { paused: false }, infra: { paused: true }, research: { paused: true } })), ['infra', 'research'])
})

test('SidebarView renders PAUSED badge even when collapsed and LANE PAUSED banner + row badge when expanded', async () => {
  localStorage.clear()
  const snap = makeSnap({
    work: { share: 50, paused: true, open: 3, not_ready: 3, status: { run: 0, you: 0 }, actual: 0, target: 0, governor_held: 0, holds: [], limits: { max_workers: 4 } },
    infra: { share: 50, paused: false, open: 2, not_ready: 1, status: { run: 1, you: 0 }, actual: 1, target: 1, governor_held: 0, holds: [], limits: { max_workers: 4 } }
  })

  const collapsed = await mount(React.createElement(P.SidebarView, { snap, error: '', open: false, setOpen() {} }))
  try {
    const badge = collapsed.container.querySelector('[data-lanes-paused-badge]')
    assert.ok(badge, 'collapsed LANES heading shows PAUSED badge')
    assert.equal(badge.textContent, 'PAUSED: work')
    assert.equal(collapsed.container.querySelector('[data-lanes-paused-banner]'), null)
  } finally {
    await collapsed.close()
  }

  const expanded = await mount(React.createElement(P.SidebarView, { snap, error: '', open: true, setOpen() {} }))
  try {
    const banner = expanded.container.querySelector('[data-lanes-paused-banner="work"]')
    assert.ok(banner, 'expanded LANES body shows LANE PAUSED banner')
    assert.match(banner.textContent, /LANE PAUSED.*work/)
    const workRow = expanded.container.querySelector('[data-sidebar-lane="work"]')
    assert.equal(workRow.getAttribute('data-paused'), '1')
    assert.equal(workRow.querySelector('[data-lane-paused-badge="work"]')?.textContent, 'PAUSED')
    const infraRow = expanded.container.querySelector('[data-sidebar-lane="infra"]')
    assert.equal(infraRow.getAttribute('data-paused'), '0')
    assert.equal(infraRow.querySelector('[data-lane-paused-badge="infra"]'), null)
  } finally {
    await expanded.close()
  }
})

test('SidebarView shows N PAUSED badge when multiple lanes are paused and hides banner when none are paused', async () => {
  const multiSnap = makeSnap({
    work: { share: 50, paused: true, open: 2, not_ready: 2, status: { run: 0, you: 0 }, governor_held: 0, holds: [], limits: { max_workers: 2 } },
    infra: { share: 50, paused: true, open: 1, not_ready: 1, status: { run: 0, you: 0 }, governor_held: 0, holds: [], limits: { max_workers: 2 } }
  })
  const multi = await mount(React.createElement(P.SidebarView, { snap: multiSnap, error: '', open: true, setOpen() {} }))
  try {
    assert.equal(multi.container.querySelector('[data-lanes-paused-badge]').textContent, '2 PAUSED')
    assert.match(multi.container.querySelector('[data-lanes-paused-banner="work,infra"]').textContent, /LANES PAUSED.*work, infra/)
  } finally {
    await multi.close()
  }

  const unpausedSnap = makeSnap({
    work: { share: 100, paused: false, open: 2, not_ready: 1, status: { run: 1, you: 0 }, governor_held: 0, holds: [], limits: { max_workers: 2 } }
  })
  const clean = await mount(React.createElement(P.SidebarView, { snap: unpausedSnap, error: '', open: true, setOpen() {} }))
  try {
    assert.equal(clean.container.querySelector('[data-lanes-paused-badge]'), null)
    assert.equal(clean.container.querySelector('[data-lanes-paused-banner]'), null)
  } finally {
    await clean.close()
  }
})

test('MiniPill and expanded Panel surface paused lane indicators', async () => {
  const snap = makeSnap({
    work: { share: 50, paused: true, open: 3, running: 0, not_ready: 3, blocked_on_you: 0, actual: 0, target: 0 }
  })
  const pane = await mount(React.createElement('div', null,
    React.createElement(P.MiniPill, { row: { name: 'work', ...snap.lanes.work }, onToggle() {}, selected: false, dimmed: false }),
    React.createElement(P.Panel, { snap, windowHours: 24, onWindow() {}, onApply: async () => true, saving: false, error: '' })
  ))
  try {
    const pill = pane.container.querySelector('[data-lane-pill="work"]')
    assert.equal(pill.getAttribute('data-paused'), '1')
    assert.equal(pill.querySelector('[data-lane-paused-badge="work"]')?.textContent, 'PAUSED')
    const banner = pane.container.querySelector('[data-lanes-paused-banner="work"]')
    assert.ok(banner, 'expanded top Panel renders LANE PAUSED banner')
    assert.match(banner.textContent, /LANE PAUSED.*work/)
  } finally {
    await pane.close()
  }
})
