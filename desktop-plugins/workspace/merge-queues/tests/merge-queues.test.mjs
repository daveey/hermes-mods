// Merge queues Desktop plugin: chip model, transport (push trust, backoff), and the rendered panel.
import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount } from './sdk-mock.mjs'

const P = await loadPlugin()
const NOW = Date.parse('2026-11-20T06:00:00Z')
const T = NOW / 1000
const FEED = 'gw:1'

const entry = (over = {}) => ({
  position: 1, number: 7, title: 'Add widgets', url: 'https://github.com/acme/widgets/pull/7', state: 'AWAITING_CHECKS',
  enqueued_at: T - 2400, wait_s: 2400, alarm: true, stalled: false, candidates: [],
  slowest: { name: 'CI / macos', phase: 'running', elapsed_s: 1740, runner: 'macos-latest', pool: 'GitHub macOS', step: 'Test',
    url: 'https://github.com/acme/widgets/actions/runs/1/job/2' },
  segments: { wait_s: 300, run_s: 1740, failed: false }, ...over
})
const status = (over = {}) => ({
  contract_version: 1, configured: true, feed: FEED, range: '24h', generated_at: T - 10, stale: false, stale_reason: null,
  rate_limit: { remaining: 4200 }, poll_interval_s: 45,
  summary: { total_queued: 2, oldest_wait_s: 2400, merged: 12, merges_per_hour: 0.5, cycle_median_s: 1800, cycle_p90_s: 5400,
    severity: 'bad', runner_wait: [{ pool: 'GitHub macOS', short: 'GH macOS', queued: 1, in_progress: 1, max_wait_s: 660 }] },
  bottlenecks: [{ kind: 'poison_pill', severity: 'red', repo: 'acme/widgets', title: 'widgets #9 is blocking 1 PR',
    detail: 'test failed', url: 'https://github.com/acme/widgets/pull/9' }],
  repos: [
    { repo: 'acme/widgets', branch: 'main', mode: 'native_mq', strategy: 'HEADGREEN', depth: 2, severity: 'blocked',
      url: 'https://github.com/acme/widgets', main_health: { state: 'success', url: 'https://github.com/acme/widgets/actions' },
      throughput: { merged: 12, merged_24h: 12, cycle_median_s: 1800 },
      runner_wait: { 'GitHub macOS': { queued: 1, in_progress: 1, max_wait_s: 660 } },
      entries: [entry({ number: 9, state: 'UNMERGEABLE', slowest: { name: 'test', phase: 'failed', elapsed_s: 60, url: 'https://github.com/x' },
        segments: { wait_s: 5, run_s: 60, failed: true } }), entry({ position: 2 })] },
    { repo: 'acme/gadgets', branch: 'main', mode: 'pr_queue', depth: 0, severity: 'idle', entries: [] }
  ],
  time_breakdown: { 'acme/widgets': { jobs: [{ workflow: 'CI', job: 'macos', pool: 'GitHub macOS', median_queue_s: 600, median_run_s: 900, n: 4 }],
    pools: [{ pool: 'GitHub macOS', median_queue_s: 600, p90_queue_s: 900 }], queue_s: 2400, run_s: 3600, queue_share: 0.4 } },
  ...over
})
const hostWith = (ids = ['c1']) => ({ profileRoutes: async () => ids.map((id) => ({ connectionId: id, targetProfile: 'default' })) })

