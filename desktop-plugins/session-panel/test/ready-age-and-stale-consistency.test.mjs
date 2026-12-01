import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { resolve } from 'node:path'
import { homedir } from 'node:os'

const require = createRequire(resolve(process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`, 'package.json'))
const React = require('react'), J = require('react/jsx-runtime'), { JSDOM } = require('jsdom')
const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test', pretendToBeVisual: true })
globalThis.window = dom.window; globalThis.document = dom.window.document; globalThis.IS_REACT_ACT_ENVIRONMENT = true
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })

let current = { connectionId: 'C1', profile: 'default', session: 'S1' }
const atom = get => ({ get })
const host = {
  state: {
    focusedStoredSessionId: atom(() => current.session),
    focusedSessionId: atom(() => current.session),
    focusedSessionOwner: atom(() => ({ connectionId: current.connectionId, profile: current.profile })),
    connectionId: atom(() => current.connectionId),
    profile: atom(() => current.profile)
  },
  composer: { setDraft: async () => {}, focus: () => {} },
  request: async () => ({}),
  connections: async () => []
}
globalThis.readyHarness = { React, J, host }
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s,c,n) {
  const m = {
    'react': 'const R=globalThis.readyHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef',
    'react/jsx-runtime': 'const J=globalThis.readyHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
    '@hermes/plugin-sdk': 'const H=globalThis.readyHarness,R=H.React,F=p=>R.createElement(R.Fragment,null,p.children);export const Dialog=F,DialogContent=F,DialogHeader=F,DialogTitle=F,DialogDescription=F,host=H.host,Codicon=()=>null,DisclosureCaret=()=>null,COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.(),ContextMenu=F,ContextMenuTrigger=F,ContextMenuContent=()=>null,ContextMenuItem=()=>null'
  }; return m[s]?{url:'data:text/javascript,'+encodeURIComponent(m[s]),shortCircuit:true}:n(s,c)
}
export async function load(u,c,n) {
  if(u.endsWith('/plugin.js')) { const fs=await import('node:fs/promises');return {format:'module',source:await fs.readFile(new URL(u),'utf8'),shortCircuit:true} }
  return n(u,c)
}`))

const m = await import('../plugin.js')
const { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))

function makeModel({ now = 1_800_000_000, computedAt = now, sections = {}, counts = null } = {}) {
  const fullSections = {
    needs_you: [], stuck: [], running: [], waiting: [], ready: [], done: [],
    ...sections
  }
  const fullCounts = counts || Object.fromEntries(Object.entries(fullSections).map(([k, v]) => [k, v.length]))
  return {
    version: 1,
    revision: 'rev-1',
    freshness: { trusted: true, computed_at: computedAt, ttl_s: 60 },
    header: {
      source: 'derived',
      state: fullCounts.needs_you ? 'needs_you' : fullCounts.stuck ? 'stuck' : fullCounts.ready ? 'waiting' : 'waiting',
      label: fullCounts.needs_you ? 'needs you' : 'waiting',
      counts: fullCounts,
      pips: Object.entries(fullCounts).filter(([, c]) => c > 0).map(([section, count]) => ({ section, count, label: section }))
    },
    sections: fullSections,
    groups: [],
    diagnostics: []
  }
}

test('READY rows display elapsed ready wait time even when execution reason is unknown or expired', async () => {
  const now = 1_800_000_000
  const model = makeModel({
    now,
    sections: {
      ready: [
        {
          key: 'c:1', id: 't_ready_1', kind: 'card', title: 'Queued implementation card',
          detail: 'ready · execution reason unknown',
          ready_since: now - 14 * 60,
          details: [], actions: [],
          non_running_reason: { freshness: 'current', observed_at: now - 500, valid_until: now - 100 }
        },
        {
          key: 'c:2', id: 't_ready_2', kind: 'card', title: 'Long waiting ready card',
          detail: 'ready · Waiting for admission to lane',
          ready_since: now - (2 * 3600 + 10 * 60),
          details: [], actions: []
        },
        {
          key: 'c:3', id: 't_ready_3', kind: 'card', title: 'Card without ready timestamp',
          detail: 'ready · execution reason unknown',
          details: [], actions: []
        }
      ]
    }
  })

  await paint(m.renderModel(model, { now, vouched: true }))
  const ages = [...document.querySelectorAll('[data-ready-age]')].map(el => el.textContent).sort()
  assert.deepEqual(ages, ['waiting 14m', 'waiting 2h 10m'])
})

