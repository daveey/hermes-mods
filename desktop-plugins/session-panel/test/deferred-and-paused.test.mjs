import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { resolve } from 'node:path'
import { homedir } from 'node:os'

const require = createRequire(
  process.env.HERMES_DESKTOP_PACKAGE
    || resolve(process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`, 'package.json')
)
const React = require('react')
const J = require('react/jsx-runtime')
const { createRoot } = require('react-dom/client')
const { JSDOM } = require('jsdom')

const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test' })
globalThis.window = dom.window
globalThis.document = dom.window.document
globalThis.localStorage = dom.window.localStorage
globalThis.IS_REACT_ACT_ENVIRONMENT = true
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })

globalThis.deferredHarness = { React, J }
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s, c, n) {
  const m = {
    'react': 'const R=globalThis.deferredHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef',
    'react/jsx-runtime': 'const J=globalThis.deferredHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
    '@hermes/plugin-sdk': 'const R=globalThis.deferredHarness.React,F=p=>R.createElement(R.Fragment,null,p.children);export const host={state:{}},COMPOSER_AREAS={top:"composer.top"},useValue=()=>null,ContextMenu=F,ContextMenuTrigger=F,ContextMenuContent=()=>null,ContextMenuItem=()=>null'
  }
  return m[s] ? { url: 'data:text/javascript,' + encodeURIComponent(m[s]), shortCircuit: true } : n(s, c)
}
export async function load(u, c, n) {
  if (u.endsWith('/plugin.js')) {
    const fs = await import('node:fs/promises')
    return { format: 'module', source: await fs.readFile(new URL(u), 'utf8'), shortCircuit: true }
  }
  return n(u, c)
}`))

const P = await import('../plugin.js')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))

function makeModel(waitingRows, extra = {}) {
  const now = 1_800_000_000
  return {
    now,
    model: {
      version: 1,
      revision: 'r1',
      freshness: { computed_at: now - 5, ttl_s: 60, trusted: true },
      header: {
        state: 'waiting',
        label: 'waiting',
        source: 'derived',
        counts: { needs_you: 0, stuck: 0, running: 0, waiting: waitingRows.length, ready: 0, done: 0 },
        pips: [{ section: 'waiting', label: 'Waiting', count: waitingRows.length, wait_kind: 'clock' }]
      },
      sections: { needs_you: [], stuck: [], running: [], waiting: waitingRows, ready: [], done: [] },
      ...extra
    }
  }
}

function timerRow(id, { now, dueInSeconds, label = 'scheduled check', extra = {} }) {
  return {
    key: `card:${id}`,
    id,
    kind: 'card',
    source: 'card',
    status: 'scheduled',
    title: `Card ${id}`,
    waiting_since: now - 300,
    wait_kind: 'clock',
    actions: [{ kind: 'open_card', target: { id, gateway: 'aurora', profile: 'default' }, label: 'Open card' }],
    options: [],
    blocker: {
      kind: 'TIMER',
      target: { label },
      status: {
        word: 'left',
        since: now + dueInSeconds,
        clock_text: { text: [{ timestamp: now + dueInSeconds, format: 'remaining' }, ' left'] }
      },
      last_known: false
    },
    ...extra
  }
}

test('isDeferredWait classifies >48h timers, is_deferred flag, and Deferred Track labels while keeping short timers as TIMER', () => {
  const now = 1_800_000_000
  assert.equal(P.isDeferredWait(timerRow('short', { now, dueInSeconds: 2 * 3600 }), now), false)
  assert.equal(P.isDeferredWait(timerRow('boundary', { now, dueInSeconds: 48 * 3600 }), now), false)
  assert.equal(P.isDeferredWait(timerRow('long', { now, dueInSeconds: 48 * 3600 + 60 }), now), true)
  assert.equal(P.isDeferredWait(timerRow('flagged', { now, dueInSeconds: 600, extra: { is_deferred: true } }), now), true)
  assert.equal(P.isDeferredWait(timerRow('bracket', { now, dueInSeconds: 600, label: '[Deferred] waiting on Q3' }), now), true)
  assert.equal(P.isDeferredWait(timerRow('track', { now, dueInSeconds: 600, extra: { schedule_reason: 'Deferred Track 5 until ready' } }), now), true)
  assert.equal(P.isDeferredWait({ key: 'ci', blocker: { kind: 'CI', status: { since: now + 999999 } } }, now), false)
  assert.equal(P.isDeferredWait({
    key: 'card:blocked_on_deferred',
    status: 'blocked',
    wait_kind: 'card',
    effectively_deferred: true,
    blocker: { kind: 'CARD', target: { label: 'Deferred root' }, status: { word: 'scheduled' }, last_known: false }
  }, now), true)
  assert.equal(P.isDeferredWait({
    key: 'card:blocker_eff_deferred',
    status: 'blocked',
    wait_kind: 'card',
    blocker: { kind: 'CARD', effectively_deferred: true, target: { label: 'Deferred root' }, status: { word: 'scheduled' }, last_known: false }
  }, now), true)
  assert.equal(P.isDeferredWait({
    key: 'card:blocked_not_deferred',
    status: 'blocked',
    wait_kind: 'card',
    effectively_deferred: false,
    blocker: { kind: 'CARD', target: { label: 'Active root' }, status: { word: 'running' }, last_known: false }
  }, now), false)
})

