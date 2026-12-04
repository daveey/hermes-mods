import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { register } from 'node:module'

const here = dirname(fileURLToPath(import.meta.url))
const deps = process.env.HERMES_DESKTOP_DIR
assert.ok(deps, 'provide HERMES_DESKTOP_DIR')
const require = createRequire(resolve(deps, 'package.json'))
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', { url: 'http://localhost/' })
Object.assign(globalThis, { window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, Event: dom.window.Event })

register('data:text/javascript,' + encodeURIComponent(`
  export async function resolve(specifier, ctx, next) {
    if (specifier === '@hermes/plugin-sdk') return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent('export const COMPOSER_AREAS={top:"top"},host={state:{}},useValue=()=>null') }
    if (specifier === 'react' || specifier === 'react/jsx-runtime' || specifier === 'react-dom/client') {
      const { createRequire } = await import('node:module')
      const req = createRequire(${JSON.stringify(resolve(deps, 'package.json'))})
      const { pathToFileURL } = await import('node:url')
      return { shortCircuit: true, url: pathToFileURL(req.resolve(specifier)).href }
    }
    return next(specifier, ctx)
  }
`))

const ReactDOMClient = require('react-dom/client')
const { renderModel, rowAnomaly, buildResolvePrompt, buildBatchResolvePrompt, formatWaitSummary } = await import(resolve(here, '../plugin.js'))

const NOW = 1800000000

function paint(el) {
  const container = document.createElement('div')
  document.body.innerHTML = ''
  document.body.appendChild(container)
  const root = ReactDOMClient.createRoot(container)
  // flushSync via act-free microtask wait
  root.render(el)
  return { container, unmount: () => root.unmount() }
}

const flush = () => new Promise(r => setTimeout(r, 25))

function sampleModel() {
  return {
    version: 1,
    revision: 'rev-health-1',
    freshness: { computed_at: NOW },
    header: {
      state: 'waiting',
      source: 'derived',
      label: 'waiting',
      counts: { needs_you: 0, stuck: 0, running: 0, waiting: 3, ready: 0, done: 2 },
      pips: [{ section: 'waiting', count: 3, label: 'waiting' }, { section: 'done', count: 2, label: 'done' }],
      momentum: { done: 2, open: 3, total: 5, last_progress_at: NOW - 3600, looping: 1, stalled: 1, needs_you: 0, running: 0 }
    },
    sections: {
      needs_you: [],
      stuck: [],
      running: [],
      ready: [],
      waiting: [
        {
          id: 't_loop', key: 'local:default:default:t_loop', kind: 'card', source: 'card', status: 'scheduled',
          title: 'bb-sim 3/4 live mode', detail: 'waiting on PR #1304', details: [], actions: [],
          wait_kind: 'ci', waiting_since: NOW - 44 * 3600,
          blocker: { kind: 'PR', target: { label: 'org/repo PR #1304' }, status: { word: 'running' }, url: 'https://github.com/org/repo/pull/1304', last_known: false },
          health: {
            state: 'looping', label: 'Looping · 3 failed', run_count: 4, failed_runs: 3, ci_cycles: 4,
            attempts: ['fail', 'fail', 'fail', 'wait'],
            recent_events: [{ at: NOW - 300, kind: 'warn', summary: 'run failed: safety-guard failed' }]
          }
        },
        {
          id: 't_overdue', key: 'local:default:default:t_overdue', kind: 'card', source: 'card', status: 'scheduled',
          title: 'bb-sim 2/4 FixtureHub', detail: 'waiting on CI', details: [], actions: [],
          wait_kind: 'ci', waiting_since: NOW - 4 * 3600,
          blocker: { kind: 'CI', target: { label: 'org/repo run #123' }, status: { word: 'running' }, last_known: false },
          health: { state: 'ok', label: null, run_count: 1, failed_runs: 0, ci_cycles: 1, attempts: ['wait'], recent_events: [] }
        },
        {
          id: 't_child', key: 'local:default:default:t_child', kind: 'card', source: 'card', status: 'scheduled',
          parent: 'local:default:default:t_overdue', depth: 1,
          title: 'bb-sim 4/4 acceptance', detail: 'waiting on bb-sim 2/4', details: [], actions: [],
          wait_kind: 'card', waiting_since: null,
          blocker: { kind: 'CARD', target: { label: 'bb-sim 2/4 FixtureHub' }, status: { word: 'scheduled' }, then: { kind: 'CI', label: 'org/repo run #123', status: { word: 'running' } }, last_known: false },
          health: { state: 'ok', label: null, run_count: 0, failed_runs: 0, ci_cycles: 0, attempts: [], recent_events: [] }
        }
      ],
      done: [
        { id: 't_d1', key: 'local:default:default:t_d1', kind: 'card', title: 'Bootstrap', detail: '1h ago', details: [], actions: [] },
        { id: 't_d2', key: 'local:default:default:t_d2', kind: 'card', title: 'Schema', detail: '2h ago', details: [], actions: [] }
      ]
    },
    groups: [],
    diagnostics: []
  }
}