test('expireNativeWaits pins downgraded needs_you and stuck rows to the top of WAITING regardless of JSON key order', () => {
  const now = 1_800_000_000
  // Deliberately put `waiting` BEFORE `needs_you` and `stuck` in object key order (as sorted JSON does).
  const model = makeModel({ now, computedAt: now - 120 })
  model.sections = {
    done: [],
    waiting: [
      { key: 'c:wait1', id: 't_wait1', kind: 'card', title: 'Normal waiting card', detail: 'waiting on parent', details: [], actions: [] }
    ],
    stuck: [
      { key: 'c:stuck1', id: 't_stuck1', kind: 'card', title: 'Overdue triage card', detail: 'overdue triage · in triage · 4d', attention: 'triage_overdue', details: [], actions: [] }
    ],
    needs_you: [
      { key: 'c:ask1', id: 't_ask1', kind: 'card', title: 'Blocked decision card', detail: 'needs_you', details: [], actions: [], options: [{ choice_id: 'a', label: 'Yes' }] }
    ],
    running: [],
    ready: []
  }
  model.header.counts = { done: 0, waiting: 1, stuck: 1, needs_you: 1, running: 0, ready: 0 }

  const expired = m.expireNativeWaits(model, now, false)
  assert.deepEqual(expired.sections.waiting.map(r => r.id), ['t_ask1', 't_stuck1', 't_wait1'])
  assert.match(expired.sections.waiting[0].detail, /status unknown · last known: needs_you/)
  assert.match(expired.sections.waiting[1].detail, /status unknown · last known: overdue triage/)
})

test('stale panel header shows a clickable Refresh button that invokes onRefresh', async () => {
  const now = 1_800_000_000
  const model = makeModel({
    now,
    computedAt: now - 180,
    sections: {
      needs_you: [
        { key: 'c:ask1', id: 't_ask1', kind: 'card', title: 'Needs decision', detail: 'needs_you', details: [], actions: [], options: [] }
      ]
    }
  })

  let refreshes = 0
  await paint(m.renderModel(model, { now, vouched: false, onRefresh: () => { refreshes++ } }))
  const btn = document.querySelector('[data-panel-refresh]')
  assert.ok(btn, 'stale panel header renders a Refresh button')
  await React.act(async () => btn.click())
  assert.equal(refreshes, 1)

  // Fresh model hides the Refresh button.
  const freshModel = makeModel({
    now,
    computedAt: now - 5,
    sections: {
      needs_you: [
        { key: 'c:ask1', id: 't_ask1', kind: 'card', title: 'Needs decision', detail: 'needs_you', details: [], actions: [], options: [] }
      ]
    }
  })
  await paint(m.renderModel(freshModel, { now, vouched: true, onRefresh: () => { refreshes++ } }))
  assert.equal(document.querySelector('[data-panel-refresh]'), null)
})

test('feedReconcile refreshes a cached model whose computed_at aged past TTL even when feed heartbeat vouches', async () => {
  m.resetFeedForTests()
  const calls = []
  let rev = 1
  const nowS = Math.floor(Date.now() / 1000)
  const staleModel = makeModel({
    now: nowS,
    computedAt: nowS - 180,
    sections: { needs_you: [{ key: 'c:1', id: 't_1', kind: 'card', title: 'Ask', detail: 'needs_you', details: [], actions: [] }] }
  })
  const freshModel = makeModel({
    now: nowS,
    computedAt: nowS,
    sections: { needs_you: [{ key: 'c:1', id: 't_1', kind: 'card', title: 'Ask', detail: 'needs_you', details: [], actions: [] }] }
  })
  freshModel.revision = 'rev-fresh'

  let nextModel = staleModel
  window.hermesDesktop = {
    api: async req => {
      calls.push(req)
      rev += 1
      return { feed: 'session-panel', profile: 'default', epoch: 'ep-1', rev, reset: false, bundles: { S1: { session: 'S1', lineage: ['S1'], tasks: [], model: nextModel } } }
    }
  }

  await m.feedCatchUp({ connectionId: 'C1', profile: 'default', sessions: ['S1'] })
  // Simulate live heartbeat vouching for S1 while cached model has aged >60s.
  m.onFeedEvent({ payload: { feed: 'session-panel', profile: 'default', epoch: 'ep-1', rev, heartbeat: true, fresh: ['S1'] } })
  await new Promise(r => setTimeout(r, 0))
  assert.equal(m.feedVouches({ connectionId: 'C1', profile: 'default', session: 'S1' }), true)

  nextModel = freshModel
  const beforeCalls = calls.length
  const ok = await m.feedReconcile({ connectionId: 'C1', profile: 'default', session: 'S1' })
  assert.equal(ok, true)
  assert.equal(calls.length, beforeCalls + 1)
  assert.equal(m.cachedModel({ connectionId: 'C1', profile: 'default', session: 'S1' }).revision, 'rev-fresh')

  // Once fresh and vouched, feedReconcile is a no-op again.
  assert.equal(m.feedReconcile({ connectionId: 'C1', profile: 'default', session: 'S1' }), null)
})