test('renderModel renders DEFERRED badge, waiting tally, and Undefer button for >48h / deferred cards', async () => {
  const now = 1_800_000_000
  const rows = [
    timerRow('t_def1', { now, dueInSeconds: 13 * 86400 + 6 * 3600, label: '[Deferred] parked for 2 weeks' }),
    timerRow('t_def2', { now, dueInSeconds: 72 * 3600 }),
    timerRow('t_short', { now, dueInSeconds: 30 * 60 }),
    {
      key: 'card:t_dep',
      id: 't_dep',
      kind: 'card',
      source: 'card',
      title: 'Waiting on parent',
      waiting_since: now - 100,
      wait_kind: 'card',
      actions: [],
      options: [],
      blocker: { kind: 'CARD', target: { label: 'Parent card' }, status: { word: 'running' }, last_known: false }
    }
  ]
  const { model } = makeModel(rows)
  const actions = []
  await paint(P.renderModel(model, { now, onAction: (row, action) => actions.push({ id: row.id, action }) }))

  const heading = document.querySelector('[data-section="waiting"]').textContent
  assert.equal(heading, 'Waiting · 4 · 2 deferred · 1 TIMER · 1 card')

  const deferredRows = [...document.querySelectorAll('[data-deferred]')]
  assert.equal(deferredRows.length, 2)
  assert.deepEqual(
    deferredRows.map(el => el.querySelector('[data-blocker-kind]').textContent),
    ['DEFERRED', 'DEFERRED']
  )

  const shortRow = document.querySelector('[data-panel-row="card:t_short"]')
  assert.equal(shortRow.hasAttribute('data-deferred'), false)
  assert.equal(shortRow.querySelector('[data-blocker-kind]').textContent, 'TIMER')
  assert.equal(shortRow.querySelector('[data-operator-undefer]'), null)

  const undeferBtn = document.querySelector('[data-operator-undefer="t_def1"]')
  assert.ok(undeferBtn, 'deferred card exposes Undefer button')
  assert.equal(undeferBtn.textContent, 'Undefer')
  await React.act(async () => { undeferBtn.click() })
  assert.equal(actions.length, 1)
  assert.equal(actions[0].id, 't_def1')
  assert.equal(actions[0].action.kind, 'operator_undefer')
  assert.equal(actions[0].action.target.id, 't_def1')
})

