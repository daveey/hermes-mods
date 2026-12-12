import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount, route } from './sdk-mock.mjs'

const P = await loadPlugin()
const NOW = 1_700_000_000_000

const baseMachine = (name, extra = {}) => ({
  name,
  me: name === 'hub',
  state: 'active',
  reason: null,
  labels: name === 'hub' ? ['machine:hub'] : ['pool:worker'],
  pinned_only: false,
  slots: 4,
  slots_source: 'registry',
  waiting: 0,
  ineligible: 0,
  running: [],
  load: { cpu_load1: 2, cpus: 8, mem_used_pct: 40, disk_free_gb: 80, disk_total_gb: 200, at: NOW - 15_000, stale: false },
  ...extra
})

const viewOf = (...machines) => P.merge([{
  route,
  at: NOW,
  body: {
    gateways: { state: 'ready', waiting: 0, machines },
    ci: { state: 'not_configured', machines: [] }
  }
}], NOW)

test('workerTroubles: stale metrics (>30m warn, >1h bad, <=30m healthy, asleep ignored)', () => {
  const ok = baseMachine('w-ok', { load: { cpu_load1: 1, cpus: 8, disk_free_gb: 80, at: NOW - 10 * 60_000, stale: true } })
  assert.deepEqual(P.workerTroubles(ok, NOW), [])

  const warn = baseMachine('w-warn', { load: { cpu_load1: 1, cpus: 8, disk_free_gb: 10, at: NOW - 45 * 60_000, stale: true } })
  const wt = P.workerTroubles(warn, NOW)
  assert.equal(wt.length, 1, 'stale metrics suppresses stale low-disk alert')
  assert.equal(wt[0].kind, 'stale_metrics')
  assert.equal(wt[0].severity, 'warn')
  assert.equal(wt[0].badge, 'STALE 45m')

  const bad = baseMachine('w-bad', { load: { cpu_load1: 1, cpus: 8, disk_free_gb: 80, at: NOW - 3 * 3600_000, stale: true } })
  const bt = P.workerTroubles(bad, NOW)
  assert.equal(bt.length, 1)
  assert.equal(bt[0].kind, 'stale_metrics')
  assert.equal(bt[0].severity, 'bad')
  assert.equal(bt[0].badge, 'STALE 3h')

  const viaAge = baseMachine('w-age', { load: null, metrics_age_s: 7200 })
  assert.equal(P.workerTroubleSummary(viaAge, NOW)?.badge, 'STALE 2h')

  const asleep = baseMachine('mini', {
    state: 'asleep',
    claim_blocked_reason: 'disk_free_gb < 15',
    load: { cpu_load1: 1, cpus: 8, disk_free_gb: 10, at: NOW - 5 * 3600_000, stale: true }
  })
  assert.deepEqual(P.workerTroubles(asleep, NOW), [])

  const unknown = baseMachine('ghost', {
    state: 'unknown',
    claim_blocked_reason: 'disk_free_gb < 15',
    load: { cpu_load1: 1, cpus: 8, disk_free_gb: 10, at: NOW - 5_000, stale: false }
  })
  assert.deepEqual(P.workerTroubles(unknown, NOW), [])

  const drainingStale = baseMachine('drain-stale', {
    state: 'draining',
    load: { cpu_load1: 1, cpus: 8, disk_free_gb: 10, at: NOW - 45 * 60_000, stale: true }
  })
  assert.deepEqual(P.workerTroubles(drainingStale, NOW), [], 'stale disk reading on draining worker does not alert')
})

