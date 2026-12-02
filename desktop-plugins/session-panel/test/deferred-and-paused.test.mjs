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

test('renderModel renders LANE PAUSED banner when pausedLanes or model.paused_lanes is non-empty', async () => {
  const now = 1_800_000_000
  const { model } = makeModel([timerRow('t_short', { now, dueInSeconds: 600 })])

  await paint(P.renderModel(model, { now }))
  assert.equal(document.querySelector('[data-lane-paused-banner]'), null)

  await paint(P.renderModel(model, { now, pausedLanes: ['hermes', 'infra'] }))
  const banner = document.querySelector('[data-lane-paused-banner]')
  assert.ok(banner, 'LANE PAUSED banner renders when pausedLanes is passed')
  assert.equal(banner.getAttribute('data-lane-paused-banner'), 'hermes,infra')
  assert.match(banner.textContent, /Lanes paused/i)
  assert.match(banner.textContent, /hermes, infra/)

  await paint(P.renderModel({ ...model, paused_lanes: ['work'] }, { now }))
  const singleBanner = document.querySelector('[data-lane-paused-banner]')
  assert.ok(singleBanner)
  assert.match(singleBanner.textContent, /Lane paused/i)
  assert.match(singleBanner.textContent, /work/)
})
