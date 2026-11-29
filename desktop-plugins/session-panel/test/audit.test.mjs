import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { resolve } from 'node:path'
import { homedir } from 'node:os'
import { existsSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const require = createRequire(resolve(process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`, 'package.json'))
const React = require('react'), J = require('react/jsx-runtime'), { JSDOM } = require('jsdom')
const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test' })
globalThis.window = dom.window; globalThis.document = dom.window.document; globalThis.IS_REACT_ACT_ENVIRONMENT = true
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })
let current = { connectionId: 'conn', profile: 'default', session: 'chat' }
const atom = get => ({ get })
const drafts = [], requests = []
const host = {
  state: { focusedStoredSessionId: atom(() => current.session), focusedSessionId: atom(() => current.session),
    focusedSessionOwner: atom(() => ({ connectionId: current.connectionId, profile: current.profile })), connectionId: atom(() => current.connectionId), profile: atom(() => current.profile) },
  composer: { setDraft: async (...args) => drafts.push(args), focus: () => {} },
  connections: async () => [{ id: 'foreign' }]
}
globalThis.hubHarness = { React, J, host }
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s,c,n) {
 const m = {
 'react': 'const R=globalThis.hubHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef',
 'react/jsx-runtime': 'const J=globalThis.hubHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
 '@hermes/plugin-sdk': 'export const host=globalThis.hubHarness.host,Codicon=()=>null,DisclosureCaret=()=>null,COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.()'
 }; return m[s]?{url:'data:text/javascript,'+encodeURIComponent(m[s]),shortCircuit:true}:n(s,c)
}
export async function load(u,c,n) {
 if(u.endsWith('/plugin.js')) { const fs=await import('node:fs/promises');return {format:'module',source:await fs.readFile(new URL(u),'utf8'),shortCircuit:true} }
 return n(u,c)
}`))
const m = await import('../plugin.js'), { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))
const row = (key, extra = {}) => ({ key, kind: 'card', source: 'card', id: key, title: `Card ${key}`, detail: '', details: [], actions: [], request_id: null, ...extra })
const model = (sections = {}, header = {}) => {
  const all = { needs_you: [], stuck: [], running: [], waiting: [], ready: [], done: [], ...sections }
  const counts = Object.fromEntries(Object.entries(all).map(([k, v]) => [k, v.length]))
  return { version: 1, revision: 'r'.repeat(64), header: { state: 'working', counts, pips: [], ...header }, sections: all }
}
const text = () => document.getElementById('root').textContent

test('defect 5: a session with neither open work nor history renders nothing', async () => {
  await paint(m.renderModel(model()))
  assert.equal(document.querySelector('[data-session-status]'), null)
  assert.equal(text(), '')
})

test('defect 6: Done rows do not repeat "done"', async () => {
  await paint(m.renderModel(model({ done: [row('a', { detail: 'done' }), row('b', { detail: 'Merged as abc' })] })))
  const details = [...document.querySelectorAll('[data-panel-row] [data-row-detail]')].map(e => e.textContent)
  assert.deepEqual(details, ['Merged as abc'])
})

test('defect 8: emoji glyphs are stripped from titles even from an older model', async () => {
  await paint(m.renderModel(model({ waiting: [row('a', { title: '\u26d4 Hermes bug \u2705 ok \u26a0' })] })))
  assert.equal(document.querySelector('[data-ask-title]').textContent, 'Hermes bug ok \u26a0')
})