test('rowAnomaly and renderModel handle effectively_deferred and transitively_stuck waiting cards', async () => {
  const now = 1_800_000_000
  const stuckDepRow = {
    key: 'card:t_trans_stuck',
    id: 't_trans_stuck',
    stuck_roots: [{ id: 't_root', waiting_count: 143, count_scope: 'panel_snapshot' }],
    kind: 'card',
    source: 'card',
    status: 'blocked',
    title: 'Downstream blocked on stuck root',
    waiting_since: now - 600,
    wait_kind: 'card',
    effectively_deferred: false,
    transitively_stuck: true,
    actions: [],
    options: [],
    blocker: { kind: 'CARD', target: { label: 'Stuck root card' }, status: { word: 'blocked' }, last_known: false }
  }
  const deferredDepRow = {
    key: 'card:t_eff_def',
    id: 't_eff_def',
    kind: 'card',
    source: 'card',
    status: 'blocked',
    title: 'Downstream blocked on deferred root',
    waiting_since: now - 300,
    wait_kind: 'card',
    effectively_deferred: true,
    transitively_stuck: true,
    actions: [],
    options: [],
    blocker: { kind: 'CARD', target: { label: 'Deferred root card' }, status: { word: 'scheduled' }, last_known: false }
  }
  const healthyDepRow = {
    key: 'card:t_healthy_dep',
    id: 't_healthy_dep',
    kind: 'card',
    source: 'card',
    status: 'blocked',
    title: 'Downstream blocked on running root',
    waiting_since: now - 120,
    wait_kind: 'card',
    effectively_deferred: false,
    transitively_stuck: false,
    actions: [],
    options: [],
    blocker: { kind: 'CARD', target: { label: 'Running root card' }, status: { word: 'running' }, last_known: false }
  }

  const stuckAnom = P.rowAnomaly(stuckDepRow, 'waiting', now, P.isDeferredWait(stuckDepRow, now))
  assert.equal(stuckAnom.state, 'warn')
  assert.equal(stuckAnom.severity, 'warning')
  assert.match(stuckAnom.label, /stuck prerequisite/i)

  // Effectively deferred takes precedence over transitively_stuck warning
  const deferredAnom = P.rowAnomaly(deferredDepRow, 'waiting', now, P.isDeferredWait(deferredDepRow, now))
  assert.equal(deferredAnom.state, 'ok')

  const healthyAnom = P.rowAnomaly(healthyDepRow, 'waiting', now, P.isDeferredWait(healthyDepRow, now))
  assert.equal(healthyAnom.state, 'ok')

  const { model } = makeModel([stuckDepRow, deferredDepRow, healthyDepRow])
  await paint(P.renderModel(model, { now }))

  const heading = document.querySelector('[data-section="waiting"]').textContent
  assert.equal(heading, 'Waiting · 3 · 2 card · 1 deferred')

  const stuckEl = document.querySelector('[data-panel-row="card:t_trans_stuck"]')
  assert.equal(stuckEl.hasAttribute('data-deferred'), false)
  const warnBadge = stuckEl.querySelector('[data-health-badge="warn"]')
  assert.ok(warnBadge, 'transitively_stuck waiting card renders warning badge')
  assert.match(warnBadge.textContent, /Blocked on stuck prerequisite/)
  assert.equal(stuckEl.querySelector('[data-stuck-root]').textContent, '143 waiting behind t_root (this panel)')

  const effDefEl = document.querySelector('[data-panel-row="card:t_eff_def"]')
  assert.equal(effDefEl.hasAttribute('data-deferred'), true)
  assert.equal(effDefEl.querySelector('[data-blocker-kind]').textContent, 'DEFERRED')
  assert.equal(effDefEl.querySelector('[data-health-badge="warn"]'), null)

  const healthyEl = document.querySelector('[data-panel-row="card:t_healthy_dep"]')
  assert.equal(healthyEl.hasAttribute('data-deferred'), false)
  assert.equal(healthyEl.querySelector('[data-health-badge]'), null)
})

test('stale and unknown waiting evidence loses stuck-root authority', async () => {
  const now = 1_800_000_000
  const row = { key: 'card:expired', id: 'expired', kind: 'card', source: 'card',
    status: 'blocked', title: 'Expired dependent', wait_kind: 'card', actions: [], options: [],
    transitively_stuck: true, stuck_roots: [{ id: 'root', waiting_count: 2 }] }
  const { model } = makeModel([row], { freshness: { computed_at: now - 100, ttl_s: 60, trusted: true } })
  const expired = P.expireNativeWaits(model, now).sections.waiting[0]
  assert.notEqual(expired.transitively_stuck, true)
  assert.equal(expired.stuck_roots, undefined)
  for (const evidence of [expired, { ...row, evidence_state: 'unknown' }]) {
    assert.equal(P.rowAnomaly(evidence, 'waiting', now).state, 'ok')
  }
  await paint(P.renderModel(model, { now }))
  assert.match(document.body.textContent, /status unknown/)
  assert.equal(document.querySelector('[data-stuck-root]'), null)
  assert.doesNotMatch(document.body.textContent, /Blocked on stuck prerequisite|waiting behind root/)
})

