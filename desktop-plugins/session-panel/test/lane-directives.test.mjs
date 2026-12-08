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
const gateways = [{ id: 'owner-conn', gateway: 'owner', kind: 'remote' }]
const host = { state: { gateways: { get: () => gateways } } }
globalThis.laneHarness = { React, J, host }
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s,c,n) {
 const stubs = {
 'react':'const R=globalThis.laneHarness.React;export const useState=R.useState,useEffect=R.useEffect',
 'react/jsx-runtime':'const J=globalThis.laneHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
 '@hermes/plugin-sdk':'const H=globalThis.laneHarness;export const COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.(),host=H.host'
 };return stubs[s]?{url:'data:text/javascript,'+encodeURIComponent(stubs[s]),shortCircuit:true}:n(s,c)
}
export async function load(u,c,n){if(u.endsWith('/plugin.js')){const fs=await import('node:fs/promises');return{format:'module',source:await fs.readFile(new URL(u),'utf8'),shortCircuit:true}}return n(u,c)}
`))
const m = await import('../plugin.js'), { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))
const click = selector => React.act(async () => document.querySelector(selector).click())
const input = async value => React.act(async () => {
 const el = document.querySelector('[data-directive-input]')
 Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, value)
 el.dispatchEvent(new window.Event('input', { bubbles: true }))
})
const panel = { connectionId: 'focused-conn', profile: 'work', session: 'project_inbox_a/b' }
const row = { key: 'card:c1', id: 'c1', source: 'card', kind: 'card', title: 'Running card', detail: '', details: [], actions: [], lane: 'a/b', unacked_directive_count: 2 }
const lane = (paused = false, epoch = 0, name = 'a/b') => ({ lane: { name, paused, pause_epoch: epoch, pause_reason: 'Operator request' } })
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { promise, resolve, reject } }
const laneTree = (name = 'a/b', route = panel) => J.jsx(m.LaneControl, { lane: name, panel: route }, JSON.stringify([route, name]))

test('lane payloads encode names and preserve focused remote connection/profile and expected epoch', async () => {
 const calls = []; window.hermesDesktop = { api: async v => { calls.push(v); return lane() } }
 await m.readLaneControl('a/b', panel)
 await m.updateLaneControl('a/b', 'pause', 0, 'reason', panel)
 assert.deepEqual(calls, [
  { path: '/api/plugins/session-panel/lane-control?lane=a%2Fb', timeoutMs: 10000, connectionId: 'focused-conn', profile: 'work', method: 'GET' },
  { path: '/api/plugins/session-panel/lane-control', timeoutMs: 10000, connectionId: 'focused-conn', profile: 'work', method: 'POST', body: { lane: 'a/b', action: 'pause', expected_epoch: 0, reason: 'reason' } }
 ])
 for (const epoch of [-1, undefined, 1.1, '0']) assert.throws(() => m.updateLaneControl('a/b', 'pause', epoch, '', panel), /Refresh/)
 assert.equal(calls.length, 2)
})

test('lane control disabled until epoch known; no optimistic paused badge; resume uses returned epoch', async () => {
 const first = deferred(), write = deferred(), calls = []
 window.hermesDesktop = { api: async v => { calls.push(v); return v.method === 'GET' ? first.promise : calls.filter(c => c.method === 'POST').length === 1 ? write.promise : lane(false, 5) } }
 await paint(laneTree())
 assert.equal(document.querySelector('[data-lane-toggle]').disabled, true)
 await React.act(async () => first.resolve(lane(false, 3)))
 assert.equal(document.querySelector('[data-lane-toggle]').disabled, false)
 await click('[data-lane-toggle]')
 assert.equal(document.querySelector('[data-lane-toggle]').disabled, true)
 assert.equal(document.querySelector('[data-lane-paused]'), null)
 await React.act(async () => write.resolve(lane(true, 4)))
 assert.equal(document.querySelector('[data-lane-paused]').textContent, 'Paused')
 assert.equal(document.querySelector('[data-lane-toggle]').textContent, 'Resume Lane')
 await click('[data-lane-toggle]')
 assert.deepEqual(calls.filter(v => v.method === 'POST').map(v => v.body), [
  { lane: 'a/b', action: 'pause', expected_epoch: 3, reason: '' },
  { lane: 'a/b', action: 'resume', expected_epoch: 4, reason: '' }
 ])
 assert.equal(document.querySelector('[data-lane-paused]'), null)
 await paint(null)
})

test('stale pause conflict refreshes state once and asks another click, never retries mutation', async () => {
 const calls = []; let reads = 0
 window.hermesDesktop = { api: async v => {
  calls.push(v)
  if (v.method === 'GET') return ++reads === 1 ? lane(false, 1) : lane(true, 2)
  throw Error('409: {"detail":{"error":"stale_pause_epoch","message":"epoch changed"}}')
 } }
 await paint(laneTree()); await click('[data-lane-toggle]')
 assert.equal(calls.filter(v => v.method === 'POST').length, 1)
 assert.equal(reads, 2)
 assert.match(document.querySelector('[data-lane-error]').textContent, /click again/)
 assert.equal(document.querySelector('[data-lane-toggle]').textContent, 'Resume Lane')
 await paint(null)
})

test('lane polling is mount scoped, one flight, visibility gated and disposed on route change', async () => {
 const realSet = globalThis.setInterval, realClear = globalThis.clearInterval
 const timers = new Map(); let next = 0
 globalThis.setInterval = (fn, ms) => { assert.equal(ms, 30000); timers.set(++next, fn); return next }
 globalThis.clearInterval = id => timers.delete(id)
 const late = deferred(), calls = []
 window.hermesDesktop = { api: async v => { calls.push(v); return v.connectionId === panel.connectionId ? late.promise : lane(true, 9) } }
 try {
  await paint(laneTree())
  await React.act(async () => { timers.values().next().value(); timers.values().next().value() })
  assert.equal(calls.length, 1, 'no overlapping reads')
  await paint(laneTree('a/b', { ...panel, connectionId: 'next-conn' }))
  assert.equal(timers.size, 1)
  assert.equal(calls[1].connectionId, 'next-conn')
  await React.act(async () => late.resolve(lane(false, 1)))
  assert.equal(document.querySelector('[data-lane-toggle]').textContent, 'Resume Lane')
  Object.defineProperty(document, 'hidden', { value: true, configurable: true })
  await React.act(async () => timers.values().next().value())
  assert.equal(calls.length, 2)
  Object.defineProperty(document, 'hidden', { value: false, configurable: true })
  await React.act(async () => timers.values().next().value())
  assert.equal(calls.length, 3)
  await paint(null); assert.equal(timers.size, 0)
 } finally { await paint(null); globalThis.setInterval = realSet; globalThis.clearInterval = realClear }
})

test('unknown lane outcome disables further mutation and does not auto retry', async () => {
 let posts = 0
 window.hermesDesktop = { api: async v => { if (v.method === 'GET') return lane(); posts++; throw Error('timeout: outcome unknown') } }
 await paint(laneTree()); await click('[data-lane-toggle]')
 assert.equal(posts, 1)
 assert.equal(document.querySelector('[data-lane-toggle]').disabled, true)
 assert.match(document.querySelector('[data-lane-error]').textContent, /unknown/)
 await paint(null)
})

test('directive payload uses qualified owner route, never falls back for an unknown remote', async () => {
 const calls = []; window.hermesDesktop = { api: async v => { calls.push(v); return { directive: { id: 'd1' } } } }
 const owned = { ...row, actions: [{ kind: 'open_card', target: { id: row.id, gateway: 'owner', profile: 'owner-profile' } }] }
 await m.sendCardDirective(owned, '  do this  ', panel)
 assert.deepEqual(calls[0], { path: '/api/plugins/session-panel/directive', timeoutMs: 10000, connectionId: 'owner-conn', profile: 'owner-profile', method: 'POST', body: { card_id: 'c1', body: 'do this', session: panel.session } })
 assert.throws(() => m.sendCardDirective({ ...row, gateway: 'not-connected' }, 'text', panel), /unavailable/)
 assert.throws(() => m.sendCardDirective(row, ' ', panel), /nonempty/)
 assert.equal(calls.length, 1)
})

test('inline directive preserves draft on failure, locks pending and clears only on acknowledged receipt', async () => {
 let flight = deferred(), posts = 0
 window.hermesDesktop = { api: async v => v.path.endsWith('/directive') ? (posts++, flight.promise) : {} }
 await paint(J.jsx(m.DirectiveComposer, { row, panel }))
 await click('[data-directive-open]')
 assert.equal(document.querySelector('[data-directive-send]').disabled, true)
 await input('keep this guidance')
 await click('[data-directive-send]')
 assert.equal(document.querySelector('[data-directive-input]').disabled, true)
 assert.equal(document.querySelector('[data-directive-send]').disabled, true)
 await React.act(async () => flight.reject(Error('timeout: outcome unknown')))
 assert.equal(document.querySelector('[data-directive-input]').value, 'keep this guidance')
 assert.match(document.querySelector('[data-directive-result]').textContent, /Draft kept.*Check the card/)
 assert.equal(posts, 1, 'unknown outcome is not retried')
 flight = deferred()
 await click('[data-directive-send]')
 assert.equal(document.querySelector('[data-directive-input]').value, 'keep this guidance')
 await React.act(async () => flight.resolve({ directive: { id: 'd1' } }))
 assert.equal(document.querySelector('[data-directive-input]').value, '')
 assert.match(document.querySelector('[data-directive-result]').textContent, /awaiting worker acknowledgement/)
 await paint(null)
})

test('running card paints directive badge and composer; other rows do not acquire write controls', async () => {
 window.hermesDesktop = { api: async () => lane(true, 8) }
 const sections = Object.fromEntries(['needs_you', 'stuck', 'running', 'waiting', 'ready', 'done'].map(key => [key, []])); sections.running = [row]; sections.ready = [{ ...row, key: 'ready', id: 'c2' }]
 const model = { version: 1, header: { state: 'running', source: 'derived', label: 'Working', counts: Object.fromEntries(Object.entries(sections).map(([key, rows]) => [key, rows.length])), pips: [] }, sections, freshness: { computed_at: Date.now() / 1000, trusted: true } }
 await paint(m.renderModel(model, { operatorRoute: panel, currentSession: panel.session }))
 assert.ok(document.querySelector('[data-panel-header] [data-lane-paused]'))
 assert.equal(document.querySelector('[data-unacked-directives]').textContent, '2 unacked directives')
 assert.equal(document.querySelectorAll('[data-directive-composer]').length, 1)
 assert.ok(document.querySelector('[data-directive-composer="c1"]'))
 await paint(null)
})

test('conflicts unwrap readable details and suggest directives for a running-locked card', () => {
 assert.match(m.panelErrorMessage(Error(`Error invoking remote method 'api': Error: 409: {"detail":{"error":"card_running_locked","message":"locked"}}`)), /Send Directive/)
 assert.equal(m.panelErrorMessage({ detail: { message: 'Lane is unavailable' }, message: '409' }), 'Lane is unavailable')
})