test('train backlog collapses waiting PRs by default, shows aggregation counts, and expands on click', async () => {
  const rows = [
    entry({ number: 1, position: null, train_state: 'testing', lane: 'priority', lane_position: null,
      position_text: 'in line candidate abc (CI PR #90, validating)', enqueued_at: T - 8 * 3600, slowest: null, segments: null }),
    entry({ number: 2, position: 2, state: 'UNMERGEABLE', train_state: 'held', lane: 'priority', lane_position: 2,
      hold_reason: 'validate failed', slowest: null, segments: null }),
    entry({ number: 3, position: 10, state: 'QUEUED', train_state: 'queued', lane: 'priority', lane_position: 10,
      enqueued_at: T - 3 * 3600, slowest: null, segments: null }),
    entry({ number: 4, position: 12, state: 'QUEUED', train_state: 'queued', lane: 'priority', lane_position: 12,
      enqueued_at: T - 1800, slowest: null, segments: null })
  ]
  const s = status({ summary: { ...status().summary, total_queued: 4, oldest_wait_s: 8 * 3600 },
    repos: [{ repo: 'acme/widgets', mode: 'merge_train', depth: 4, entries: rows,
      train_candidates: [entry({ number: 90, title: 'CI candidate', candidates: [1], enqueued_at: T - 600 })] }] })
  const chip = P.chipModel({ status: s }, NOW)
  assert.equal(chip.count, 4)
  assert.equal(chip.wait, 8 * 3600)
  assert.equal(chip.pips.length, 4)
  const ui = await mount(React.createElement(P.Panel, { v: { status: s }, range: '24h', nowMs: NOW,
    expanded: {}, setExpanded: () => {}, setRange: () => {} }))
  try {
    const txt = ui.container.textContent
    for (const want of ['1 held', '1 testing', '2 waiting', 'oldest 8h', 'priority #2',
      'validate failed', 'Testing now', 'CI candidate', 'in line candidate abc', 'priority · #10–#12', 'oldest 3h']) {
      assert.ok(txt.includes(want), `missing ${want}: ${txt}`)
    }
    // No redundant "4 queued" next to the state badges
    assert.ok(!ui.container.querySelector('[data-agg="acme/widgets"]').textContent.includes('4 queued'))
    // Active entries (testing + held) visible immediately; waiting entries collapsed until clicked
    assert.equal(ui.container.querySelectorAll('.hermes-mq-entries [data-entry]').length, 2)
    assert.equal(ui.container.querySelectorAll('.hermes-mq-testing [data-entry]').length, 1)
    assert.equal(ui.container.querySelectorAll('.hermes-mq-waiting-list [data-entry]').length, 0)
    assert.ok(!txt.includes('priority #10'))
    const toggle = ui.container.querySelector('[data-waiting-toggle="acme/widgets"]')
    assert.equal(toggle.getAttribute('aria-expanded'), 'false')
    await ui.click(toggle)
    assert.equal(toggle.getAttribute('aria-expanded'), 'true')
    const waitRows = ui.container.querySelectorAll('.hermes-mq-waiting-list [data-entry]')
    assert.equal(waitRows.length, 2)
    assert.ok(waitRows[0].classList.contains('hermes-mq-entry-compact'))
    assert.equal(waitRows[0].querySelector('.hermes-mq-state'), null)
    assert.ok(ui.container.textContent.includes('priority #10'))
    assert.ok(ui.container.textContent.includes('priority #12'))
    // Collapses again on second click
    await ui.click(toggle)
    assert.equal(ui.container.querySelectorAll('.hermes-mq-waiting-list [data-entry]').length, 0)
    assert.equal(P.liveWait(rows[0], NOW + 60000), 8 * 3600 + 60)
  } finally { await ui.close() }
})

test('formatting', () => {
  assert.equal(P.fmtDur(45), '45s')
  assert.equal(P.fmtDur(38 * 60), '38m')
  assert.equal(P.fmtDur(3600 + 120), '1h 2m')
  assert.equal(P.fmtDur(null), '—')
  assert.equal(P.fmtAgo(1000), 'just now')
})