test('transitively-deferred blocked card shows DEFERRED badge without Undefer button and keeps Release to ready in drawer', async () => {
  const now = 1_800_000_000
  const transitivelyDeferred = {
    key: 'card:t_trans_def',
    id: 't_trans_def',
    kind: 'card',
    source: 'card',
    status: 'blocked',
    title: 'Blocked behind deferred root',
    waiting_since: now - 300,
    wait_kind: 'card',
    is_deferred: false,
    effectively_deferred: true,
    actions: [],
    options: [],
    blocker: { kind: 'CARD', target: { label: 'Deferred root' }, status: { word: 'scheduled' }, last_known: false }
  }
  const directlyDeferred = timerRow('t_direct_def', { now, dueInSeconds: 72 * 3600, extra: { is_deferred: true, effectively_deferred: true } })

  assert.equal(P.isDeferredWait(transitivelyDeferred, now), true)
  assert.equal(P.isDirectlyDeferred(transitivelyDeferred, now), false)
  assert.equal(P.isDeferredWait(directlyDeferred, now), true)
  assert.equal(P.isDirectlyDeferred(directlyDeferred, now), true)

  const { model } = makeModel([transitivelyDeferred, directlyDeferred])
  const actions = []
  await paint(P.renderModel(model, {
    now,
    expandedKeys: new Set(['card:t_trans_def', 'card:t_direct_def']),
    onToggleExpand: () => {},
    onAction: (row, action) => actions.push({ id: row.id, action })
  }))

  const transEl = document.querySelector('[data-panel-row="card:t_trans_def"]')
  assert.equal(transEl.hasAttribute('data-deferred'), true)
  assert.equal(transEl.querySelector('[data-blocker-kind]').textContent, 'DEFERRED')
  assert.equal(transEl.querySelector('[data-operator-undefer="t_trans_def"]'), null, 'no inline Undefer on blocked transitively-deferred card')

  const transDrawer = document.querySelector('[data-row-drawer="card:t_trans_def"]')
  assert.ok(transDrawer, 'drawer renders for expanded transitively-deferred card')
  assert.equal(transDrawer.querySelector('[data-drawer-undefer="t_trans_def"]'), null, 'no drawer Undefer on blocked transitively-deferred card')
  const releaseBtn = transDrawer.querySelector('[data-drawer-release="t_trans_def"]')
  assert.ok(releaseBtn, 'drawer keeps Release to ready on blocked transitively-deferred card')
  assert.equal(releaseBtn.textContent, 'Release to ready')

  const directDrawer = document.querySelector('[data-row-drawer="card:t_direct_def"]')
  assert.ok(directDrawer.querySelector('[data-drawer-undefer="t_direct_def"]'), 'directly-deferred scheduled card still exposes drawer Undefer')
  assert.equal(directDrawer.querySelector('[data-drawer-release="t_direct_def"]'), null)
})

test('healthy dependency chains and unread CI job states never count as stalled', async () => {
  const now = 1_800_000_000
  const ciRow = (id, word, extra = {}) => ({
    key: `card:${id}`, id, kind: 'card', source: 'card', status: 'scheduled', title: `CI ${id}`,
    waiting_since: now - 6 * 3600, wait_kind: 'ci', wait_eta: { expected_s: 1100 }, actions: [], options: [],
    blocker: { kind: 'CI', target: { label: 'PR #2317' }, status: { word }, last_known: false }, ...extra
  })
  const unread = ciRow('t_ci_unknown', 'unknown')
  const runningLong = ciRow('t_ci_running', 'running')
  const deferredChain = {
    key: 'card:t_dep_def', id: 't_dep_def', kind: 'card', source: 'card', status: 'blocked', title: 'Behind Dec 16 clock',
    waiting_since: now - 2 * 86400, wait_kind: 'card', actions: [], options: [],
    blocker: { kind: 'CARD', effectively_deferred: true, target: { label: 'Room minis disk floor' }, status: { word: 'scheduled' },
               then: { kind: 'TIMER', label: 'scheduled check', status: { word: 'left', since: now + 11 * 86400 } }, last_known: false }
  }
  const ciChain = {
    key: 'card:t_dep_ci', id: 't_dep_ci', kind: 'card', source: 'card', status: 'blocked', title: 'Behind fixture PR',
    waiting_since: now - 86400, wait_kind: 'card', actions: [], options: [],
    blocker: { kind: 'CARD', target: { label: 'Fixture composition' }, status: { word: 'scheduled' },
               then: { kind: 'CI', label: 'PR #2317', status: { word: 'unknown' } }, last_known: false }
  }
  // Older backends still send the retired `unknown` sidecar health; it is not attention.
  const legacy = { state: 'unknown', label: 'Probe unknown', attempts: [], recent_events: [] }
  assert.equal(P.rowAnomaly(unread, 'waiting', now, false, legacy).state, 'ok')
  assert.equal(P.rowAnomaly(unread, 'waiting', now, false).state, 'ok')
  // A known in-flight job far past its history is still flagged.
  assert.equal(P.rowAnomaly(runningLong, 'waiting', now, false).state, 'overdue')
  assert.equal(P.isDeferredWait(deferredChain, now), true)
  assert.equal(P.rowAnomaly(ciChain, 'waiting', now, P.isDeferredWait(ciChain, now)).state, 'ok')

  const { model } = makeModel([unread, deferredChain, ciChain])
  const panelHealth = { rows: { 'card:t_ci_unknown': legacy }, momentum: {} }
  await paint(P.renderModel(model, { now, panelHealth }))
  const text = document.getElementById('root').textContent
  assert.doesNotMatch(text, /stalled/i)
  assert.doesNotMatch(text, /Probe unknown/)
  assert.equal(document.querySelector('[data-panel-row="card:t_dep_def"] [data-blocker-kind]').textContent, 'DEFERRED')
  assert.equal(document.querySelector('[data-panel-row="card:t_dep_ci"] [data-blocker-kind]').textContent, 'CARD')
})