test('defect 4: CI waits show the short phrase and an Open action that opens the URL', async () => {
  const opened = []
  const action = { kind: 'open_url', label: 'Open CI', url: 'https://github.com/o/r/actions/runs/1' }
  await paint(m.renderModel(model({ waiting: [row('a', { detail: 'waiting on CI \u00b7 PR #3881 \u00b7 2m', actions: [action] })] }), { onAction: (r, a) => opened.push(a.url) }))
  assert.match(text(), /waiting on CI \u00b7 PR #3881 \u00b7 2m/)
  assert.doesNotMatch(document.querySelector('[data-panel-row]').querySelector('[data-row-detail]').textContent, /http/)
  await React.act(async () => document.querySelector('[data-open-url]').click())
  assert.deepEqual(opened, [action.url])
  await paint(m.renderModel(model({ waiting: [row('a', { actions: [{ ...action, url: 'javascript:alert(1)' }] })] })))
  assert.equal(document.querySelector('[data-open-url]'), null) // only http(s) links get a button
})

test('waiting rows are one line: no Details disclosure, detail right of the title, the word CI is the CI link', async () => {
  const opened = []
  const ci = { kind: 'open_url', label: 'Open CI', url: 'https://github.com/o/r/actions/runs/1', inline: 'CI' }
  const parent = { kind: 'open_card', label: 'Open parent card', target: { id: 'p' } }
  const waiting = row('a', { detail: 'waiting on CI \u00b7 PR #4126 \u00b7 7m on hub', details: ['Waiting on: ci https://github.com/o/r/actions/runs/1'], actions: [ci, parent] })
  await paint(m.renderModel(model({ waiting: [waiting] }), { onAction: (r, a) => opened.push(a.label) }))
  const el = document.querySelector('[data-panel-row]')
  assert.equal(el.querySelector('details'), null, 'no Details disclosure on a line row')
  const titleLine = el.querySelector('[data-ask-title]').parentElement
  assert.equal(titleLine.querySelector('[data-row-detail]').textContent, 'waiting on CI \u00b7 PR #4126 \u00b7 7m on hub', 'detail on the title line')
  assert.match(el.querySelector('[data-ask-title]').title, /Waiting on: ci https/, 'details stay reachable on hover')
  const links = [...el.querySelectorAll('[data-open-url]')]
  assert.deepEqual(links.map(b => [b.textContent, b.hasAttribute('data-inline-link')]), [['CI', true]], 'no separate Open CI button')
  assert.ok(![...el.querySelectorAll('button')].some(b => b.textContent === 'Open CI'))
  await React.act(async () => links[0].click())
  assert.deepEqual(opened, ['Open CI'])
  assert.ok(![...el.querySelectorAll('[data-open-card]')].some(b => b.textContent === 'Open parent card'), 'the parent card opens from the row menu, not a button')
  // Older model (no `inline`): the Open CI button stays.
  await paint(m.renderModel(model({ waiting: [row('a', { ...waiting, actions: [{ ...ci, inline: undefined }] })] })))
  assert.deepEqual([...document.querySelectorAll('[data-open-url]')].map(b => b.textContent), ['Open CI'])
  // Stuck keeps its reason on its own line.
  await paint(m.renderModel(model({ stuck: [row('s', { detail: 'no progress 2h' })] })))
  assert.equal(document.querySelector('[data-ask-title]').parentElement.querySelector('[data-row-detail]'), null)
})

test('an answered ask retains its one status line while a legacy header stays unknown', async () => {
  const decision = { request_id: 'req-9', text: 'Done \u00b7 delivers when this turn ends' }
  await paint(m.renderModel(model({ waiting: [row('a', { decision })] }, { state: 'unresolved', label: 'decision recorded' })))
  assert.equal(document.querySelector('[data-decision-status]').textContent, decision.text)
  assert.equal(document.querySelector('[data-session-status]').textContent, 'unknown')
  assert.equal(document.querySelector('[data-panel-status-stripe]').getAttribute('data-panel-status-stripe'), 'attention')
  assert.doesNotMatch(text(), /unresolved|Delivering|Recorded choice|Check status|Retry/)
})

test('a canonical answered-ask header preserves the backend label and row status line', async () => {
  const decision = { request_id: 'req-canonical', text: 'Done \u00b7 delivers when this turn ends' }
  const status = { status_version: 1, kind: 'waiting', revision: 7, generation: 3,
    identity: { gateway: 'gateway', profile: 'default', session_id: 'session', owner_epoch: 'epoch' },
    coverage: { state: 'complete', reasons: [] }, presentation: { stripe: 'waiting', reason_codes: ['test_waiting'] } }
  await paint(m.renderModel(model({ waiting: [row('a', { decision })] }, { state: 'waiting', label: 'decision recorded', status })))
  assert.equal(document.querySelector('[data-decision-status]').textContent, decision.text)
  assert.equal(document.querySelector('[data-session-status]').textContent, 'decision recorded')
  assert.equal(document.querySelector('[data-panel-status-stripe]').getAttribute('data-panel-status-stripe'), 'waiting')
  assert.doesNotMatch(text(), /unresolved|Delivering|Recorded choice|Check status|Retry/)
})

test('CI waits paint light blue; hub-deploy waits paint purple: row box, waiting pip and header dot (David 2026-11-24)', async () => {
  const status = reason => ({ status_version: 1, kind: 'waiting', revision: 7, generation: 3,
    identity: { gateway: 'gateway', profile: 'default', session_id: 'session', owner_epoch: 'epoch' },
    coverage: { state: 'complete', reasons: [] }, presentation: { stripe: 'waiting', reason_codes: reason } })
  const blue = /rgb\(56, 189, 248\)|#38bdf8/i
  const purple = /rgb\(163, 113, 247\)|#a371f7/i
  const pips = [{ section: 'waiting', count: 1, label: 'waiting' }]
  await paint(m.renderModel(model({ waiting: [row('c', { wait_kind: 'ci', detail: 'waiting on ci' })] },
    { state: 'waiting', status: status(['linked_work_open']), wait_kind: 'ci', pips: [{ ...pips[0], wait_kind: 'ci' }] })))
  assert.match(document.querySelector('[data-row-pip]').style.border, blue)
  assert.equal(document.querySelector('[data-model-pip="waiting"] [data-card-colour]').dataset.cardColour, 'blue')
  assert.match(document.querySelector('[data-model-pip="waiting"] [data-card-colour]').style.border, blue)
  assert.match(document.querySelector('[data-panel-status-stripe]').style.background, blue)
  await paint(m.renderModel(model({ waiting: [row('a', { wait_kind: 'deploy', detail: 'waiting on deploy' })] },
    { state: 'waiting', status: status(['linked_work_open']), wait_kind: 'deploy', pips: [{ ...pips[0], wait_kind: 'deploy' }] })))
  assert.match(document.querySelector('[data-row-pip]').style.border, purple)
  assert.equal(document.querySelector('[data-row-pip]').dataset.waitKind, 'deploy')
  assert.equal(document.querySelector('[data-model-pip="waiting"] [data-card-colour]').dataset.cardColour, 'violet')
  assert.match(document.querySelector('[data-panel-status-stripe]').style.background, purple)
  // An ordinary park keeps the amber outline and the grey header dot.
  await paint(m.renderModel(model({ waiting: [row('b', { detail: 'waiting on parent card' })] },
    { state: 'waiting', status: status(['linked_work_open']), pips })))
  assert.doesNotMatch(document.querySelector('[data-row-pip]').style.border, blue)
  assert.equal(document.querySelector('[data-model-pip="waiting"] [data-card-colour]').dataset.cardColour, 'amber')
  assert.doesNotMatch(document.querySelector('[data-panel-status-stripe]').style.background, blue)
  assert.doesNotMatch(document.querySelector('[data-row-pip]').style.border, purple)
})

test('defect 1: showsDecision tells the decision queue the panel already carries the answered ask', async () => {
  assert.equal(typeof m.showsDecision, 'function')
  assert.equal(m.showsDecision('nope'), false)
})

// Structural renderer checks above remain dependency-only. Actual cache custody,
// registration and mounted dispatch run with the shared SDK in a separate process.
const selectedCore = process.env.HERMES_CORE_SOURCE
const core = selectedCore || fileURLToPath(new URL('../../../../core', import.meta.url))
const coreAvailable = existsSync(resolve(core, 'apps/desktop/node_modules/react'))
if (selectedCore && !coreAvailable) throw new Error('Explicit HERMES_CORE_SOURCE lacks Desktop dependencies')
test('canonical audit boundary: cached decisions, registered URL dispatch and older receipt beside a live ask',
  { skip: !coreAvailable && 'shared core Desktop dependencies unavailable' }, () => {
    const env = { ...process.env, HERMES_CORE_SOURCE: core }; delete env.NODE_TEST_CONTEXT
    const result = spawnSync(process.execPath, ['--test', '--test-reporter=tap', fileURLToPath(new URL('./fixtures/audit-canonical.mjs', import.meta.url))],
      { encoding: 'utf8', env, timeout: 120000 })
    assert.equal(result.error, undefined)
    assert.equal(result.status, 0, result.stdout + '\n' + result.stderr)
    assert.match(result.stdout, /# tests 3/)
    assert.match(result.stdout, /# fail 0/)
    process.stdout.write(result.stdout)
  })

test.after(async () => { await React.act(async () => root.unmount()); dom.window.close() })

test('collapse: the caret minimizes to the header line and a new ask reopens it', async () => {
  const toggles = []
  const mdl = model({ waiting: [row('w')], needs_you: [row('a1', { options: [] })] })
  await paint(m.renderModel(mdl, { collapsed: false, onToggle: () => toggles.push(1) }))
  const btn = document.querySelector('[data-panel-toggle]')
  assert.equal(btn.getAttribute('aria-expanded'), 'true')
  assert.ok(text().includes('Card w'))
  await React.act(async () => btn.click())
  assert.equal(toggles.length, 1)
  await paint(m.renderModel(mdl, { collapsed: true, onToggle: () => {} }))
  assert.equal(document.querySelector('[data-panel-toggle]').getAttribute('aria-expanded'), 'false')
  assert.ok(!text().includes('Card w') && !text().includes('Card a1'), 'collapsed shows rows')
  assert.ok(text().includes('This session'))
  // Persistence: collapsed while the same asks remain; a new ask reopens.
  m.writeCollapsed('scope', m.attentionKeys(mdl))
  assert.equal(m.isCollapsed(mdl, m.readCollapsed('scope')), true)
  const more = model({ waiting: [row('w')], needs_you: [row('a1', { options: [] }), row('a2', { options: [] })] })
  assert.equal(m.isCollapsed(more, m.readCollapsed('scope')), false)
  m.writeCollapsed('scope', null)
  assert.equal(m.readCollapsed('scope'), null)
})