test('workerTroubles: stuck draining (idle >=15m warn, >=45m bad; busy >=2h warn; enrolling ignored)', () => {
  const freshIdle = baseMachine('macbook', { state: 'draining', hold_at: NOW - 5 * 60_000, hold_reason: 'rolling' })
  assert.deepEqual(P.workerTroubles(freshIdle, NOW), [])

  const idleWarn = baseMachine('macbook', { state: 'draining', hold_at: NOW - 20 * 60_000, hold_reason: 'cutover' })
  const iw = P.workerTroubleSummary(idleWarn, NOW)
  assert.equal(iw?.severity, 'warn')
  assert.equal(iw?.badge, 'STUCK DRAIN 20m')
  assert.match(iw?.tooltip, /stuck draining \(20m idle\): cutover/)

  const idleBad = baseMachine('mini', { state: 'draining', hold_at: NOW - 2 * 3600_000, hold_reason: 'PR179' })
  const ib = P.workerTroubleSummary(idleBad, NOW)
  assert.equal(ib?.severity, 'bad')
  assert.equal(ib?.badge, 'STUCK DRAIN 2h')
  assert.match(ib?.tooltip, /stuck draining \(2h idle\): PR179/)

  const busyShort = baseMachine('worker-a1', {
    state: 'draining', hold_at: NOW - 45 * 60_000, running: [{ board: 'hermes', task: 't_1', title: 'x' }]
  })
  assert.deepEqual(P.workerTroubles(busyShort, NOW), [])

  const busyLong = baseMachine('worker-a1', {
    state: 'draining', hold_at: NOW - 3 * 3600_000, running: [{ board: 'hermes', task: 't_1', title: 'x' }]
  })
  const bl = P.workerTroubleSummary(busyLong, NOW)
  assert.equal(bl?.severity, 'warn')
  assert.equal(bl?.badge, 'DRAIN 3h')
  assert.match(bl?.tooltip, /1 card still finishing/)

  const enrolling = baseMachine('worker-a3', {
    state: 'draining', hold_at: NOW - 2 * 3600_000, hold_reason: 'worker-scaler: enrolling i-123'
  })
  assert.deepEqual(P.workerTroubles(enrolling, NOW), [])
})

test('workerTroubles: healthy sentinels and empty/inactive hold objects do not false-alert', () => {
  for (const val of ['ok', 'OK', 'healthy', 'pass', 'passed', 'clear', 'none', 'false']) {
    assert.equal(P.workerTroubleSummary(baseMachine('w-hg', { health_guard: val }), NOW), null, `health_guard=${val}`)
    assert.equal(P.workerTroubleSummary(baseMachine('w-cb', { claim_blocked_reason: val }), NOW), null, `claim_blocked_reason=${val}`)
    assert.equal(P.workerTroubleSummary(baseMachine('w-ch', { claim_hold_reason: val }), NOW), null, `claim_hold_reason=${val}`)
    assert.equal(P.workerTroubleSummary(baseMachine('w-ah', { ambiguous_claim_hold: val }), NOW), null, `ambiguous_claim_hold=${val}`)
  }
  assert.equal(P.workerTroubleSummary(baseMachine('w-empty', { ambiguous_claim_hold: {} }), NOW), null)
  assert.equal(P.workerTroubleSummary(baseMachine('w-held-false', { ambiguous_claim_hold: { held: false } }), NOW), null)
  assert.equal(P.workerTroubleSummary(baseMachine('w-active-false', { ambiguous_claim_hold: { active: false, reason: 'old' } }), NOW), null)
})

test('workerTroubles: claim-blocked health guard, low disk, and claim errors/holds', () => {
  const blocked = baseMachine('w-blk', { metadata: { health_guard: { blocked: true, reason: 'disk_free_gb < 15' } } })
  const bs = P.workerTroubleSummary(blocked, NOW)
  assert.equal(bs.severity, 'bad')
  assert.equal(bs.badge, 'CLAIM BLOCKED')
  assert.match(bs.tooltip, /disk_free_gb < 15/)

  const okGuard = baseMachine('w-ok-hg', { health_guard: { ok: true, blocked: false } })
  assert.equal(P.workerTroubleSummary(okGuard, NOW), null)

  const lowRed = baseMachine('w-d13', { load: { cpu_load1: 1, cpus: 8, disk_free_gb: 13.2, disk_total_gb: 100, at: NOW - 5000, stale: false } })
  const lsRed = P.workerTroubleSummary(lowRed, NOW)
  assert.equal(lsRed.severity, 'bad')
  assert.equal(lsRed.badge, 'DISK 13G')
  assert.match(lsRed.tooltip, /13\.2 GB free/)

  const lowAmb = baseMachine('w-d24', { load: { cpu_load1: 1, cpus: 8, disk_free_gb: 24, disk_total_gb: 100, at: NOW - 5000, stale: false } })
  const lsAmb = P.workerTroubleSummary(lowAmb, NOW)
  assert.equal(lsAmb.severity, 'warn')
  assert.equal(lsAmb.badge, 'DISK 24G')

  const hold = baseMachine('w-hold', { metadata: { claim_hold_reason: 'ambiguous lease ack' } })
  const hs = P.workerTroubleSummary(hold, NOW)
  assert.equal(hs.severity, 'bad')
  assert.equal(hs.badge, 'CLAIM HOLD')
  assert.match(hs.tooltip, /ambiguous lease ack/)

  const errs = baseMachine('w-err', { claim_errors: { count: 4, last_error: '503 upstream' } })
  const es = P.workerTroubleSummary(errs, NOW)
  assert.equal(es.severity, 'bad')
  assert.equal(es.badge, 'CLAIM ERR ×4')
  assert.match(es.tooltip, /503 upstream/)
})