test('chip: count, oldest wait, pips, tone', () => {
  const m = P.chipModel({ status: status() }, NOW)
  assert.equal(m.count, 2)
  assert.equal(m.wait, 2400)
  assert.deepEqual(m.pips, [{ state: 'blocked', count: 1 }, { state: 'checks', count: 1 }])
  assert.equal(m.tone, 'bad')
  assert.equal(m.dim, false)
  assert.match(m.title, /1 blocked, 1 checks/)
  const idle = P.chipModel({ status: status({ summary: { ...status().summary, total_queued: 0, severity: 'ok' }, bottlenecks: [],
    repos: [{ repo: 'a/b', entries: [] }] }) }, NOW)
  assert.equal(idle.dim, true)
  assert.equal(idle.tone, null)
  assert.equal(idle.wait, null)
  // a snapshot older than 2 minutes turns the dot amber
  const old = P.chipModel({ status: status({ generated_at: T - 600, bottlenecks: [], summary: { ...status().summary, severity: 'ok' } }) }, NOW)
  assert.equal(old.tone, 'warn')
  assert.equal(P.chipModel({ status: { contract_version: 1, configured: false, repos: [], summary: {} } }, NOW).dim, true)
})

test('compactPips merges large state buckets into bounded count pips and renders in Chip', async () => {
  const small = [entry({ state: 'AWAITING_CHECKS' }), entry({ state: 'QUEUED' }), entry({ state: 'QUEUED' })]
  assert.deepEqual(P.compactPips(small), [
    { state: 'checks', count: 1 },
    { state: 'queued', count: 1 },
    { state: 'queued', count: 1 }
  ])
  // 2 testing + 37 waiting -> 2 individual blue pips + 1 merged grey count pip "37"
  const large = [
    entry({ state: 'AWAITING_CHECKS' }),
    entry({ state: 'AWAITING_CHECKS' }),
    ...Array.from({ length: 37 }, (_, i) => entry({ number: 100 + i, state: 'QUEUED', slowest: null }))
  ]
  assert.deepEqual(P.compactPips(large), [
    { state: 'checks', count: 1 },
    { state: 'checks', count: 1 },
    { state: 'queued', count: 37 }
  ])
  const ui = await mount(React.createElement(P.Chip, {
    model: { label: 'MQ', count: 39, wait: 3 * 86400 + 13 * 3600, pips: P.compactPips(large), dim: false }
  }))
  try {
    assert.equal(ui.container.querySelectorAll('.hermes-mq-pip.is-checks').length, 2)
    const countPips = ui.container.querySelectorAll('.hermes-mq-pip-count')
    assert.equal(countPips.length, 1)
    assert.equal(countPips[0].textContent, '37')
    assert.ok(countPips[0].classList.contains('is-queued'))
  } finally { await ui.close() }
})

test('pip states', () => {
  assert.equal(P.pipState({ state: 'MERGEABLE' }), 'mergeable')
  assert.equal(P.pipState({ state: 'AWAITING_REVIEW' }), 'review')
  assert.equal(P.pipState({ state: 'QUEUED' }), 'queued')
  assert.equal(P.pipState({ state: 'UNMERGEABLE' }), 'blocked')
  assert.equal(P.pipState({ state: 'AWAITING_CHECKS', stalled: true }), 'stalled')
  assert.equal(P.pipState({ state: 'AWAITING_CHECKS', slowest: { phase: 'failed' } }), 'blocked')
})

