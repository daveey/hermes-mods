import './fixtures/cache-hooks.mjs'
import { test, after, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { resolve } from 'node:path'
import { homedir } from 'node:os'
const require = createRequire(resolve(process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`, 'package.json'))
const React = require('react'), J = require('react/jsx-runtime')
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test', pretendToBeVisual: true })
globalThis.window = dom.window; globalThis.document = dom.window.document
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const Details = React.createContext(null)
const atom = v => ({ get: () => v })
const host = { state: { focusedStoredSessionId: atom(null), connectionId: atom('wrong-ambient'), profile: atom('wrong-profile') } }
globalThis.taskHarness = { React, J, host, Details }
register('data:text/javascript,' + encodeURIComponent(`export async function resolve(s,c,n){const map={'react':'const R=globalThis.taskHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef','react/jsx-runtime':'const J=globalThis.taskHarness.J;export const jsx=J.jsx,jsxs=J.jsxs','@hermes/plugin-sdk':'const H=globalThis.taskHarness;export const host=H.host,COMPOSER_AREAS={top:"composer.top"},TRANSCRIPT_DIRECTIVE_AREA="transcript.directives",KANBAN_TASK_DETAILS_AREA="kanban.task-details",useKanbanTaskDetails=()=>H.React.useContext(H.Details),useValue=a=>a?.get(),MessageTextContent=({text})=>text'};return map[s]?{url:'data:text/javascript,'+encodeURIComponent(map[s]),shortCircuit:true}:n(s,c)}`))
const m = await import('../plugin.js')
const { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const el = () => document.getElementById('root')
const flush = () => new Promise(r => setTimeout(r, 0))
const show = async (details, call, count = 1) => React.act(async () => { root.render(React.createElement(Details.Provider, { value: details }, ...Array.from({ length: count }, (_,i) => React.createElement(m.TaskDecisions, { key: i, call })))); await flush() })
const click = async label => React.act(async () => { const b = [...el().querySelectorAll('button')].find(b => b.textContent === label); assert.ok(b, label); b.click(); await flush() })
const details = { taskId: 'task & original', board: 'ops/main', ownerGatewayId: 'registry-connection', ownerProfileId: 'ops' }
let serial = 0
const request = () => ({ schemaVersion: 2, requestId: `00000000-0000-4000-8000-${String(++serial).padStart(12,'0')}`, revision: 7, kind: 'approval', title: 'Release exact task', owner: { gatewayId: 'producer-install-id', profile: 'ops', storedSessionId: 'original-session' }, state: 'open', scope: { complete: true, markdown: 'Release only the stamped owner-local task.\nKeep all other guards.', sourceRefs: [] }, aliases: [], limits: [{ key: 'task', value: 'one exact revision' }], exclusions: ['No other tasks'], outcomes: { approve: 'Release this task only', decline: 'Keep this task bound', revise: 'Stay blocked' }, choices: [{ id: 'release', label: 'Release', effect: 'approve' }, { id: 'keep', label: "Don’t release", effect: 'decline' }], presentation: { kind: 'kanban-question', question: 'Release?', details: 'Original stamped revision', sourceRef: { type: 'kanban', gatewayId: 'producer-install-id', profile: 'ops', board: details.board, id: details.taskId } } })
const backend = r => async path => path.includes('/task-requests?') ? { requests: r ? [r] : [] } : { request: r }
let testConnection = 0
beforeEach(() => { details.ownerGatewayId = `registry-connection-${++testConnection}` })
after(async () => { await React.act(async () => root.unmount()); dom.window.close() })

for (const delivery of ['pending', 'failed', 'delivered', 'dependency']) test(`closed source offer retains ${delivery} readback and exact owner result without resubmission`, async () => {
 const r = request(), calls = []; let committed = false
 const opId = `closed-${delivery}`
 const recorded = { ...r, state: 'resolved', resolution: { operationId: opId, revision: r.revision, choiceId: 'release' } }
 const call = async (path, opts) => {
  calls.push([path, opts])
  assert.equal(opts.connectionId, details.ownerGatewayId); assert.equal(opts.profile, details.ownerProfileId)
  if (opts.method === 'POST') { committed = true; return { request: recorded, operation: { operationId: opId, dispatchState: 'pending' } } }
  if (path.includes('/task-requests?')) return { requests: committed ? [] : [r] }
  assert.equal(opts.session, r.owner.storedSessionId)
  if (path.includes('/receipts')) return delivery === 'dependency' ? { phase: 'not_applied', receipts: [{ phase: 'not_applied', reason: 'dependency still blocked' }] } : { phase: 'acknowledged', receipts: [{ phase: 'acknowledged', evidence: [] }] }
  if (path.includes('/operations/')) return { request: recorded, operation: { operationId: opId, dispatchState: delivery === 'dependency' ? 'delivered' : delivery, ...(delivery === 'failed' ? { error: 'dependency still blocked' } : {}) } }
  return { request: committed ? recorded : r }
 }
 await show(details, call)
 const old = el().querySelector('[data-decision-effect="approve"]')
 await click('Release')
 await React.act(async () => { window.dispatchEvent(new window.Event('hermes:user-steps-changed')); await flush(); await flush() })
 assert.ok(el().querySelector('[data-action-request]'), 'recorded row survives the open-offer lookup becoming empty')
 assert.match(el().textContent, ['delivered', 'dependency'].includes(delivery) ? /Confirmed — decision delivered/ : delivery === 'failed' ? /delivery unconfirmed/ : /delivery pending/)
 if (delivery === 'dependency') assert.match(el().textContent, /did not apply it: dependency still blocked/)
 if (delivery === 'delivered') assert.match(el().textContent, /acknowledged this exact revision/)
 const exactReads = calls.filter(([p]) => p.includes(`/requests/${r.requestId}?session=`))
 assert.ok(exactReads.length > 1, 'omitted row is re-read on its original owner')
 await React.act(async () => { old.click(); await flush() })
 assert.equal(calls.filter(([,o]) => o.method === 'POST').length, 1)
 // A new drawer in this runtime recovers only the recorded exact scoped request.
 await show(null, call)
 await show(details, call)
 assert.ok(el().querySelector('[data-action-request]'))
 for (const foreign of [{ taskId: 'other-task' }, { board: 'other-board' }, { ownerGatewayId: 'other-connection' }, { ownerProfileId: 'other-profile' }]) {
  await show({ ...details, ...foreign }, async () => ({ requests: [] }))
  assert.equal(el().textContent, '', 'recorded metadata cannot cross task/board/connection/profile')
 }
 await show(null, call)
})

test('intent-only storage after a hard reload cannot invent missing owner/task request metadata', async () => {
 const r = request()
 const key = 'hermes.actionIntent.v2:' + JSON.stringify([details.ownerGatewayId, details.ownerProfileId, r.owner.storedSessionId]) + ':' + m.requestKey(r)
 window.localStorage.setItem(key, JSON.stringify({ session: r.owner.storedSessionId, expectedRevision: r.revision, choiceId: 'release', idempotencyKey: 'durable-only-no-request' }))
 const calls = []
 try {
  await show(null, backend(null))
  await show(details, async (path, opts) => { calls.push([path, opts]); return { requests: [] } })
  assert.equal(el().textContent, '')
  assert.equal(calls.length, 1)
  assert.match(calls[0][0], /\/task-requests\?/)
 } finally { window.localStorage.removeItem(key); await show(null, backend(null)) }
})

for (const delivery of ['pending', 'failed', 'delivered', 'dependency']) test(`hard reload discovers original recorded ${delivery} result with no in-memory metadata or resubmission`, async () => {
 const r = request(), calls = []
 const opId = `reload-${delivery}`
 const recorded = { ...r, state: 'resolved', resolution: { operationId: opId, revision: r.revision, choiceId: 'release' } }
 const key = 'hermes.actionIntent.v2:' + JSON.stringify([details.ownerGatewayId, details.ownerProfileId, r.owner.storedSessionId]) + ':' + m.requestKey(r)
 window.localStorage.setItem(key, JSON.stringify({ session: r.owner.storedSessionId, expectedRevision: r.revision, choiceId: 'release', idempotencyKey: 'durable-reload' }))
 const call = async (path, opts) => {
  calls.push([path, opts])
  assert.notEqual(opts.method, 'POST', 'recovery must only read')
  if (path.includes('/task-requests?')) return { requests: [recorded] }
  if (path.includes('/receipts')) return delivery === 'dependency' ? { phase: 'not_applied', receipts: [{ phase: 'not_applied', reason: 'dependency still blocked' }] } : { phase: 'acknowledged', receipts: [{ phase: 'acknowledged', evidence: [] }] }
  if (path.includes('/operations/')) return { request: recorded, operation: { operationId: opId, dispatchState: delivery === 'dependency' ? 'delivered' : delivery, ...(delivery === 'failed' ? { error: 'exact failed release', lastError: { message: 'Release refused: safety_restricted' } } : ['dependency','delivered'].includes(delivery) ? { receipt: { released: details.taskId, outcome: delivery === 'dependency' ? 'waiting_on_parents' : 'released' } } : {}) } }
  return { request: recorded }
 }
 try {
  await show(null, call)
  await show(details, call)
  await React.act(async () => { await flush(); await flush() })
  assert.ok(el().querySelector('[data-action-request]'))
  assert.match(el().textContent, ['delivered', 'dependency'].includes(delivery) ? /Confirmed — decision delivered/ : delivery === 'failed' ? /delivery unconfirmed/ : /delivery pending/)
  if (delivery === 'dependency') {
   assert.match(el().textContent, /did not apply it: dependency still blocked/)
   assert.match(el().textContent, /remaining dependencies still prevent work/)
  }
  if (delivery === 'delivered') assert.match(el().textContent, /Stop released\. Execution has not been confirmed started/)
  if (delivery === 'failed') assert.match(el().textContent, /Owner result: Release refused: safety_restricted/)
  assert.equal(el().querySelector('[data-decision-effect="approve"]'), null)
  assert.ok(calls.some(([p]) => p.includes('/operations/')))
 } finally { window.localStorage.removeItem(key); await show(null, call) }
})

test('registers optional host task seam contribution', () => {
 const registrations = []
 const stop = m.default.register({ register: x => registrations.push(x) })
 assert.equal(registrations.find(x => x.id === 'task-decisions').area, 'kanban.task-details')
 stop()
})

test('mounted wrapper GETs exact board/task/owner; no focused session needed; full scope and original decision revision', async () => {
 const r = request(), calls = []; let finish
 const recorded = { ...r, state: 'resolved', resolution: { operationId: 'op', revision: r.revision, choiceId: 'release' } }
 const call = async (path, opts) => {
  calls.push([path, opts]); assert.equal(opts.connectionId, details.ownerGatewayId); assert.equal(opts.profile, details.ownerProfileId)
  if (opts.method === 'POST') return new Promise(resolve => { finish = resolve })
  if (path.includes('/task-requests?')) return { requests: [r] }
  if (path.includes('/receipts')) return { phase: 'unknown', receipts: [] }
  if (path.includes('/operations/')) return { request: recorded, operation: { operationId: 'op', state: 'delivered' } }
  return { request: r }
 }
 await show(details, call, 2)
 assert.equal(calls[0][0], '/api/plugins/user-steps/task-requests?board=ops%2Fmain&task=task%20%26%20original')
 assert.equal(el().querySelector('[data-action-scope]').textContent, r.scope.markdown)
 assert.match(el().textContent, /one exact revision/); assert.match(el().textContent, /No other tasks/); assert.match(el().textContent, /Keep this task bound/)
 await React.act(async () => { for (const b of el().querySelectorAll('[data-decision-effect="approve"]')) b.click(); await flush() })
 const posts = calls.filter(([,o]) => o.method === 'POST')
 assert.equal(posts.length, 1, 'same global operation lock across drawer mounts')
 assert.equal(posts[0][0], `/api/plugins/user-steps/requests/${r.requestId}/decisions`)
 assert.deepEqual({ ...posts[0][1].body, idempotencyKey: 'key' }, { session: 'original-session', expectedRevision: 7, choiceId: 'release', revisionText: undefined, idempotencyKey: 'key' })
 await React.act(async () => { finish({ request: recorded, operation: { operationId: 'op', state: 'pending' } }); await flush() })
 assert.match(el().textContent, /Confirmed — decision delivered/)
 await show(null, call)
})

test('unknown owner fails inline without ambient read; empty result and no context draw no fabricated control', async () => {
 let calls = 0; const call = async () => { calls++; return { requests: [] } }
 await show({ ...details, ownerGatewayId: undefined }, call)
 assert.match(el().textContent, /Task decision owner unavailable/); assert.equal(calls, 0)
 assert.equal(el().querySelector('[data-decision-effect]'), null)
 await show(details, call); assert.equal(el().textContent, '')
 await show(null, call); assert.equal(el().textContent, '')
})

test('rejects foreign profile, task, board, producer identity, malformed requests, and mismatching owner readback', async () => {
 for (const mutate of [r => { r.owner.profile = 'foreign' }, r => { r.presentation.sourceRef.id = 'other' }, r => { r.presentation.sourceRef.board = 'other' }, r => { r.presentation.sourceRef.gatewayId = 'foreign' }, r => { r.revision = 0 }]) {
  const r = request(); mutate(r)
  await show(details, backend(r))
  assert.match(el().textContent, /Invalid task request owner or source/)
  assert.equal(el().querySelector('[data-decision-effect]'), null)
 }
 const r = request()
 await show(details, async path => path.includes('/task-requests?') ? { requests: [r] } : { request: { ...r, owner: { ...r.owner, gatewayId: 'wrong-producer' } } })
 assert.match(el().textContent, /Task request owner or revision changed/)
 await show(details, async () => ({}))
 assert.match(el().textContent, /Invalid task requests response/)
})

test('exact read errors are inline and retry is read-only', async () => {
 const r = request(), calls = []; let fail = true
 const call = async (path, opts) => { calls.push([path, opts]); if (fail) throw Error('403 exact backend refusal'); return backend(r)(path) }
 await show(details, call)
 assert.match(el().textContent, /403 exact backend refusal/)
 fail = false; await click('Reload actions')
 assert.ok(el().querySelector('[data-decision-effect="approve"]'))
 assert.ok(calls.every(([,o]) => !o.method || o.method === 'GET'))
})

test('task switch drops old row immediately and ignores late old read', async () => {
 const r = request(); let finish
 const call = async path => path.includes('task=second') ? { requests: [] } : new Promise(resolve => { finish = resolve })
 await show(details, backend(r)); assert.ok(el().querySelector('[data-action-request]'))
 await show(details, call)
 await show({ ...details, taskId: 'second' }, call)
 assert.equal(el().textContent, '')
 await React.act(async () => { finish({ requests: [r] }); await flush() })
 assert.equal(el().textContent, '')
})

test('timer read failure preserves locked scope with exact error; read-only recovery re-enables choices', async () => {
 const r = request(); let fail = false, reads = 0
 const call = async path => { if (path.includes('/task-requests?')) { reads++; if (fail) throw Error('503 owner temporarily unavailable') } return backend(r)(path) }
 m.queuePoll.ms = 15
 try {
  await show(details, call)
  assert.equal(el().querySelector('[data-decision-effect="approve"]').disabled, false)
  fail = true
  await React.act(async () => { await new Promise(resolve => setTimeout(resolve, 40)) })
  assert.ok(reads > 1)
  assert.match(el().textContent, /503 owner temporarily unavailable/)
  assert.equal(el().querySelector('[data-decision-effect="approve"]').disabled, true)
  fail = false
  await click('Reload actions')
  assert.equal(el().querySelector('[data-decision-effect="approve"]').disabled, false)
 } finally { await show(null, call); m.queuePoll.ms = 8000 }
})

test('change event refreshes same scope and removes vanished request; stale event handler cannot submit after owner switch', async () => {
 const r = request(); let present = true
 const call = async path => backend(present ? r : null)(path)
 await show(details, call)
 const old = el().querySelector('[data-decision-effect="approve"]')
 present = false
 await React.act(async () => { window.dispatchEvent(new window.Event('hermes:user-steps-changed')); await flush() })
 assert.equal(el().textContent, '')
 await show({ ...details, ownerProfileId: undefined }, call)
 await React.act(async () => { old.click(); await flush() })
 assert.match(el().textContent, /owner unavailable/)
})