test('GatewayRow surfaces trouble inline in red/amber and hides severely stale metrics', async () => {
  const staleW = baseMachine('worker-stale', {
    load: { cpu_load1: 2, cpus: 8, mem_used_pct: 40, disk_free_gb: 90, disk_total_gb: 200, at: NOW - 3 * 3600_000, stale: true }
  })
  const blockedW = baseMachine('worker-blocked', {
    claim_blocked_reason: 'health guard: disk critically low',
    load: { cpu_load1: 2, cpus: 8, mem_used_pct: 40, disk_free_gb: 13, disk_total_gb: 200, at: NOW - 10_000, stale: false }
  })
  const warnDiskW = baseMachine('worker-disk24', {
    load: { cpu_load1: 2, cpus: 8, mem_used_pct: 40, disk_free_gb: 24, disk_total_gb: 200, at: NOW - 10_000, stale: false }
  })
  const healthyW = baseMachine('hub')

  const ui = await mount(React.createElement(P.Panel, { view: viewOf(healthyW, staleW, blockedW, warnDiskW), now: NOW }))
  try {
    const staleRow = ui.container.querySelector('[data-machine="worker-stale"]')
    assert.ok(staleRow.classList.contains('is-trouble-bad'))
    assert.equal(staleRow.querySelector('.hermes-fleet-trouble-badge')?.textContent, 'STALE 3h')
    assert.ok(staleRow.querySelector('.hermes-fleet-trouble-dot.is-bad'))
    // Stale (>30m) metrics must NOT render stale CPU/RAM/Disk as live healthy values.
    const staleMeters = [...staleRow.querySelectorAll(':scope > .hermes-fleet-meter')]
    assert.deepEqual(staleMeters.map((el) => el.textContent), ['–', '–', '–'])
    assert.ok(staleMeters.every((el) => el.classList.contains('is-trouble')))
    assert.equal(staleRow.children.length, ui.container.querySelectorAll('.hermes-fleet-cols > span').length)

    const blockedRow = ui.container.querySelector('[data-machine="worker-blocked"]')
    assert.ok(blockedRow.classList.contains('is-trouble-bad'))
    const badge = blockedRow.querySelector('.hermes-fleet-trouble-badge')
    assert.equal(badge?.textContent, 'CLAIM BLOCKED')
    assert.match(badge?.title || '', /health guard: disk critically low/)
    assert.match(blockedRow.querySelector(':scope > .hermes-fleet-info')?.dataset.tip || '', /health guard: disk critically low/)
    assert.ok(blockedRow.querySelector('[data-meter="disk"].is-disk-bad'))

    const warnRow = ui.container.querySelector('[data-machine="worker-disk24"]')
    assert.ok(warnRow.classList.contains('is-trouble-warn'))
    assert.equal(warnRow.querySelector('.hermes-fleet-trouble-badge')?.textContent, 'DISK 24G')
    assert.ok(warnRow.querySelector('[data-meter="disk"].is-disk-warn'))

    const healthyRow = ui.container.querySelector('[data-machine="hub"]')
    assert.ok(!healthyRow.classList.contains('is-trouble'))
    assert.equal(healthyRow.querySelector('.hermes-fleet-trouble-badge'), null)
    assert.equal(ui.container.querySelector('[data-slot="runners-stale-banner"]'), null, 'fresh snapshot has no stale banner')
    assert.equal(ui.container.querySelector('.hermes-fleet-gw.is-snapshot-stale'), null, 'fresh snapshot does not dim table')
  } finally {
    await ui.close()
  }
})