test('transport: polls each connection once, trusts pushes, then resumes polling', async () => {
  let t = NOW
  const calls = []
  const ctx = { rest: async (path, opts) => { calls.push([path, opts.connectionId]); return status() } }
  const tr = P.createTransport(ctx, hostWith(['c1']), () => t)
  let v = await tr.poll('24h')
  assert.equal(v.status.feed, FEED)
  assert.deepEqual(calls, [['/v1/status?range=24h', 'c1']])
  // without pushes every poll asks
  await tr.poll('24h')
  assert.equal(calls.length, 2)
  // a push with this feed carries the 24h status: no request while pushes are trusted
  const pushed = status({ summary: { ...status().summary, total_queued: 5 } })
  assert.equal(tr.applyPush({ feed: FEED, statuses: { '24h': pushed } }, '24h'), true)
  assert.equal(tr.view('24h').status.summary.total_queued, 5)
  t += 30000
  await tr.poll('24h')
  assert.equal(calls.length, 2)
  // a push from another gateway is ignored
  assert.equal(tr.applyPush({ feed: 'other:2', statuses: { '24h': pushed } }, '24h'), false)
  // the safety read still happens after SAFETY_MS
  t += P.SAFETY_MS
  tr.applyPush({ feed: FEED, heartbeat: true }, '24h')
  await tr.poll('24h')
  assert.equal(calls.length, 3)
  // pushes stop: polls resume once PUSH_TRUST_MS passes
  t += P.PUSH_TRUST_MS + 1
  await tr.poll('24h')
  assert.equal(calls.length, 4)
  // a different range is never served from a 24h push
  await tr.poll('7d')
  assert.equal(calls.at(-1)[0], '/v1/status?range=7d')
})

test('transport: backoff on errors, keeps last data, 404 names the missing plugin', async () => {
  let t = NOW
  let fail = false
  let n = 0
  const ctx = { rest: async () => { n++; if (fail) throw Object.assign(Error('404: not found'), { status: 404 }); return status() } }
  const tr = P.createTransport(ctx, hostWith(['c1']), () => t)
  await tr.poll('24h')
  fail = true
  let v = await tr.poll('24h')
  assert.equal(v.status.feed, FEED) // last data stays
  assert.match(v.error, /not installed/)
  await tr.poll('24h')
  assert.equal(n, 2) // backing off: no request
  t += P.POLL_MS
  await tr.poll('24h')
  assert.equal(n, 3)
  t += P.POLL_MS // second failure doubles the wait
  await tr.poll('24h')
  assert.equal(n, 3)
})

test('transport: prefers a configured connection and prioritizes label-discovered hub', async () => {
  const ctx = { rest: async (_, o) => (o.connectionId === 'a' ? status({ configured: false, repos: [], generated_at: null }) : status()) }
  const tr = P.createTransport(ctx, hostWith(['a', 'b']), () => NOW)
  const v = await tr.poll('24h')
  assert.equal(v.connectionId, 'b')

  // Custom connection ID discovered via label ('Hermes Hub') wins even if local snapshot has newer generated_at
  const hubHost = {
    state: { gateways: { get: () => [{ id: 'local', kind: 'local' }, { id: 'remote-123', kind: 'remote', label: 'Hermes Hub' }] } },
    profileRoutes: async () => [
      { connectionId: 'local', targetProfile: 'default' },
      { connectionId: 'remote-123', targetProfile: 'default' }
    ]
  }
  const ctxHub = {
    rest: async (_, o) => status({ generated_at: o.connectionId === 'local' ? T : T - 5 })
  }
  const trHub = P.createTransport(ctxHub, hubHost, () => NOW)
  const vHub = await trHub.poll('24h')
  assert.equal(vHub.connectionId, 'remote-123')
})

test('refresh posts to configured connections and reports errors', async () => {
  const posted = []
  const ctx = { rest: async (path, o) => { if (o.method === 'POST') { posted.push([path, o.connectionId]); throw Error('429: too soon') } return status() } }
  const tr = P.createTransport(ctx, hostWith(['c1']), () => NOW)
  await tr.poll('24h')
  const err = await tr.refresh('24h')
  assert.deepEqual(posted, [['/v1/refresh', 'c1']])
  assert.match(err, /429/)
})