test('rowAnomaly detects looping, overdue CI, slow CI and keeps normal/deferred waits ok', () => {
  const m = sampleModel()
  assert.equal(rowAnomaly(m.sections.waiting[0], 'waiting', NOW, false).state, 'looping')
  assert.equal(rowAnomaly(m.sections.waiting[1], 'waiting', NOW, false).state, 'overdue')
  assert.equal(rowAnomaly({ ...m.sections.waiting[1], waiting_since: NOW - 50 * 60 }, 'waiting', NOW, false).state, 'slow')
  assert.equal(rowAnomaly({ ...m.sections.waiting[1], waiting_since: NOW - 10 * 60 }, 'waiting', NOW, false).state, 'ok')
  assert.equal(rowAnomaly(m.sections.waiting[1], 'waiting', NOW, true).state, 'ok')
})

test('renderModel renders momentum bar, anomaly badges, compact AI diamond, clean nested child, drawer and batch resolve', async () => {
  const m = sampleModel()
  const resolved = []
  let batch = null
  const toggled = []
  const { container, unmount } = paint(renderModel(m, {
    now: NOW,
    vouched: true,
    expandedKeys: new Set(['local:default:default:t_loop']),
    onToggleExpand: k => toggled.push(k),
    onResolve: (row, opts) => resolved.push({ id: row.id, ...opts }),
    onResolveBatch: entries => { batch = entries.map(e => e.row.id) },
    onAction: () => {}
  }))
  await flush()

  // Momentum bar & verdict
  const verdict = container.querySelector('[data-momentum-verdict]')
  assert.ok(verdict, 'momentum verdict rendered')
  assert.match(verdict.textContent, /1 looping/)
  assert.match(verdict.textContent, /1 stalled/)
  assert.match(container.querySelector('[data-momentum-bar]').textContent, /2\/5 done/)

  // Anomaly badges & sparkline
  assert.ok(container.querySelector('[data-health-badge="looping"]'))
  assert.ok(container.querySelector('[data-health-badge="overdue"]'))
  assert.ok(container.querySelector('[data-attempt-sparkline]'))

  // Clean nested child does not repeat parent CI chain
  const childNode = container.querySelector('[data-tree-node="local:default:default:t_child"]')
  assert.ok(childNode)
  assert.match(childNode.textContent, /queued behind parent/)
  assert.doesNotMatch(childNode.textContent, /org\/repo run #123/)

  // Drawer renders recent events and Resolve in session controls
  const drawer = container.querySelector('[data-row-drawer="local:default:default:t_loop"]')
  assert.ok(drawer)
  assert.match(drawer.textContent, /safety-guard failed/)
  assert.ok(drawer.querySelector('[data-drawer-resolve]'))
  assert.ok(drawer.querySelector('[data-drawer-release]'))
  assert.ok(drawer.querySelector('[data-drawer-archive]'))

  // Clicking compact AI diamond invokes onResolve without triggering row expand
  const diamond = container.querySelector('[data-resolve-in-session="t_overdue"]')
  assert.ok(diamond)
  diamond.click()
  assert.equal(resolved.length, 1)
  assert.equal(resolved[0].id, 't_overdue')
  assert.equal(toggled.length, 0)

  // Batch Resolve all button appears for 2 stalled/looping roots
  const batchBtn = container.querySelector('[data-resolve-all-stalled="waiting"]')
  assert.ok(batchBtn)
  batchBtn.click()
  assert.deepEqual(batch, ['t_loop', 't_overdue'])

  // Prompt builders include card ID, title, anomaly and optional guidance
  const p = buildResolvePrompt(m.sections.waiting[0], { note: 'skip macOS capture', now: NOW })
  assert.match(p, /t_loop/)
  assert.match(p, /Looping · 3 failed/)
  assert.match(p, /Guidance: skip macOS capture/)
  const bp = buildBatchResolvePrompt(m.sections.waiting.slice(0, 2).map(row => ({ row, section: 'waiting' })), { now: NOW })
  assert.match(bp, /2 stalled\/looping cards/)
  assert.match(bp, /t_loop/)
  assert.match(bp, /t_overdue/)

  unmount()
})

test('review regressions: no double-count on needs_you+looping, no filter trap <4, nested attention child kept, lineRow buttons stop propagation', async () => {
  const m = sampleModel()
  // Add a needs_you row that ALSO has health.state === 'looping' + a stuck card with Release/Archive buttons
  m.sections.needs_you.push({
    id: 't_ny', key: 'local:default:default:t_ny', kind: 'card', source: 'card', status: 'blocked',
    title: 'Approve rotation', detail: '', details: [], actions: [], options: [],
    health: { state: 'looping', label: 'Looping · 3 failed', attempts: ['fail', 'fail', 'fail'], recent_events: [] }
  })
  m.sections.stuck.push({
    id: 't_st', key: 'local:default:default:t_st', kind: 'card', source: 'card', status: 'blocked',
    title: 'Stuck card', detail: 'stalled', details: [], actions: [],
    health: { state: 'stuck', label: 'Stuck', attempts: [], recent_events: [] }
  })
  // Make t_overdue healthy (5m old) while its nested child t_child is looping
  m.sections.waiting[1].waiting_since = NOW - 300
  m.sections.waiting[2].health = { state: 'looping', label: 'Looping · 2 failed', attempts: ['fail', 'fail'], recent_events: [] }

  const toggled = []
  const actions = []
  const { container, unmount } = paint(renderModel(m, {
    now: NOW, vouched: true,
    filterMode: 'attention', onFilterChange: () => {},
    onToggleExpand: k => toggled.push(k),
    onAction: (row, act) => actions.push(act.kind)
  }))
  await flush()

  // 5 open rows total: t_ny (needs_you), t_st (stuck), t_loop (looping), t_child (looping), t_overdue (healthy)
  // Attention chip must be 4 (never 5 from double-counting t_ny), Healthy chip must be 1
  assert.equal(container.querySelector('[data-filter-chip="all"]').textContent, 'All 5')
  assert.equal(container.querySelector('[data-filter-chip="attention"]').textContent, 'Attention 4')
  assert.equal(container.querySelector('[data-filter-chip="healthy"]').textContent, 'Healthy 1')

  // Healthy parent t_overdue must stay visible under Attention because its nested child t_child is looping
  assert.ok(container.querySelector('[data-tree-node="local:default:default:t_overdue"]'))
  assert.ok(container.querySelector('[data-tree-node="local:default:default:t_child"]'))

  // Clicking Release on stuck lineRow must fire operator_release without toggling row expand
  const releaseBtn = container.querySelector('[data-operator-release="t_st"]')
  assert.ok(releaseBtn)
  releaseBtn.click()
  assert.deepEqual(actions, ['operator_release'])
  assert.equal(toggled.length, 0)
  unmount()

  // When openTotal drops below 4 while filterMode is 'attention', healthy rows must still show (no filter trap)
  const small = sampleModel()
  small.sections.waiting = [small.sections.waiting[1]]
  small.sections.waiting[0].waiting_since = NOW - 300 // healthy
  const res2 = paint(renderModel(small, { now: NOW, vouched: true, filterMode: 'attention', onFilterChange: () => {} }))
  await flush()
  assert.ok(res2.container.querySelector('[data-tree-node="local:default:default:t_overdue"]'), 'healthy row visible when openTotal < 4')
  res2.unmount()
})

test('header wait_summary renders when collapsed with shortest ETA, clickable PR link, overdue state, and +N more', async () => {
  const f1 = formatWaitSummary({ kind: 'PR', label: 'PR #755', eta_at: NOW + 17 * 60, eta_exact: false, more_count: 2, others: ['hub deploy', 'retention check'], url: 'https://github.com/org/repo/pull/755' }, NOW)
  assert.equal(f1.prefix, 'on')
  assert.equal(f1.target, 'PR #755')
  assert.equal(f1.timeText, '~17m left')
  assert.equal(f1.overdue, false)
  assert.equal(f1.moreCount, 2)

  const fOver = formatWaitSummary({ kind: 'DEPLOY', label: 'hub deploy', eta_at: NOW - 12 * 60, eta_exact: false }, NOW)
  assert.equal(fOver.timeText, 'overdue +12m')
  assert.equal(fOver.overdue, true)

  const m = sampleModel()
  const opened = []
  const { container, unmount } = paint(renderModel(m, {
    now: NOW, vouched: true, collapsed: true,
    panelHealth: {
      rows: {},
      wait_summary: { kind: 'PR', label: 'PR #755', eta_at: NOW + 17 * 60, eta_exact: false, more_count: 2, others: ['hub deploy'], url: 'https://github.com/org/repo/pull/755' }
    },
    onAction: (_row, act) => opened.push(act)
  }))
  await flush()

  const summary = container.querySelector('[data-wait-summary="PR"]')
  assert.ok(summary, 'wait summary visible even when panel is collapsed')
  assert.match(summary.textContent, /PR #755/)
  assert.match(summary.textContent, /~17m left/)
  assert.match(summary.textContent, /\+2 more/)

  const link = container.querySelector('[data-wait-summary-link]')
  assert.ok(link)
  link.click()
  assert.equal(opened.length, 1)
  assert.equal(opened[0].url, 'https://github.com/org/repo/pull/755')
  unmount()

  // READY prefix + waiting elapsed + javascript: URL rejected
  const fReady = formatWaitSummary({ kind: 'READY', label: 'free worker (Deploy)', waiting_since: NOW - 360, url: 'javascript:alert(1)' }, NOW)
  assert.equal(fReady.prefix, 'queued for')
  assert.equal(fReady.timeText, 'waiting 6m')
  assert.equal(fReady.url, null)

  // Stale snapshot hides wait summary in header
  const staleRes = paint(renderModel(m, {
    now: NOW + 9999, vouched: false, collapsed: true,
    panelHealth: { rows: {}, wait_summary: { kind: 'PR', label: 'PR #755', eta_at: NOW + 17 * 60 } }
  }))
  await flush()
  assert.equal(staleRes.container.querySelector('[data-wait-summary]'), null)
  staleRes.unmount()
})

test('momentum bar suppresses All done when openTotal === 0 unless header state is done or idle', async () => {
  const onlyDoneModel = state => ({
    version: 1,
    revision: `rev-only-done-${state}`,
    freshness: { computed_at: NOW },
    header: {
      state,
      source: 'derived',
      label: state,
      counts: { needs_you: 0, stuck: 0, running: 0, waiting: 0, ready: 0, done: 1 },
      pips: [{ section: 'done', count: 1, label: 'done' }],
      momentum: { done: 1, open: 0, total: 1, last_progress_at: NOW - 120, looping: 0, stalled: 0, needs_you: 0, running: 0 }
    },
    sections: {
      needs_you: [],
      stuck: [],
      running: [],
      ready: [],
      waiting: [],
      done: [{ id: 't_d1', key: 'local:default:default:t_d1', kind: 'card', title: 'Bootstrap', detail: '2m ago', details: [], actions: [] }]
    },
    groups: [],
    diagnostics: []
  })

  for (const state of ['decision', 'unresolved', 'running', 'waiting', 'unknown']) {
    const { container, unmount } = paint(renderModel(onlyDoneModel(state), { now: NOW, vouched: true }))
    await flush()
    assert.equal(container.querySelector('[data-momentum-bar]'), null, `momentum bar must not render All done when state=${state}`)
    assert.doesNotMatch(container.textContent, /All done/)
    unmount()
  }

  for (const state of ['done', 'idle']) {
    const { container, unmount } = paint(renderModel(onlyDoneModel(state), { now: NOW, vouched: true }))
    await flush()
    const bar = container.querySelector('[data-momentum-bar]')
    assert.ok(bar, `momentum bar must render when state=${state}`)
    assert.equal(container.querySelector('[data-momentum-verdict]').textContent, 'All done')
    assert.match(bar.textContent, /1\/1 done/)
    unmount()
  }
})

test('momentum verdict shows Decision pending instead of Waiting cleanly when openTotal > 0 and header state is decision', async () => {
  const m = sampleModel()
  m.header.state = 'decision'
  m.header.label = 'decision'
  m.sections.waiting = [{ ...m.sections.waiting[1], waiting_since: NOW - 300 }] // 1 healthy waiting row, 0 needs_you rows
  m.header.counts = { needs_you: 0, stuck: 0, running: 0, waiting: 1, ready: 0, done: 2 }
  m.header.momentum = { done: 2, open: 1, total: 3, last_progress_at: NOW - 300, looping: 0, stalled: 0, needs_you: 0, running: 0 }

  const { container, unmount } = paint(renderModel(m, {
    now: NOW, vouched: true,
    panelHealth: { rows: {}, wait_summary: { kind: 'PR', label: 'PR #755', eta_at: NOW + 17 * 60 } }
  }))
  await flush()
  const verdict = container.querySelector('[data-momentum-verdict]')
  assert.ok(verdict)
  assert.equal(verdict.textContent, 'Decision pending')
  assert.doesNotMatch(container.querySelector('[data-momentum-bar]').textContent, /Waiting cleanly/)
  assert.equal(container.querySelector('[data-wait-summary]'), null, 'unmirrored decision header must not append wait_summary')
  unmount()

  // Provisional recorded decision (decisionPresentation output: header.state === 'decision',
  // header.label === 'Decision recorded', moved row in waiting) must show 'Waiting cleanly', not 'Decision pending'
  const provisional = {
    ...m,
    revision: 'rev-provisional-recorded',
    header: { ...m.header, state: 'decision', label: 'Decision recorded' },
    sections: {
      ...m.sections,
      waiting: [{
        id: 't_ny_moved', key: 'local:default:default:t_ny_moved', kind: 'card', source: 'card', status: 'blocked',
        title: 'Approve rotation', detail: '', details: [], options: [], actions: [],
        decision: { request_id: 'req_1', text: 'Decision recorded; updating status…' }
      }]
    }
  }
  const provPaint = paint(renderModel(provisional, { now: NOW, vouched: true }))
  await flush()
  const provVerdict = provPaint.container.querySelector('[data-momentum-verdict]')
  assert.ok(provVerdict)
  assert.equal(provVerdict.textContent, 'Waiting cleanly')
  assert.doesNotMatch(provPaint.container.querySelector('[data-momentum-bar]').textContent, /Decision pending/)
  provPaint.unmount()
})

test('modern askRow renders pill badge, top-right ✦ Resolve in session, structured options without duplicate Release/Archive, and 1-click Reply with note…', async () => {
  const m = sampleModel()
  m.header.state = 'needs_you'
  m.header.label = 'needs you'
  m.header.counts.needs_you = 1
  const askCard = {
    id: 't_e626558375bc461e',
    key: 'card:aurora:default:default:t_e626558375bc461e',
    kind: 'card',
    source: 'card',
    status: 'blocked',
    ask_kind: 'physical_step',
    title: 'Provide connected native Desktop access on MacBook',
    situation: '12 of 13 Aurora QA checks passed; live Desktop capture remains.',
    only_you: 'Only you can: unlock MacBook screen',
    card_id: 't_e626558375bc461e',
    ask_id: 'ask_qa_1',
    session_id: 'sess-qa',
    options: [
      { letter: 'A', name: 'Done · Continue card', detail: 'Unblocks and releases this card to continue', choice_id: '__aurora_release__', choice_action: 'release', recommended: true },
      { letter: 'B', name: 'Skip · Archive card', detail: 'Archives this card without running again', choice_id: '__aurora_archive__', choice_action: 'archive', recommended: false }
    ],
    details: ['Card: Finish Aurora QA and Desktop verification'],
    actions: [
      { kind: 'open_card', label: 'Open card', target: { id: 't_e626558375bc461e', gateway: 'aurora', profile: 'default', board: 'default' } },
      { kind: 'decide', target: 'aurora', ask_id: 'ask_qa_1', card_id: 't_e626558375bc461e', session_id: 'sess-qa', choices: [] }
    ]
  }
  m.sections.needs_you = [askCard]
  const resolved = []
  const replies = []
  const chosen = []
  const { container, unmount } = paint(renderModel(m, {
    now: NOW,
    vouched: true,
    onChoose: (row, opt) => chosen.push([row.id, opt.choice_id, opt.choice_action]),
    onReply: (row, note) => replies.push([row.id, note]),
    onResolve: (row, opts) => resolved.push({ id: row.id, ...opts, prompt: buildResolvePrompt(row, { ...opts, now: NOW }) }),
    onAction: () => {}
  }))
  await flush()

  const article = container.querySelector('[data-ask-row="card"]')
  assert.ok(article)
  assert.equal(article.querySelector('[data-ask-kind]').textContent, 'ACTION NEEDED')
  assert.equal(article.querySelector('[data-operator-release]'), null, 'no duplicate Release button when structured options exist')
  assert.equal(article.querySelector('[data-operator-archive]'), null, 'no duplicate Archive button when structured options exist')
  assert.equal(article.querySelector('[data-ask-reply-input]'), null, 'reply input collapsed by default')

  // Click ✦ Resolve in session on the needs_you card
  const diamond = article.querySelector('[data-resolve-in-session="t_e626558375bc461e"]')
  assert.ok(diamond, 'needs_you card renders top-right ✦ Resolve in session button')
  diamond.click()
  assert.equal(resolved.length, 1)
  assert.equal(resolved[0].section, 'needs_you')
  assert.match(resolved[0].prompt, /Look at human-ask card t_e626558375bc461e/)
  assert.match(resolved[0].prompt, /12 of 13 Aurora QA checks passed/)
  assert.match(resolved[0].prompt, /Only you can: unlock MacBook screen/)

  // Click "Reply with note…" -> expands InlineReplyBox -> submit note via Enter
  const toggleBtn = article.querySelector('[data-toggle-reply-note]')
  assert.ok(toggleBtn)
  toggleBtn.click()
  await flush()
  const input = article.querySelector('[data-ask-reply-input]')
  assert.ok(input, 'clicking Reply with note… expands InlineReplyBox')
  const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set
  nativeSetter.call(input, 'Screen unlocked on Space 1')
  input.dispatchEvent(new window.Event('input', { bubbles: true }))
  await flush()
  const sendBtn = article.querySelector('[data-ask-reply-send]')
  assert.equal(sendBtn.disabled, false)
  sendBtn.click()
  await flush()
  assert.deepEqual(replies, [['t_e626558375bc461e', 'Screen unlocked on Space 1']])
  assert.equal(article.querySelector('[data-ask-reply-input]'), null, 'reply box collapses cleanly after submit')

  unmount()
})

test('unsuccessful_outcome done card renders outcome label and Dismiss instead of Stuck and Release', async () => {
  const m = sampleModel()
  m.sections.stuck = [{
    key: 'local:default:default:t_rev1',
    id: 't_rev1',
    kind: 'card',
    source: 'card',
    status: 'done',
    reason: 'unsuccessful_outcome',
    completion_outcome: 'failed',
    title: 'Independent review PR1849',
    detail: 'completed · failed',
    details: ['Unresolved completion outcome: failed'],
    actions: [{ kind: 'open_card', label: 'Open card', target: { id: 't_rev1', gateway: 'aurora', profile: 'default', board: 'default' } }],
  }]
  const actions = []
  const { container, unmount } = paint(renderModel(m, {
    now: NOW, vouched: true,
    expandedKeys: new Set(['local:default:default:t_rev1']),
    onAction: (_row, act) => actions.push(act.kind),
  }))
  await flush()

  const rowEl = container.querySelector('[data-tree-node="local:default:default:t_rev1"]')
  assert.ok(rowEl)
  assert.ok(container.querySelector('[data-model-section="failed_outcomes"]'), 'done unsuccessful_outcome renders in Failed outcomes section')
  assert.equal(container.querySelector('[data-model-section="stuck"]'), null, 'active Stuck section is omitted when only finished outcomes exist')
  assert.match(rowEl.textContent, /Failed/, 'badge shows Failed instead of Stuck')
  assert.equal(rowEl.querySelector('[data-operator-release="t_rev1"]'), null, 'done card must not render Release button')
  assert.equal(rowEl.querySelector('[data-drawer-release="t_rev1"]'), null, 'drawer must not render Release to ready on done card')

  const dismissBtn = rowEl.querySelector('[data-operator-dismiss="t_rev1"]')
  assert.ok(dismissBtn, 'done unsuccessful_outcome card renders Dismiss button')
  dismissBtn.click()
  assert.deepEqual(actions, ['operator_dismiss_outcome'])

  const drawerDismiss = rowEl.querySelector('[data-drawer-dismiss="t_rev1"]')
  assert.ok(drawerDismiss, 'drawer renders Dismiss button on done card')
  unmount()
})