test('status bar pills and summarize surface troubled workers in red/amber with tooltip', async () => {
  const blockedW = baseMachine('worker-a1', { claim_blocked_reason: 'health_guard tripped' })
  const view = viewOf(baseMachine('hub'), blockedW)

  const sum = P.summarize(view, null, NOW)
  assert.equal(sum.tone, 'bad')
  assert.equal(sum.troubled, 1)

  const groups = P.pipGroups(view, null, NOW)
  const wGroup = groups.find((g) => g.name === 'worker-a1')
  assert.equal(wGroup.trouble, 'bad')
  assert.match(wGroup.title, /CLAIM BLOCKED/)
  assert.match(wGroup.title, /health_guard tripped/)

  const ui = await mount(React.createElement(P.PipChip, { groups }))
  try {
    const pill = ui.container.querySelector('[data-pip-machine="worker-a1"]')
    assert.ok(pill.classList.contains('is-trouble-bad'))
    assert.equal(pill.dataset.pipTrouble, 'bad')
    assert.match(pill.title, /health_guard tripped/)
    const hubPill = ui.container.querySelector('[data-pip-machine="hub"]')
    assert.ok(!hubPill.classList.contains('is-trouble-bad'))
  } finally {
    await ui.close()
  }
})

test('stale cached snapshot does not falsely paint healthy workers with per-worker STALE or STUCK DRAIN badges', async () => {
  const snapshotAt = NOW - 31 * 60_000
  const activeFresh = baseMachine('worker-a1', {
    load: { cpu_load1: 1.5, cpu_cores: 8, ram_used_pct: 50, disk_free_gb: 120, at: snapshotAt - 60_000, stale: false }
  })
  const drainingFresh = baseMachine('macbook', {
    state: 'draining',
    running: [],
    hold_reason: 'drain test',
    hold_at: snapshotAt - 60_000,
    load: { cpu_load1: 0.5, cpu_cores: 8, ram_used_pct: 40, disk_free_gb: 600, at: snapshotAt - 60_000, stale: false }
  })
  const view = {
    gateways: { state: 'stale', reason: 'last update 31m ago · Timed out', machines: [activeFresh, drainingFresh], events: [], at: snapshotAt },
    ci: { state: 'not_configured', machines: [] },
    at: NOW
  }

  assert.equal(P.summarize(view, null, NOW).troubled, 0)
  assert.deepEqual(P.pipGroups(view, null, NOW).map((g) => g.trouble), [null, null])

  const ui = await mount(React.createElement(P.Panel, { view, now: NOW }))
  try {
    const a1Row = ui.container.querySelector('[data-machine="worker-a1"]')
    assert.ok(!a1Row.classList.contains('is-trouble'), 'healthy worker in stale snapshot must not be marked troubled')
    assert.equal(a1Row.querySelector('.hermes-fleet-trouble-badge'), null)
    assert.equal(a1Row.querySelector('[data-meter="disk"]')?.textContent, '120 GB')

    const macRow = ui.container.querySelector('[data-machine="macbook"]')
    assert.ok(!macRow.classList.contains('is-trouble'), 'recently draining worker in stale snapshot must not show STUCK DRAIN')
    assert.equal(macRow.querySelector('.hermes-fleet-trouble-badge'), null)

    const banner = ui.container.querySelector('[data-slot="runners-stale-banner"]')
    assert.ok(banner, 'stale snapshot renders a prominent panel-level banner')
    assert.match(banner.textContent, /Cached snapshot \(31m old\)/)
    assert.match(banner.textContent, /Timed out/)
    assert.ok(ui.container.querySelector('.hermes-fleet-gw.is-snapshot-stale'), 'stale snapshot dims the worker table')
    assert.match(ui.container.querySelector('.hermes-fleet-foot')?.textContent || '', /Updated 31m ago/)
  } finally {
    await ui.close()
  }

  let retried = 0
  const uiRetry = await mount(React.createElement(P.Panel, { view, now: NOW, refreshing: false, onRefresh: () => { retried++ } }))
  try {
    const btn = uiRetry.container.querySelector('.hermes-fleet-retry')
    assert.ok(btn && !btn.disabled)
    assert.equal(btn.textContent, 'Retry')
    await React.act(async () => btn.click())
    assert.equal(retried, 1)
  } finally {
    await uiRetry.close()
  }

  const uiRefreshing = await mount(React.createElement(P.Panel, { view, now: NOW, refreshing: true, onRefresh: () => {} }))
  try {
    assert.match(uiRefreshing.container.querySelector('[data-slot="runners-refreshing"]')?.textContent || '', /Refreshing/)
    const btn = uiRefreshing.container.querySelector('.hermes-fleet-retry')
    assert.ok(btn?.disabled)
    assert.equal(btn.textContent, 'Refreshing…')
  } finally {
    await uiRefreshing.close()
  }

  // Healthy push-mode heartbeat window (e.g. 90s, inside PUSH_TRUST_MS = 120s) must not false-flash stale banner.
  const pushIdleView = {
    gateways: { state: 'ready', machines: [activeFresh], events: [], at: NOW - 90_000 },
    ci: { state: 'not_configured', machines: [] },
    at: NOW - 90_000
  }
  const uiPushIdle = await mount(React.createElement(P.Panel, { view: pushIdleView, now: NOW }))
  try {
    assert.equal(uiPushIdle.container.querySelector('[data-slot="runners-stale-banner"]'), null, '90s push-mode snapshot must not show stale banner')
    assert.equal(uiPushIdle.container.querySelector('.hermes-fleet-gw.is-snapshot-stale'), null)
  } finally {
    await uiPushIdle.close()
  }
})