test('repo cards: auto-expand rules and labels', () => {
  assert.equal(P.expandedByDefault({ depth: 2 }), true)
  assert.equal(P.expandedByDefault({ depth: 0, main_health: { state: 'failure' } }), true)
  assert.equal(P.expandedByDefault({ depth: 0 }), false)
  assert.equal(P.expandedByDefault({ mode: 'pr_queue', depth: 5, severity: 'blocked', entries: [{ alarm: false }] }), false)
  assert.equal(P.expandedByDefault({ mode: 'pr_queue', depth: 1, entries: [{ alarm: true }] }), true)
  assert.equal(P.modePill({ mode: 'native_mq', strategy: 'HEADGREEN' }), 'Native MQ · HEADGREEN')
  assert.equal(P.modePill({ mode: 'merge_train' }), 'Merge Train')
  assert.equal(P.modePill({ mode: 'pr_queue' }), 'Open PRs (manual)')
  assert.equal(P.checkLine(entry()), 'CI / macos · running 29m · macos-latest · Test')
  assert.equal(P.runnerWaitLine([{ short: 'Linux', queued: 0, in_progress: 2, median_wait_s: 4 }, { short: 'GH macOS', queued: 1, max_wait_s: 660 }]),
    'Linux 4s · GH macOS 11m')
})

test('panel renders header, KPIs, banner, entries, breakdown; no native title tooltips inside', async () => {
  const opened = []
  P.default.register({ os: { openExternal: async (u) => { opened.push(u); return true } }, register: () => {}, onDispose: () => {} })
  let range = '24h'
  const ui = await mount(React.createElement(P.Panel, {
    v: { status: status() }, range, setRange: (r) => { range = r }, nowMs: NOW, onRefresh: () => {}, refreshing: false,
    refreshError: null, expanded: {}, setExpanded: () => {}
  }))
  const txt = ui.container.textContent
  for (const want of ['MERGE QUEUES', '6h', '7d', 'Backed up', '12 merged', '0.5 PRs/hr', '30m median', 'p90 1h 30m', 'GH macOS 11m',
    'widgets #9 is blocking 1 PR', 'Open ↗', 'Native MQ · HEADGREEN', 'main ✓', '1 blocked', '1 checks', 'Where time goes · 24h',
    'widgets 40% runner wait', 'CI / macos · running 29m', 'API 4.2k'])
    assert.ok(txt.includes(want), `missing ${want}: ${txt}`)
  // Idle clear repos collapse into the compact Clear strip instead of full repo cards
  assert.equal(ui.container.querySelectorAll('[data-repo]').length, 1)
  assert.ok(ui.container.querySelector('[data-clear-repos]').textContent.includes('gadgets'))
  // Where time goes is collapsed by default and expands on click
  const whereToggle = ui.container.querySelector('[data-where-toggle]')
  assert.equal(whereToggle.getAttribute('aria-expanded'), 'false')
  assert.ok(!txt.includes('40% waiting for runners'))
  await ui.click(whereToggle)
  assert.equal(whereToggle.getAttribute('aria-expanded'), 'true')
  assert.ok(ui.container.textContent.includes('40% waiting for runners'))
  assert.equal(ui.container.querySelectorAll('[data-entry]').length, 2)
  assert.equal(ui.container.querySelectorAll('[title]').length, 0)
  assert.ok(ui.container.querySelector('.hermes-mq-wait.is-warn'))
  const sevenD = [...ui.container.querySelectorAll('button')].find((b) => b.textContent === '7d')
  await ui.click(sevenD)
  assert.equal(range, '7d')
  await ui.click(ui.container.querySelector('.hermes-mq-open'))
  assert.deepEqual(opened, ['https://github.com/acme/widgets/pull/9'])
  await ui.close()
})

test('panel explains an unconfigured gateway', async () => {
  const ui = await mount(React.createElement(P.Panel, {
    v: { status: { contract_version: 1, configured: false, repos: [], summary: {}, generated_at: null } }, range: '24h', setRange: () => {},
    nowMs: NOW, onRefresh: () => {}, expanded: {}, setExpanded: () => {}
  }))
  assert.match(ui.container.textContent, /Not configured on this gateway/)
  await ui.close()
})

test('registers the chip beside CI and a palette action', () => {
  const regs = []
  P.default.register({ register: (r) => regs.push(r), onDispose: () => {} })
  const chip = regs.find((r) => r.id === 'chip')
  assert.equal(chip.area, 'statusBar.right')
  assert.equal(chip.order, 7.5)
  assert.equal(regs.find((r) => r.area === 'palette').data.label, 'Show merge queues')
  assert.equal(P.SNAPSHOT_EVENT, 'plugin.merge_queues.snapshot')
  assert.equal(P.PUSH_TRUST_MS, 120000)
  assert.equal(P.SAFETY_MS, 240000)
})

test('open panel stays open when focus moves elsewhere or the status bar remounts the chip', async () => {
  const ctx = { rest: async () => status() }
  const outside = document.createElement('textarea')
  document.body.append(outside)
  const isOpen = () => Boolean(document.querySelector('.hermes-mq-popover'))
  let ui = await mount(React.createElement(P.MergeQueues, { ctx }))
  await ui.click(ui.container.querySelector('[data-slot="merge-queues-chip"]'))
  assert.ok(isOpen(), 'chip click opens the panel')
  // The composer (or any other control) taking focus must not dismiss it: only a click outside or Escape does.
  await React.act(async () => outside.focus())
  await ui.flush()
  assert.ok(isOpen(), 'focus moving outside closed the panel')
  // The status bar wraps contributions in a fresh component whenever its area changes, remounting the chip.
  await ui.close()
  ui = await mount(React.createElement(P.MergeQueues, { ctx }))
  assert.ok(isOpen(), 'remounting the chip closed the panel')
  await ui.key(document.querySelector('.hermes-mq-popover'), 'Escape')
  assert.ok(!isOpen(), 'Escape closes the panel')
  await ui.close()
  outside.remove()
})

test('panel renders needs review state and hold_reason distinctly from mergeable', async () => {
  const s = status({
    repos: [{
      repo: 'acme/widgets', branch: 'main', mode: 'pr_queue', depth: 2, severity: 'blocked',
      entries: [
        entry({ number: 153, state: 'UNMERGEABLE', hold_reason: 'changes requested on 049da11', slowest: null, segments: null }),
        entry({ number: 157, state: 'AWAITING_REVIEW', hold_reason: 'needs antigravity/reviewed-merge', slowest: null, segments: null })
      ]
    }]
  })
  const ui = await mount(React.createElement(P.Panel, {
    v: { status: s }, range: '24h', setRange: () => {}, nowMs: NOW, expanded: {}, setExpanded: () => {}
  }))
  try {
    const txt = ui.container.textContent
    assert.ok(txt.includes('1 blocked'))
    assert.ok(txt.includes('1 needs review'))
    assert.ok(txt.includes('changes requested on 049da11'))
    assert.ok(txt.includes('needs antigravity/reviewed-merge'))
    assert.ok(ui.container.querySelector('.hermes-mq-state.is-review'))
    assert.ok(ui.container.querySelector('.hermes-mq-check.is-review'))
    assert.ok(ui.container.querySelector('.hermes-mq-check.is-failed'))
  } finally { await ui.close() }
})

test('WaitingRow renders hold_reason without crashing', async () => {
  const s = status({
    repos: [{
      repo: 'acme/widgets', branch: 'main', mode: 'pr_queue', depth: 1, severity: 'ok',
      entries: [entry({ number: 88, state: 'QUEUED', hold_reason: 'branch behind base', slowest: null, segments: null })]
    }]
  })
  const ui = await mount(React.createElement(P.Panel, {
    v: { status: s }, range: '24h', setRange: () => {}, nowMs: NOW, expanded: {}, setExpanded: () => {}
  }))
  try {
    await ui.click(ui.container.querySelector('[data-waiting-toggle="acme/widgets"]'))
    assert.ok(ui.container.textContent.includes('branch behind base'))
  } finally { await ui.close() }
})