test('WorkerTroubleSparkline renders "workers", 12-item sparkline, and problematic count with scaling height', async () => {
  const history = [0, 0, 1, 0, 0, 3, 2, 0, 0, 1, 2, 0]
  const view = {
    at: NOW,
    gateways: {
      state: 'ready',
      at: NOW,
      trouble_history: history.map((count, i) => ({ at: NOW - (11 - i) * 3_600_000, count })),
      machines: [
        baseMachine('w-1', { claim_hold_reason: 'claim_reply_lost_or_ambiguous' }),
        baseMachine('w-2', { claim_blocked_reason: 'high_load' }),
        baseMachine('w-ok')
      ]
    },
    ci: { state: 'ready', machines: [] }
  }
  const series = P.workerTroubleSeries(view, NOW)
  assert.equal(series.length, 12)
  assert.equal(series[11].count, 2, 'newest bucket reflects live problematic worker count')
  assert.equal(series[5].count, 3, 'historical peak preserved')

  const ui = await mount(React.createElement(P.WorkerTroubleSparkline, { series, count: 2, tone: 'bad' }))
  try {
    assert.equal(document.querySelector('.hermes-workers-chip-label')?.textContent, 'workers')
    assert.equal(document.querySelector('[data-workers-trouble-count]')?.textContent, '2')
    const bars = [...document.querySelectorAll('[data-spark="workers-trouble"] rect[data-spark-bar]')]
    assert.equal(bars.length, 12)
    const h0 = Number(bars[0].getAttribute('height'))
    const h1 = Number(bars[2].getAttribute('height'))
    const h2 = Number(bars[11].getAttribute('height'))
    const h3 = Number(bars[5].getAttribute('height'))
    assert.ok(h0 < h1 && h1 < h2 && h2 < h3, `expected height 0 < 1 < 2 < 3, got ${h0}, ${h1}, ${h2}, ${h3}`)
    assert.ok(bars[0].classList.contains('is-zero'))
    assert.ok(bars[11].classList.contains('is-bad'))
  } finally {
    await ui.close()
  }
})