test('pr_queue manual open PRs are labeled clearly and excluded from Backed up and chip count', async () => {
  const manualOnly = status({
    summary: { ...status().summary, total_queued: 2, oldest_wait_s: null, severity: 'ok' },
    bottlenecks: [],
    repos: [{
      repo: 'acme/manual-repo', branch: 'main', mode: 'pr_queue', depth: 2, severity: 'active',
      entries: [
        entry({ number: 11, state: 'UNMERGEABLE', alarm: false, hold_reason: 'merge conflict', slowest: null, segments: null }),
        entry({ number: 12, state: 'AWAITING_REVIEW', alarm: false, hold_reason: 'review required', slowest: null, segments: null })
      ]
    }]
  })
  const chip = P.chipModel({ status: manualOnly }, NOW)
  assert.equal(chip.count, 0)
  assert.equal(chip.wait, null)
  assert.deepEqual(chip.pips, [])
  assert.equal(chip.dim, true)
  assert.match(chip.title, /0 queued · 2 manual open PRs/)

  const ui = await mount(React.createElement(P.Panel, {
    v: { status: manualOnly }, range: '24h', setRange: () => {}, nowMs: NOW, expanded: {}, setExpanded: () => {}
  }))
  try {
    const kpi = ui.container.querySelector('[data-kpi="backed-up"]')
    assert.equal(kpi.querySelector('.hermes-mq-kpi-value').textContent, '0')
    assert.equal(kpi.querySelector('.hermes-mq-kpi-sub').textContent, '2 manual open PRs')
    assert.ok(!kpi.classList.contains('is-warn') && !kpi.classList.contains('is-crit'))
    const pill = ui.container.querySelector('.hermes-mq-pill.is-manual')
    assert.equal(pill.textContent, 'Open PRs (manual)')
    assert.ok(!ui.container.textContent.includes('PR Queue'))
  } finally { await ui.close() }

  // Mixed: 1 native_mq + 1 auto-merge pr_queue entry + 2 manual pr_queue entries => Backed up = 2, sub-note "+2 manual PRs"
  const mixed = status({
    summary: { ...status().summary, total_queued: 4, oldest_wait_s: 2400, severity: 'ok' },
    bottlenecks: [],
    repos: [
      {
        repo: 'acme/widgets', branch: 'main', mode: 'native_mq', depth: 1, severity: 'active',
        entries: [entry({ number: 1, state: 'AWAITING_CHECKS', alarm: true })]
      },
      {
        repo: 'acme/manual-repo', branch: 'main', mode: 'pr_queue', depth: 3, severity: 'active',
        entries: [
          entry({ number: 2, state: 'MERGEABLE', alarm: true, enqueued_at: T - 600, wait_s: 600, slowest: null, segments: null }),
          entry({ number: 3, state: 'AWAITING_REVIEW', alarm: false, enqueued_at: T - 9000, wait_s: 9000, slowest: null, segments: null }),
          entry({ number: 4, state: 'UNMERGEABLE', alarm: false, enqueued_at: T - 9000, wait_s: 9000, slowest: null, segments: null })
        ]
      }
    ]
  })
  const mixedChip = P.chipModel({ status: mixed }, NOW)
  assert.equal(mixedChip.count, 2)
  assert.equal(mixedChip.wait, 2400)
  assert.equal(mixedChip.pips.length, 2)
  assert.match(mixedChip.title, /2 queued \(1 checks, 1 ready\), oldest 40m · 2 manual open PRs/)

  const mixedUi = await mount(React.createElement(P.Panel, {
    v: { status: mixed }, range: '24h', setRange: () => {}, nowMs: NOW, expanded: {}, setExpanded: () => {}
  }))
  try {
    const kpi = mixedUi.container.querySelector('[data-kpi="backed-up"]')
    assert.equal(kpi.querySelector('.hermes-mq-kpi-value').textContent, '2oldest 40m')
    assert.equal(kpi.querySelector('.hermes-mq-kpi-sub').textContent, '1 checks · 1 ready · +2 manual PRs')
  } finally { await mixedUi.close() }
})
