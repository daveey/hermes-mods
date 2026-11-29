import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { resolve } from 'node:path'
import { homedir } from 'node:os'
import { readFileSync, existsSync } from 'node:fs'
import { execFileSync, spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const selectedCore = process.env.HERMES_CORE_SOURCE
const core = selectedCore || fileURLToPath(new URL('../../../../core', import.meta.url))
const coreAvailable = existsSync(resolve(core, 'apps/desktop/node_modules/react'))
if (selectedCore && !coreAvailable) throw new Error('Explicit HERMES_CORE_SOURCE lacks Desktop dependencies')
const require = createRequire(resolve(process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`, 'package.json'))
const React = require('react'), J = require('react/jsx-runtime'), { JSDOM } = require('jsdom')
const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test', pretendToBeVisual: true })
globalThis.window = dom.window; globalThis.document = dom.window.document; globalThis.IS_REACT_ACT_ENVIRONMENT = true
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })
let current = { connectionId: 'conn', profile: 'default', session: 'chat' }
const atom = get => ({ get })
const drafts = [], requests = []
const host = {
  state: { focusedStoredSessionId: atom(() => current.session), focusedSessionId: atom(() => current.session),
    focusedSessionOwner: atom(() => ({ connectionId: current.connectionId, profile: current.profile })), connectionId: atom(() => current.connectionId), profile: atom(() => current.profile) },
  composer: { setDraft: async (...args) => drafts.push(args), focus: () => {} },
  request: async method => method === 'process.list' ? { processes: [{ session_id: 'p', command: 'ownership regression', status: 'running' }] } : { subagents: [] },
  connections: async () => [{ id: 'foreign' }]
}
globalThis.hubHarness = { React, J, host }
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s,c,n) {
 const m = {
 'react': 'const R=globalThis.hubHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef',
 'react/jsx-runtime': 'const J=globalThis.hubHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
 '@hermes/plugin-sdk': 'const H=globalThis.hubHarness,R=H.React,F=p=>R.createElement(R.Fragment,null,p.children);export const connectionForHubGateway=g=>H.connectionForHubGateway?.(g),Dialog=F,DialogContent=p=>R.createElement("div",{"data-process-view":p["data-process-view"]},p.children),DialogHeader=F,DialogTitle=p=>R.createElement("h2",null,p.children),DialogDescription=p=>R.createElement("p",null,p.children),host=H.host,Codicon=()=>null,DisclosureCaret=()=>null,COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.(),ContextMenu=F,ContextMenuTrigger=F,ContextMenuContent=p=>H.menus?R.createElement("div",{"data-row-menu":p["data-row-menu"]},p.children):null,ContextMenuItem=p=>R.createElement("button",{type:"button","data-row-menu-item":p["data-row-menu-item"],disabled:p.disabled,onClick:p.onSelect},p.children)'
 }; return m[s]?{url:'data:text/javascript,'+encodeURIComponent(m[s]),shortCircuit:true}:n(s,c)
}
export async function load(u,c,n) {
 if(u.endsWith('/plugin.js')) { const fs=await import('node:fs/promises');return {format:'module',source:await fs.readFile(new URL(u),'utf8'),shortCircuit:true} }
 return n(u,c)
}`))
const m = await import('../plugin.js'), { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))
// Structural renderer goldens are intentionally core-optional. Canonical custody,
// source expiry, recovery and exact action binding run in an isolated real SDK harness below.
// Migration ownership: registration/peek/retry/heartbeat/cache mutations no longer
// exist in this consumer; shared cache pushes, retirement and exact focus replace
// them. Source expiry is a real SessionStateStore timer publication, never an
// expireNativeWaits/expireDiagnostics JS substitute. REST decision-refresh and
// client-timing endpoints are retired; request-bound shared resolving, refused
// receipt rollback, pending (not delivered) history, same-key recovery, crossing
// revisions and foreign owner/profile/request/revision/choice controls remain.
// Raw task/withModelDisplay assertions move to published sections/cards consumed
// by the shared SDK; formatter parity remains a core-free structural assertion.
const publicCases = JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || 'python3', [fileURLToPath(new URL('./hub-model-fixtures.py', import.meta.url))], { encoding: 'utf8' }))
const privateCases = process.env.HERMES_PANEL_GOLDENS ? JSON.parse(readFileSync(process.env.HERMES_PANEL_GOLDENS, 'utf8')) : {}
for (const [name, lead] of [['clock_reason', /waiting on Event watch on service owners/], ['clock_unreasoned', /reason unavailable/]]) {
  test(`clock wait ${name} paints the prerequisite before the timer`, async () => {
    const { model, now } = publicCases[name]
    await paint(m.renderModel(model, { now }))
    const detailNode = document.querySelector('[data-row-detail]')
    const detail = detailNode.hasAttribute('data-blocker-line') ? detailNode.closest('[data-panel-row]').title : detailNode.textContent
    assert.match(detail, lead)
    assert.match(detail, /left \(until 2027-01-15 00:01 PST\)/)
    assert.match(document.querySelector('[data-ask-title]').title, /Next actor: unknown \(the park recorded none\)/)
    assert.doesNotMatch(document.querySelector('[data-ask-title]').title, /Next actor: the clock/, 'an older-core label names no actor')
    assert.match(document.querySelector('[data-ask-title]').title, /Next check: the clock at 2027-01-15 00:01 PST/)
    assert.ok(detail.search(lead) < detail.search(/left \(until/), 'prerequisite precedes the next-check time')
  })
}
test('probe watch renders named actors and a complete separate backstop', async () => {
  const { model, now } = publicCases.clock_probe
  await paint(m.renderModel(model, { now }))
  const detailNode = document.querySelector('[data-row-detail]')
    const detail = detailNode.hasAttribute('data-blocker-line') ? detailNode.closest('[data-panel-row]').title : detailNode.textContent
  assert.match(detail, /waiting on Service rollout/)
  assert.match(detail, /watching 2 cards/)
  assert.match(detail, /left \(backstop 2027-01-15 00:01 PST\)/)
  assert.match(detail, /long-worker.example.com/)
  const hover = document.querySelector('[data-ask-title]').title
  assert.match(hover, /Next actor: cards t_0000000000000001, t_0000000000000002 \(event watch\)/)
  assert.match(hover, /Next check: clock backstop at 2027-01-15 00:01 PST/)
  assert.doesNotMatch(hover, /Next actor: the clock/)
})
test('aged parked board data keeps its status and age in the panel and task chip', async () => {
  const { model, now } = publicCases.aged_parked
  const row = model.sections.waiting[0]
  await paint(m.renderModel(model, { now }))
  const detailNode = document.querySelector('[data-row-detail]')
    const detail = detailNode.hasAttribute('data-blocker-line') ? detailNode.closest('[data-panel-row]').title : detailNode.textContent
  assert.match(detail, /waiting on CI/)
  assert.match(detail, /as of .*panel data 2m old/)
  assert.doesNotMatch(detail, /status unknown/)
  assert.equal(row.evidence_state, 'unknown')
  // e44ba1cb: a delivery wait keeps its wait_kind up to HISTORICAL_DELIVERY_S (360 s); this data is 2m old
  assert.equal(row.wait_kind, 'ci')
})

const cases = { ...publicCases, ...privateCases }

for (const variant of ['settled','backfill','stale']) test(`retained disposition real adapter paints settled non-success ${variant}`, {skip:!cases[`retained_${variant}`]}, async()=>{
 const {model,now}=cases[`retained_${variant}`]
 const before=JSON.stringify(model)
 await paint(m.renderModel(model,{now}))
 const node=document.querySelector('[data-row-detail]')
 const text=node.hasAttribute('data-blocker-line')?node.closest('[data-panel-row]').title.split('\n').slice(1).join('\n'):node.textContent
 assert.ok(text.startsWith('stopped · incomplete · evidence retained · no action needed'),text)
 assert.doesNotMatch(text,/owner has not decided|waiting on|reviewer escalated/)
 assert.equal(model.sections.done.length,0)
 if(variant==='stale') {
  assert.match(text,/last recorded disposition; current status unknown/)
  assert.equal(model.sections.waiting[0].evidence_state,'unknown')
  assert.equal(model.sections.waiting[0].wait_kind || null,null)
 }
 assert.equal(JSON.stringify(model),before)
})
for(const age of [599,601]) test(`real CoreReaders -> reducer -> panel: shared-blocker group triage age ${age}`,{skip:!cases[`composed_triage_group_${age}`]},async()=>{
 const {model,now}=cases[`composed_triage_group_${age}`]
 const group=model.groups.find(g=>g.kind==='blocker'&&g.status==='triage'),red=age>600
 assert.ok(group,'triage parent is an uncounted shared-blocker group')
 assert.equal(group.attention==='triage_overdue',red)
 assert.equal(model.header.attention==='triage_overdue',red)
 await paint(m.renderModel(model,{now}))
 const box=document.querySelector(`[data-tree-node="${group.key}"] [data-row-pip]`)
 assert.equal(window.getComputedStyle(box).backgroundColor==='rgb(248, 81, 73)',red)
 assert.equal(document.querySelector('[data-session-status]').style.color==='var(--color-red-500)',red)
 assert.doesNotMatch(document.body.textContent,/Needs you|Needs your decision/)
})

for (const variant of ['pending', 'newer', 'human', 'missing']) {
 test(`retained disposition does not hide ${variant}`, { skip: !cases[`retained_${variant}`] }, async () => {
  const { model, now } = cases[`retained_${variant}`]
  await paint(m.renderModel(model, { now }))
  const rows = Object.values(model.sections).flat()
  assert.ok(rows.every(row => !row.retained_disposition))
  if (variant === 'pending') assert.match(document.querySelector('[data-row-detail]').textContent, /owner has not decided/)
  if (variant === 'human') assert.equal(model.sections.needs_you.length, 1)
 })
}

test('overdue triage card renders Release / Archive / Keep parked in Stuck with a clickable card id', async () => {
  const { model, now } = publicCases.overdue_triage_card
  assert.equal(model.sections.needs_you.length, 0)
  const opened = [], chosen = []
  await paint(m.renderModel(model, { now,
    onChoose: (row, option) => chosen.push([row.request_id, row.request_revision, option.choice_id]),
    onAction: (row, action) => opened.push([row.id, action.kind]) }))
  assert.equal(model.sections.stuck[0].kind, 'overdue')
  const card = document.querySelector('[data-ask-row]')
  assert.ok(card, 'overdue attention renders an actionable card, not a plain row')
  assert.equal(window.getComputedStyle(card).borderLeftColor, 'rgb(248, 81, 73)')
  assert.equal(document.querySelector('[data-ask-kind]').textContent, 'Parked too long · decide')
  const buttons = [...document.querySelectorAll('[data-choice-letter]')]
  assert.deepEqual(buttons.map(b => b.getAttribute('data-choice-letter')), ['A', 'B', 'C'])
  for (const button of buttons) {
    assert.equal(button.disabled, false)
    await React.act(async () => button.click())
  }
  const row = model.sections.stuck[0]
  assert.deepEqual(chosen, ['card-0', 'card-1', 'card-2'].map(id => [row.request_id, row.request_revision, id]))
  assert.match(document.body.textContent, /Release/)
  assert.match(document.body.textContent, /Keep parked/)
  const link = document.querySelector('[data-card-link]')
  assert.equal(link.textContent, 't_abc123')
  await React.act(async () => link.click())
  assert.deepEqual(opened, [['t_abc123', 'open_card']])
})

for (const age of [599, 600, 601, 6 * 86400]) {
 test(`real CoreReaders -> reducer -> panel/chip: triage age ${age}`, { skip: !cases[`composed_triage_${age}`] }, async () => {
  const { model, now } = cases[`composed_triage_${age}`]
  const red = age > 600
  assert.equal(model.sections.needs_you.length, 0)
  await paint(m.renderModel(model, { now }))
  const row = model.sections[red ? 'stuck' : 'waiting'][0]
  const pip = document.querySelector(`[data-row-pip="${red ? 'stuck' : 'waiting'}"]`)
  assert.ok(pip)
  if (red) {
   assert.equal(window.getComputedStyle(pip).backgroundColor, 'rgb(248, 81, 73)')
   assert.equal(document.querySelector('[data-session-status]').style.color, 'var(--color-red-500)')
   assert.match(document.querySelector('[data-row-detail]').textContent, /overdue triage/)
   assert.equal(model.header.counts.stuck, 1)
  } else {
   assert.notEqual(window.getComputedStyle(pip).backgroundColor, 'rgb(248, 81, 73)')
   assert.equal(model.header.counts.stuck, 0)
  }
  assert.equal(model.header.status.presentation.stripe, 'waiting', 'stored canonical status remains truthful; backend attention wins')
  assert.equal(document.querySelectorAll('[data-choice-id]').length, 0)
 })
}
for (const age of [600, 601, 6 * 86400]) {
 test(`real CoreReaders -> reducer -> panel: stopped retained scope triage age ${age}`, { skip: !cases[`composed_triage_retained_${age}`] }, async () => {
  const { model, now } = cases[`composed_triage_retained_${age}`]
  const red = age > 600
  assert.equal(model.sections.needs_you.length, 0, 'age never invents a human ask')
  assert.equal(model.sections.running.length, 0, 'a stopped scope is never shown executing')
  await paint(m.renderModel(model, { now }))
  const row = model.sections[red ? 'stuck' : 'waiting'][0]
  assert.equal(row.attention === 'triage_overdue', red)
  assert.equal(model.header.attention === 'triage_overdue', red)
  assert.equal(model.header.counts.stuck, red ? 1 : 0)
  const pip = document.querySelector(`[data-row-pip="${red ? 'stuck' : 'waiting'}"]`)
  assert.equal(window.getComputedStyle(pip).backgroundColor === 'rgb(248, 81, 73)', red)
  assert.equal(document.querySelector('[data-session-status]').style.color === 'var(--color-red-500)', red)
  if (red) assert.match(document.querySelector('[data-row-detail]').textContent, /overdue triage/)
  assert.equal(document.querySelectorAll('[data-choice-id]').length, 0)
  assert.ok(row.actions.every(a => a.kind !== 'decide'))
 })
}
for (const name of ['agent_held_local', 'agent_held_replica', 'agent_held_spend', 'agent_held_human']) {
 test(`real reducer ${name}: overdue triage is red without inventing a human actor`, async () => {
  const { model, now } = cases[name]
  await paint(m.renderModel(model, { now }))
  const human = name === 'agent_held_human'
  // The shared >600 s policy lives in core; without it the reducer cannot age, but actor wording still holds.
  const aged = !!publicCases.composed_triage_601
  if (human) {
   assert.equal(model.sections.needs_you.length, 1)
   assert.equal(model.sections.waiting.length, 0)
   assert.equal(window.getComputedStyle(document.querySelector('[data-ask-row]')).borderLeftColor, 'rgb(248, 81, 73)')
  } else {
   assert.equal(model.sections.needs_you.length, 0)
   if (aged) {
    const pip = document.querySelector('[data-row-pip="stuck"]')
    assert.equal(window.getComputedStyle(pip).backgroundColor, 'rgb(248, 81, 73)')
    assert.equal(m.pipCategory(model.header.pips.find(p => p.section === 'stuck')), 'red')
   } else {
    const pip = document.querySelector('[data-row-pip="waiting"]')
    assert.equal(window.getComputedStyle(pip).borderTopColor, 'rgb(59, 130, 246)')
   }
   const detail = document.querySelector('[data-row-detail]')
   assert.ok((detail.hasAttribute('data-blocker-line') ? detail.closest('[data-panel-row]').title : detail.textContent).includes("waiting on this chat's agent to decide: "))
   // Elapsed triage age needs core's lifecycle-entry derivation; without it the age is unknown, never fabricated.
   if (aged) assert.ok(detail.textContent.includes('in triage · 5h 20m'))
   else assert.doesNotMatch(detail.textContent, /in triage · \d/)
   assert.equal(detail.hasAttribute('data-blocker-line') ? detail.style.flexWrap : detail.style.whiteSpace, detail.hasAttribute('data-blocker-line') ? 'wrap' : 'normal')
   if (!detail.hasAttribute('data-blocker-line')) assert.equal(detail.style.overflowWrap, 'anywhere')
   if (!detail.hasAttribute('data-blocker-line')) assert.equal(detail.style.overflow, 'visible')
   if (!detail.hasAttribute('data-blocker-line')) assert.equal(detail.style.flexBasis, '100%')
   await paint(m.renderModel(model, { now: now + 120 }))
   if (aged) assert.ok(document.querySelector('[data-row-detail]').textContent.includes('in triage · 5h 22m'))
   assert.equal(document.querySelectorAll('[data-choice-id]').length, 0)
  }
 })
}
for (const state of ['dismissed', 'answered', 'withdrawn', 'open']) {
 test(`shared human group canonical ${state} controls red attention`, async () => {
  const { model, now } = cases['shared_human_' + state]
  const before = JSON.stringify(model)
  await paint(m.renderModel(model, { now }))
  assert.equal(document.querySelectorAll('[data-panel-row]').length, Object.values(model.sections).flat().length + model.groups.length)
  assert.equal(JSON.stringify(model), before)
  const group = model.groups[0]
  const node = [...document.querySelectorAll('[data-panel-row]')].find(n => n.dataset.panelRow === group.key)
  assert.ok(node)
  const pip = node.querySelector('[data-row-pip]')
  const style = window.getComputedStyle(pip)
  assert.equal(state === 'open' ? style.backgroundColor : style.borderTopColor, state === 'open' ? 'rgb(248, 81, 73)' : 'rgb(59, 130, 246)')
  if (state !== 'open') {
   assert.equal(document.querySelectorAll('[data-choice-id], [data-choice-letter]').length, 0)
   assert.ok(node.title.includes(`request ${state}`))
   assert.ok(node.title.includes("waiting on this chat's agent"))
  } else {
   assert.ok(document.querySelectorAll('[data-choice-letter]').length > 0)
   assert.ok(node.textContent.includes('waiting on you to answer the current request'))
  }
 })
}
const tasksEta = await import('../../session-tasks/plugin.js')
test('ETA formatter matches both standalone plugins', () => {
 for (const [seconds, text] of [[30, '30s'], [720, '12m'], [12240, '3.4h'], [50400, '14h'], [172800, '2d'], [129600, '1.5d']]) {
  assert.equal(m.formatWaitDuration(seconds), text)
  assert.equal(tasksEta.formatWaitDuration(seconds), text)
 }
})
for (const kind of ['ci', 'deploy', 'clock']) for (const state of ['normal', 'over', 'unknown']) {
 test(`real reducer ETA ${kind}/${state} keeps its coloured pip, ticks and preserves opening`, async () => {
  const { model, now } = structuredClone(cases[`eta_${kind}_${state}`])
  // Legacy ETA compatibility: new producers use the structured blocker line.
  for (const row of model.sections.waiting) delete row.blocker
  const row = model.sections.waiting[0]
  const actions = []
  await paint(m.renderModel(model, { now, onAction: (...args) => actions.push(args) }))
  const article = document.querySelector('[data-line-row]')
  const pip = article.querySelector('[data-row-pip="waiting"]')
  assert.ok(pip, 'a delivery wait with an ETA still draws its state box')
  assert.equal(pip.dataset.waitKind, kind)
  assert.equal(window.getComputedStyle(pip).borderTopColor, kind === 'deploy' ? 'rgb(163, 113, 247)' : 'rgb(56, 189, 248)')
  const eta = article.querySelector('[data-wait-eta]')
  assert.equal(eta.dataset.waitEta, kind)
  assert.ok(eta.title.includes('fixture history'))
  assert.equal(eta.querySelector('[data-eta-left]').textContent, {normal:'13m',over:'+16m',unknown:'—'}[state])
  if (state === 'over') assert.equal(eta.querySelector('[data-eta-left]').style.color, 'rgb(240, 136, 62)')
  if (state === 'unknown') assert.ok(eta.textContent.includes('/ ?'))
  const etaColor = state === 'over' ? 'rgb(240, 136, 62)' : kind === 'deploy' ? 'rgb(163, 113, 247)' : 'rgb(56, 189, 248)'
  assert.equal(eta.querySelector('[data-eta-left]').style.color, etaColor)
  eta.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true }))
  assert.equal(actions[0][1].target.id, row.id)
  await paint(m.renderModel(model, { now: now + 60 }))
  if (state === 'normal') assert.equal(document.querySelector('[data-eta-left]').textContent, '12m')
  // An unread watch (core external_unknown: missed poll, job unread) keeps the producer's colour on the chip.
 })
}
test('an unread hub-deploy watch (external_unknown) paints purple on the panel row, header, chip and card row', async () => {
  const { model, now, wait } = cases.eta_deploy_unread
  const row = model.sections.waiting[0]
  assert.equal(row.wait_kind, 'deploy')
  assert.equal(model.header.wait_kind, 'deploy')
  await paint(m.renderModel(model, { now }))
  const pip = document.querySelector('[data-row-pip="waiting"]')
  assert.equal(pip.dataset.waitKind, 'deploy')
  assert.equal(window.getComputedStyle(pip).borderTopColor, 'rgb(163, 113, 247)')
  assert.equal(document.querySelector('[data-model-pip="waiting"] [data-card-colour]').dataset.cardColour, 'violet')
  assert.ok(document.querySelector('[data-line-row]').title.includes('waiting on hub deploy'))
})
test('ordinary waits and stale/blocked chip controls keep pips', async () => {
 const model = structuredClone(cases.eta_ci_normal.model)
 delete model.sections.waiting[0].wait_kind
 await paint(m.renderModel(model))
 assert.ok(document.querySelector('[data-row-pip]'))
 assert.ok(document.querySelector('[data-wait-eta]') === null)
})
const producerCases = JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || 'python3', [fileURLToPath(new URL('./status-producer-fixtures.py', import.meta.url))], { encoding: 'utf8' }))
test('real core status producer available for composed acceptance', { skip: !process.env.HERMES_CORE_SOURCE }, () => {
 assert.equal(Object.keys(producerCases).length, 12)
})
for (const [name, { model, now, status }] of Object.entries(producerCases)) {
 test(`real refresh_outcome through panel and mounted DOM: ${name}`, async () => {
  await paint(m.renderModel(model, { now }))
  assert.equal(model.header.source, 'canonical')
  assert.deepEqual(model.header.status, status)
  const active = name === 'active_local_turn', recovered = name === 'recovered_running', done = name === 'recovered_done', human = name === 'known_human'
  const header = document.querySelector('[data-session-status]')
  if (done) assert.equal(header, null, 'confirmed zero unfinished work hides the panel')
  else assert.equal(header.textContent, model.header.label || model.header.state)
  assert.equal(status.kind, human ? 'decision' : done ? 'done' : active || recovered ? 'running' : ['LinksUnavailable', 'TimeoutError', 'expired_lease'].includes(name) ? 'unresolved' : 'waiting')
  if (human) assert.ok(document.querySelector('[data-choice-letter]'), 'known current human request retains choices')
  if (!active && !recovered && !done && !human) {
   assert.equal(status.coverage.state, 'unknown')
   assert.ok(!['done', 'waiting', 'attention'].includes(status.presentation.stripe))
   assert.equal(model.sections.running.length, 0)
   assert.equal(model.sections.waiting[0].evidence_state, 'unknown')
   assert.equal(model.sections.needs_you.length, 0)
   assert.equal(document.querySelectorAll('[data-choice-letter]').length, 0)
   assert.ok(!document.querySelector('[data-session-status]').textContent.includes('interrupted'))
  }
  if (active) assert.ok(document.querySelector('[data-session-status]').textContent.includes('chat active · task execution shown below'))
  if (recovered || done) assert.equal(status.coverage.state, 'complete')
 })
}
const partialCases = JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || 'python3', [fileURLToPath(new URL('./partial-projection-fixtures.py', import.meta.url))], { encoding: 'utf8' }))
for (const kind of ['ci', 'deploy', 'clock']) {
 test(`held canonical ${kind} stays producer ${kind === 'deploy' ? 'purple' : 'light-blue'}`, async () => {
   const { model, now } = cases['producer_' + kind]
   await paint(m.renderModel(model, { now }))
   assert.equal(window.getComputedStyle(document.querySelector('[data-row-pip]')).borderTopColor,
    kind === 'deploy' ? 'rgb(163, 113, 247)' : 'rgb(56, 189, 248)')
  assert.ok(!document.querySelector('[data-row-detail]').textContent.includes('agent to decide'))
 })
}
for (const [name, expected] of [['source_unavailable', "status unknown · couldn't read linked cards"],
 ['own_turn_unknown_remote', 'chat active · task execution shown below'], ['genuine_interruption', 'interrupted']]) {
 test(`shared status evidence ${name}: canonical reason reaches the actual header and unknown row`, async () => {
  const { model, now } = cases[name]
  await paint(m.renderModel(model, { now }))
  assert.equal(model.header.label, expected)
  assert.equal(document.querySelector('[data-session-status]').textContent, expected)
  assert.equal(document.querySelectorAll('[data-panel-row]').length, 1)
  assert.equal(model.sections.running.length, 0)
  assert.equal(model.sections.waiting[0].evidence_state, 'unknown')
  assert.ok([...document.querySelectorAll('[data-panel-row]')].some(row => row.title.includes('waiting for status from remote')))
  assert.equal(document.querySelectorAll('[data-choice-id]').length, 0)
 })
}
for (const [name, { model, now, status }] of Object.entries(partialCases)) {
 test(`real partial projector ${name}: unknown coverage never becomes empty or consent`, async () => {
  assert.equal(model.header.state, 'unknown')
  assert.equal(model.sections.needs_you.length, 0)
  assert.ok(model.diagnostics.length > 0)
  await paint(m.renderModel(model, { now }))
  const rows = [...document.querySelectorAll('[data-panel-row]')]
  assert.equal(rows.length, status ? 1 : 0)
  if (status) {
   assert.ok(document.body.textContent.includes('Known partial work'))
   const view = model.sections.waiting[0]
   const action = view.actions.find(a => a.kind === 'open_card')
   assert.deepEqual(action.target, { id: 't_aaaaaa1', gateway: 'gateway', profile: 'default', board: 'default' })
  }
  assert.equal(document.querySelectorAll('[data-choice-id]').length, 0)
 })
}
for (const name of ['tree_direct', 'tree_multihop', 'tree_cross_section', 'tree_group', 'tree_single', 'tree_cycle', 'tree_depth']) {
 test(`real reducer ${name}: outline order, guides and exactly-once rows`, async () => {
  const { model, now } = cases[name]
  const entries = Object.values(model.sections).flat()
  const all = [...entries, ...model.groups]
  await paint(m.renderModel(model, { now }))
  const drawn = [...document.querySelectorAll('[data-panel-row]')].map(n => n.dataset.panelRow)
  assert.equal(drawn.length, all.length)
  assert.equal(new Set(drawn).size, all.length)
  for (const row of all) {
   const node = [...document.querySelectorAll('[data-tree-node]')].find(n => n.dataset.treeNode === row.key)
   assert.ok(node)
   const article = [...document.querySelectorAll('[data-panel-row]')].find(n => n.dataset.panelRow === row.key)
   assert.equal(article.querySelector('[data-ask-title]').textContent, row.title)
   const expectedDetail = row.parent ? row.nested_detail ?? row.detail : row.detail
   if (expectedDetail) assert.ok((article.hasAttribute('data-waiting-row') ? article.title : article.textContent).includes(expectedDetail))
   assert.equal(Number(node.dataset.treeDepth), row.depth)
   if (row.parent) {
    assert.equal(node.parentElement.dataset.treeGuide, '')
    assert.equal(node.parentElement.style.paddingLeft, '15px')
    const guideStyle = window.getComputedStyle(node.parentElement)
    assert.equal(guideStyle.borderLeftWidth, '1px', 'mounted guide must have visible width, not only a data attribute')
    assert.equal(guideStyle.borderLeftStyle, 'solid')
    assert.equal(node.parentElement.parentElement.dataset.treeNode, row.parent)
    assert.ok(drawn.indexOf(row.parent) < drawn.indexOf(row.key))
   }
  }
  assert.equal(document.querySelectorAll('[data-tree-guide]').length, new Set(entries.map(r => r.parent).filter(Boolean)).size)
  if (name === 'tree_group') {
   assert.equal(document.querySelectorAll('[data-open-own-card]').length, 4)
   assert.equal(document.querySelector('[data-model-count="waiting"]').textContent, '3')
   for (const n of document.querySelectorAll('[data-row-detail]')) assert.ok(!n.textContent.includes('waiting on:'))
  }
  if (name === 'tree_cross_section') {
   assert.equal(document.querySelector('[data-model-section="running"] [data-tree-depth="1"] [data-row-pip]').dataset.rowPip, 'waiting')
  }
  await paint(m.renderModel(model, { now, collapsed: true }))
  assert.equal(document.querySelectorAll('[data-panel-row]').length, 0)
 })
}

test('old flat models render without parent fields', async () => {
 const model = structuredClone(cases.tree_direct.model)
 delete model.groups
 for (const row of Object.values(model.sections).flat()) { delete row.parent; delete row.depth; delete row.nested_detail; delete row.blocker }
 await paint(m.renderModel(model))
 assert.equal(document.querySelectorAll('[data-panel-row]').length, 2)
 assert.equal(document.querySelectorAll('[data-tree-guide]').length, 0)
 assert.ok(document.body.textContent.includes('waiting on:'))
})

test('absolute timestamps render 38m and started 38 min ago at the local clock', async () => {
 const { model, now } = cases.relative_clock
 const before = JSON.stringify(model)
 await paint(m.renderModel(model, { now: now + 120 }))
 assert.equal(document.querySelector('[data-run-meta]')?.textContent, 'worker · example-model · 38m')
 // Line rows carry details[] on hover (title tooltip), not in a Details disclosure.
 assert.ok(document.querySelector('[data-line-row] [data-ask-title]').title.includes('started 38 min ago · last event tool 3 min ago'))
 await paint(m.renderModel(model, { now: now + 180 }))
 assert.equal(document.querySelector('[data-run-meta]')?.textContent, 'worker · example-model · 39m')
 assert.equal(JSON.stringify(model), before, 'local repaint never changes the cached wire model')
})

test('running elapsed text is allowed to wrap instead of overflowing the panel', async () => {
 const {model,now}=cases.elapsed_layout
 await paint(m.renderModel(model,{now}))
 const detail=document.querySelector('[data-run-meta]')
 assert.match(detail.textContent,/ · 7m$/)
 assert.equal(detail.style.whiteSpace,'normal')
 assert.equal(detail.style.maxWidth,'100%')
 assert.equal(detail.style.overflowWrap,'anywhere')
 assert.equal(detail.parentElement.style.flexWrap,'wrap')
})


test('clock text boundaries, invalid values and legacy strings stay presentation-only', () => {
 const now = 1800000000
 assert.equal(m.formatClockText([{timestamp: now - 59, format: 'ago'}], now), 'just now')
 assert.equal(m.formatClockText([{timestamp: now - 3600, format: 'elapsed'}], now), '1h')
 assert.equal(m.formatClockText([{timestamp: now + 120, format: 'remaining'}], now), '2m')
 assert.equal(m.formatClockText([{timestamp: 'bad', format: 'ago'}], now), '')
 assert.equal(m.clockRow({detail: 'legacy'}, now).detail, 'legacy')
})
test('panel status pip consumes the published stripe and revision, never row-count authority', async () => {
 const model = cases.canonical_done_with_open_rows.model
 assert.ok(model.header.counts.needs_you > 0, 'contradictory row count is intentional')
 await paint(m.renderModel(model))
 const pip = document.querySelector('[data-panel-status-stripe]')
 assert.equal(pip?.getAttribute('data-panel-status-stripe'), 'done')
 assert.equal(pip?.getAttribute('data-panel-status-revision'), '41')
 assert.equal(pip?.style.background, 'var(--color-emerald-500)')
 assert.ok(document.body.textContent.includes('done'))
})

test('panel legacy done yields explicitly derived idle, not a canonical status', async () => {
 const model = cases.derived_idle_with_done_history.model
 assert.equal(model.header.source, 'derived')
 assert.equal(model.header.status, null)
 await paint(m.renderModel(model))
 assert.equal(document.querySelector('[data-session-status]')?.textContent, 'idle')
 const pip = document.querySelector('[data-panel-status-stripe]')
 assert.equal(pip?.getAttribute('data-panel-status-stripe'), 'attention')
 assert.equal(pip?.style.background, 'var(--color-amber-500)')
 assert.ok(!pip?.hasAttribute('data-panel-status-revision'))
})

test('unreadable panel row inputs keep derived unknown', async () => {
 await paint(m.renderModel(cases.derived_unknown_with_done_history.model))
 assert.equal(document.querySelector('[data-session-status]')?.textContent, 'unknown')
})

test('mixed-version backend cannot publish a legacy done label without status', async () => {
 const model = structuredClone(cases.canonical_done_with_open_rows.model)
 delete model.header.status
 model.header.state = 'done'; model.header.label = 'done'
 await paint(m.renderModel(model))
 assert.equal(document.querySelector('[data-session-status]')?.textContent, 'unknown')
 assert.equal(document.querySelector('[data-panel-status-stripe]')?.getAttribute('data-panel-status-stripe'), 'attention')
 assert.equal(document.querySelector('[data-model-count="needs_you"]')?.textContent, String(model.header.counts.needs_you))
})


test('named dependency paints human title; its card opens from the row menu, not a button', async () => {
 const model = cases.named_parent.model
 await paint(m.renderModel(model))
 const row = document.querySelector('[data-panel-row]')
 assert.ok(row.title.includes('waiting on: Publish the release on remote · 2m'))
 assert.ok(![...row.querySelectorAll('button')].some(b => /parent card|dependency/i.test(b.textContent)), 'no Open parent card link')
 const dep = m.rowMenuItems(model.sections.waiting[0]).find(i => i.key === 'dependency').action
 assert.equal(dep.role, 'dependency')
 assert.notEqual(dep.target.id, model.sections.waiting[0].id)
 assert.equal(row.title.split('\n')[1], 'waiting on: Publish the release on remote · 2m')
})

test('deep leaf wait paints gateway and reason without dropping simultaneous Running', async () => {
 const model = cases.leaf_wait_with_running.model
 assert.equal(model.header.counts.running, 1)
 assert.equal(model.header.counts.waiting, 1)
 await paint(m.renderModel(model))
 const wait = document.querySelector('[data-model-section="waiting"]')
 assert.match(wait.querySelector('[data-panel-row]').title, /Reconcile cutover/)
 assert.match(wait.querySelector('[data-panel-row]').title, /on worker-one \(worker-one-host\)/)
 assert.match(wait.querySelector('[data-panel-row]').title, /asks origin: Choose which premise to retain/)
 const running = document.querySelector('[data-model-section="running"]')
 assert.ok(running, 'a populated Running section must not disappear beside waiting work')
 assert.match(running.textContent, /Active portable work/)
})

test('a line row opens its own card by double-clicking the state square, with no Open card button', async () => {
 const model = structuredClone(cases.named_parent.model)
 const row = model.sections.waiting[0]
 const own = row.actions.find(a => a.kind === 'open_card' && a.target.id === row.id)
 assert.ok(own, 'fixture row carries its own open_card action')
 const opened = []
 await paint(m.renderModel(model, { onAction: (r, a) => opened.push([r.id, a.target.id]) }))
 const el = document.querySelector('[data-line-row]')
 assert.ok(![...el.querySelectorAll('button')].some(b => b.textContent === 'Open card'))
 assert.ok(![...el.querySelectorAll('button')].some(b => b.textContent === 'Open parent card'))
 const pip = el.querySelector('[data-row-pip][data-open-own-card]')
 await React.act(async () => pip.click())
 assert.deepEqual(opened, [], 'a single click does not open')
 await React.act(async () => pip.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true })))
 assert.deepEqual(opened, [[row.id, row.id]])
})

for (const [name, fixture] of Object.entries(cases).filter(([name]) => name.startsWith('retiring_'))) {
 test(`retiring delivery is one non-actionable line: ${name}`, async () => {
  await paint(m.renderModel(fixture.model))
  const rows = document.querySelectorAll('[data-panel-row]')
  assert.equal(rows.length, 1)
  assert.match(rows[0].textContent, /Delivering…|Delivery to remote not confirmed \(120 min\)/)
  assert.doesNotMatch(rows[0].textContent, /request cancelled|delivers when this turn ends/i)
  assert.equal(rows[0].querySelectorAll('[data-decision-option]').length, 0)
  assert.equal(fixture.model.sections.needs_you.length, 0)
 })
}

for (const [name, fixture] of Object.entries(publicCases).filter(([name]) => name.startsWith('owner_delivery_'))) {
 test(`retiring answer preserves owner detail beside delivery: ${name}`, async () => {
  const state = name.split('_')[2]
  const baseline = publicCases[`owner_baseline_${state}`].model
  const plain = Object.values(baseline.sections).flat()[0]
  assert.ok(plain.detail, 'control carries its own status')
  await paint(m.renderModel(fixture.model))
  const rows = document.querySelectorAll('[data-panel-row]')
  assert.equal(rows.length, 1)
  assert.equal(rows[0].hasAttribute('data-waiting-row') ? rows[0].title.split('\n')[1] : rows[0].querySelector('[data-row-detail]')?.textContent, plain.detail)
  assert.equal(rows[0].querySelectorAll('[data-decision-status]').length, 1)
  assert.match(rows[0].textContent, /Delivering…|Delivery to remote not confirmed \(120 min\)/)
  assert.doesNotMatch(rows[0].textContent, /request cancelled/i)
  assert.equal(rows[0].querySelectorAll('[data-decision-option]').length, 0)
  assert.equal(fixture.model.sections.needs_you.length, 0)
 })
}

for (const [name, fixture] of Object.entries(cases).filter(([name]) => !name.startsWith('header_clock_') && !name.startsWith('retiring_') && !name.startsWith('tree_') && !name.startsWith('shared_human_') && !name.startsWith('composed_triage_group_'))) {
 test(`hub model golden: ${name}`, async () => {
  const model = fixture.model || fixture.expected
  assert.ok(model, 'golden contains the P1 output model')
  const before = JSON.stringify(model)
  await paint(m.renderModel(model, { now: fixture.now }))
  assert.equal(document.querySelector('[data-session-status]').textContent, model.header.label || model.header.state)
  assert.equal(document.querySelector('[data-hub-model]').getAttribute('data-hub-model'), model.revision)
  for (const [section, rows] of Object.entries(model.sections)) {
   assert.equal(document.querySelector(`[data-model-count="${section}"]`).textContent, String(model.header.counts[section]))
   const block = document.querySelector(`[data-model-section="${section}"]`)
   assert.equal(!!block, rows.length > 0)
   if (!block) continue
   const articles = [...block.querySelectorAll('[data-panel-row]')]
   assert.equal(articles.length, rows.length)
   for (const [i, raw] of rows.entries()) {
    const row = m.clockRow(raw, fixture.now)
    const article = articles[i]
    assert.equal(article.querySelector('[data-ask-title]').textContent, row.title)
    if (row.detail) assert.ok((article.hasAttribute('data-waiting-row') ? article.title : article.textContent).includes(row.detail))
    const actionable = section === 'needs_you' || row.kind === 'overdue'
    if (row.details.length && actionable) assert.deepEqual([...article.querySelectorAll('details > div')].map(e => e.textContent), row.details)
    // Line rows are one line: details[] ride the title tooltip, never a Details disclosure.
    if (!actionable) {
     assert.equal(!!article.querySelector('details'), false)
     assert.equal(article.querySelector('[data-ask-title]').title, [row.title, ...(section === 'waiting' && row.blocker && row.detail ? [row.detail] : []), ...row.details].join('\n'))
    }
    if (!actionable) continue
    if (row.situation) {
     const el = article.querySelector('[data-ask-situation]')
     assert.equal(el.textContent, row.situation); assert.equal(el.style.webkitLineClamp, '3')
    }
    if (row.only_you) assert.equal(article.querySelector('[data-ask-only-you]').textContent, row.only_you)
    const options = [...article.querySelectorAll('[data-choice-letter]')]
    assert.deepEqual(options.map(e => e.dataset.choiceLetter), row.options.map(o => o.letter))
    for (const [j, option] of row.options.entries()) {
     assert.equal(options[j].querySelector('strong[data-option-label]').textContent, option.name)
     assert.equal(options[j].querySelector('[data-option-detail]').textContent, option.detail)
     assert.equal(options[j].querySelector('[data-option-detail]').style.whiteSpace, 'nowrap')
     assert.equal(options[j].hasAttribute('data-recommended-row'), option.recommended)
     if (option.recommended && option.reason) assert.equal(options[j].querySelector('[data-option-reason]').textContent, `Why: ${option.reason}`)
    }
   }
  }
  assert.equal(JSON.stringify(model), before, 'pure renderer never mutates input')
 })
}
test('canonical approval plan, limits, permissions, exclusions and outcomes remain accessible before choosing', async () => {
 const model = publicCases.approval_boundaries.model
 await paint(m.renderModel(model, { onChoose: () => {} }))
 const row = document.querySelector('[data-ask-row]')
 assert.ok(row.querySelector('button[data-choice-letter]:not(:disabled)'))
 const details = row.querySelector('details')
 for (const text of ['CANONICAL-PLAN distinct from the card brief', 'LIMIT-4-HOURS', 'permission: granted if you approve', 'EXCLUDED-SPEND', 'Stage A only', 'No execution', 'Only the bounded stage is authorized']) {
  assert.ok(details.textContent.includes(text), `missing consent boundary: ${text}`)
 }
})
// One wait colour category (user report: amber CI row beside a blue waiting square). Real reducer fixtures.
const DELIVERY_RGB = 'rgb(56, 189, 248)', AMBER_RGB = 'rgb(210, 153, 34)'
const waitingSquares = () => [...document.querySelectorAll('[data-model-pip="waiting"] [data-card-colour]')]
  .map(square => [square.dataset.cardColour, square.textContent])
const waitingSquare = () => document.querySelector('[data-model-pip="waiting"] [data-card-colour]')?.dataset.cardColour
const rowBox = id => window.getComputedStyle(document.querySelector(`[data-panel-row$="${id}"] [data-row-pip]`) ||
  document.querySelector('[data-row-pip="waiting"]')).borderTopColor
test('a published CI wait keeps one category on its row box and waiting square', async () => {
 const { model, now } = publicCases.palette_ci_fresh
 const before = JSON.stringify(model)
 assert.equal(model.sections.waiting[0].wait_kind, 'ci')
 await paint(m.renderModel(model, { now }))
 assert.equal(rowBox(), DELIVERY_RGB)
 assert.equal(waitingSquare(), 'blue')
})
test('a stale replica CI wait from the reducer paints the same category on row box and waiting square', async () => {
 const { model, now } = publicCases.palette_ci_stale_replica
 const [row] = model.sections.waiting, pip = model.header.pips.find(p => p.section === 'waiting')
 assert.equal(row.wait_kind, undefined); assert.equal(row.last_wait_kind, 'ci')
 assert.equal(pip.wait_kind, undefined); assert.equal(pip.last_wait_kind, 'ci')
 assert.equal(model.header.wait_kind, undefined)
 for (const vouched of [null, false]) {
  await paint(m.renderModel(model, { now, vouched }))
  assert.match(document.querySelector('[data-panel-row]').title, /status unknown · last known: waiting on CI/)
  assert.doesNotMatch(document.querySelector('[data-row-detail]').textContent, /last known: status unknown/, 'one historical prefix')
  assert.match(document.querySelector('[data-panel-row]').title, /not synced for 58 min/)
  assert.equal(rowBox(), DELIVERY_RGB)
  assert.equal(waitingSquare(), 'blue')
  assert.ok(document.querySelector('[data-wait-eta]') === null)
 }
})
test('mixed waits: each row box keeps its own category and the header shows one square per colour', async () => {
 const { model, now } = publicCases.palette_mixed
 await paint(m.renderModel(model, { now }))
 assert.equal(rowBox('t_ci'), DELIVERY_RGB)
 assert.equal(rowBox('t_plain'), AMBER_RGB)
 assert.deepEqual(waitingSquares(), [['blue', '1'], ['amber', '1']])
})
test('user report: two amber rows and one blue row show amber 2 and blue 1 (3 total), including collapsed', async () => {
 const { model, now } = publicCases.palette_two_amber_one_blue
 const before = JSON.stringify(model)
 assert.equal(model.header.counts.waiting, 3)
 const boxes = () => ['t_amber1', 't_blue', 't_amber2'].map(rowBox)
 await paint(m.renderModel(model, {now}))
 assert.deepEqual(boxes(), [AMBER_RGB, DELIVERY_RGB, AMBER_RGB])
 assert.deepEqual(waitingSquares(), [['blue', '1'], ['amber', '2']])
 assert.equal(document.querySelector('[data-model-count="waiting"]').textContent, '3')
 await paint(m.renderModel(model, { now, collapsed: true, onToggle: () => {} }))
 assert.deepEqual(waitingSquares(), [['blue', '1'], ['amber', '2']], 'collapsed header keeps the partitions')
 assert.equal(JSON.stringify(model), before)
})
for (const age of [599, 600, 601]) test(`real adapter: overdue triage at ${age}s beside a CI wait: squares match row boxes, producer-published attention`, { skip: !cases[`composed_triage_ci_${age}`] }, async () => {
 const { model, now } = cases[`composed_triage_ci_${age}`]
 const squares = () => [...document.querySelectorAll('[data-model-pip] [data-card-colour]')].map(s => [s.dataset.cardColour, s.textContent])
 await paint(m.renderModel(model, { now }))
 assert.deepEqual(squares(), age > 600 ? [['red', '1'], ['blue', '1']] : [['blue', '2']])
 assert.equal(model.sections.needs_you.length, 0, 'age never invents a human ask')
})
for (const name of ['ci', 'spend', 'triage', 'aged_triage']) test(`published stuck ${name} never inherits a blue waiting category`, { skip: !publicCases[`palette_stuck_${name}`] }, async () => {
 const { model, now } = publicCases[`palette_stuck_${name}`]
 assert.equal(model.sections.stuck.length, 1)
 const before = JSON.stringify(model)
 await paint(m.renderModel(model, { now }))
 assert.ok(document.querySelector('[data-row-pip="stuck"]'))
})
for (const [name, kind] of [['unknown_ci', 'ci'], ['aged_agent', 'agent'], ['aged_card', 'card']]) test(`withdrawn ${name} keeps blue category without authority`, async () => {
 const { model, now } = publicCases[`palette_${name}`]
 const [row] = model.sections.waiting
 assert.equal(row.wait_kind, undefined); assert.equal(row.last_wait_kind, kind)
 assert.equal(row.evidence_state, 'unknown')
 assert.equal(model.header.wait_kind, undefined)
 await paint(m.renderModel(model, { now }))
 assert.equal(rowBox(), kind === 'agent' ? 'rgb(59, 130, 246)' : DELIVERY_RGB); assert.equal(waitingSquare(), 'blue')
 assert.equal(document.querySelector('[data-wait-eta]'), null)
})
test('header counts/pips remain server values, not recomputed row totals', async () => {
 const model = structuredClone(publicCases.all_sections.model)
 model.header.counts.running = 78; model.header.pips = [{ section: 'running', count: 91, label: 'hub value' }]
 await paint(m.renderModel(model))
 const pip = document.querySelector('[data-model-pip]')
 // The hub count sits inside the numbered square; the section words move to the tooltip.
 assert.equal(pip.textContent, '91')
 assert.equal(pip.querySelector('[data-card-colour]').dataset.cardColour, 'blue')
 assert.equal(pip.title, '91 hub value')
 assert.equal(document.querySelector('[data-model-section="running"] h3').textContent, 'In progress · 78')
})
test('unmirrored card choices fail closed: no composer draft and no decision POST', async () => {
 const model = structuredClone(publicCases.own_letters.model)
 const row = model.sections.needs_you[0]
 row.request_id = null; row.actions = row.actions.filter(a => a.kind !== 'decide')
 let invoked = 0
 const before = drafts.length
 await paint(m.renderModel(model, { onChoose: () => invoked++ }))
 for (const option of document.querySelectorAll('[data-choice-letter]')) assert.equal(option.disabled, true)
 assert.ok(document.body.textContent.includes('Answer unavailable until the exact owner ask is mirrored'))
 await assert.rejects(m.chooseModelOption(row, row.options[0], current, { call: async () => { invoked++ } }), /No canonical decision binding/)
 assert.equal(invoked, 0)
 assert.deepEqual(drafts.slice(before), [])
 await assert.rejects(m.chooseModelOption(row, row.options[0], { ...current, session: 'stale-chat' }, { call: async () => { invoked++ } }), /No canonical decision binding/)
 assert.equal(drafts.length, before)
 row.source = 'question'
 await paint(m.renderModel(model, { onChoose: () => invoked++ }))
 assert.ok([...document.querySelectorAll('[data-choice-letter]')].every(o => o.disabled))
 await assert.rejects(m.chooseModelOption(row, row.options[0], current), /No canonical decision binding/)
})
test('structured waiting rows expose ordered blocker facts and preserve source prose only in tooltips', async () => {
 const model = structuredClone(cases.eta_ci_normal.model), now = cases.eta_ci_normal.now
 const row = model.sections.waiting[0]
 row.waiting_since = now - 3120
 row.blocker = {kind: 'CI', target: {label: 'example/repo PR #42'}, status: {word: 'running', since: now - 180},
  checks: {passed: 5, total: 8, running: 2, failed: 1}, then: {kind: 'AGENT', label: 'release decision', status: {word: 'deciding'}}, url: 'https://example.test/checks', last_known: false}
 row.clock_text = null
 row.detail = 'status unknown · last known: waiting on CI as of yesterday PST (panel data 3m old)'
 const before = JSON.stringify(model), opened = []
 await paint(m.renderModel(model, {now, onAction: (r,a) => opened.push(a)}))
 const article = document.querySelector('[data-waiting-row]'), line = article.querySelector('[data-blocker-line]')
 assert.equal(article.style.gridTemplateColumns, '12px minmax(0,1fr) 64px')
 assert.deepEqual([...line.children].map(n => n.getAttributeNames().find(k => k.startsWith('data-'))),
  ['data-blocker-kind', 'data-blocker-target', 'data-blocker-status', 'data-blocker-checks', 'data-blocker-then', 'data-open-url'])
 assert.equal(article.querySelector('[data-wait-age]').textContent, '52mwaiting')
 assert.equal(article.querySelector('[data-blocker-status]').textContent, 'running3m')
 assert.equal(article.querySelector('[data-blocker-checks]').textContent, '5/8· 1 failed')
 assert.equal(article.querySelectorAll('[data-check-meter] > span').length, 8)
 assert.equal(article.querySelector('[data-blocker-leaf-status]').textContent, 'deciding')
 assert.doesNotMatch(article.textContent, /status unknown|last known|panel data|PST/)
 assert.ok(article.title.includes(row.detail))
 assert.match(document.querySelector('[data-section="waiting"]').textContent, /1 CI/)
 assert.equal(document.querySelectorAll('[data-panel-freshness]').length, 1)
 await React.act(async () => article.querySelector('[data-blocker-link]').click())
 assert.equal(opened[0].url, row.blocker.url)
 await paint(m.renderModel(model, {now: now + 60}))
 assert.equal(document.querySelector('[data-blocker-age]').textContent, '4m')
 assert.equal(JSON.stringify(model), before)
 delete row.blocker
 await paint(m.renderModel(model, {now}))
 assert.equal(document.querySelector('[data-waiting-row]'), null)
 assert.equal(document.querySelector('[data-row-detail]').textContent, row.detail)
})
test('structured waiting unknown clocks and TIMER wire deadline never invent elapsed ages', async () => {
 const {model, now} = structuredClone(cases.eta_clock_normal)
 const row = model.sections.waiting[0]
 row.waiting_since = null
 row.blocker = {kind: 'TIMER', target: {label: 'scheduled check'}, status: {word: 'left', since: now + 120, clock_text: {text: [{timestamp: now + 120, format: 'remaining'}, ' left']}}, last_known: false}
 await paint(m.renderModel(model, {now}))
 assert.equal(document.querySelector('[data-wait-age]').textContent, '—waiting')
 assert.equal(document.querySelector('[data-blocker-status]').textContent, '2m left')
 await paint(m.renderModel(model, {now: now + 60}))
 assert.equal(document.querySelector('[data-blocker-status]').textContent, '1m left')
})

test('real reducer running facts retain a numeric presentation age without consumer expiry', async () => {
 const {model: source, now} = cases.elapsed_layout
 const model = structuredClone(source)
 model.freshness = {computed_at: now, trusted: true, ttl_s: 60}
 const row = model.sections.running.find(r => r.id === 't_elapsed')
 assert.equal(row.blocker.kind, 'RUNNING')
 await paint(m.renderModel(model, {now: now + 61, vouched: true}))
 const article = document.querySelector('[data-panel-row$="t_elapsed"]')
 assert.match(article.querySelector('[data-run-meta]').textContent, / · 8m$/)
 assert.ok(article.querySelector('[data-run-meta]'), 'running stays in its published section after local ticks')
 assert.doesNotMatch(article.textContent, /status unknown|last known|panel data/)
})

test.after(async () => { await React.act(async () => root.unmount()); dom.window.close() })

test('right-clicking a row offers Open session, Open card, Open dependency in that order', async () => {
 const model = structuredClone(cases.named_parent.model)
 const row = model.sections.waiting[0]
 row.actions = row.actions.filter(a => a.kind !== 'open_session')
 row.actions.push({ kind: 'open_session', label: 'Open session', target: { session: 'owner-chat', gateway: row.gateway, profile: row.profile } })
 const opened = []
 globalThis.hubHarness.menus = true
 try {
  await paint(m.renderModel(model, { onAction: (r, a) => opened.push([a.kind, a.target.session || a.target.id]), currentSession: 'chat' }))
  const menu = document.querySelector(`[data-row-menu="${row.key}"]`)
  assert.ok(menu, 'the row has a context menu')
  const items = [...menu.querySelectorAll('[data-row-menu-item]')]
  assert.deepEqual(items.map(b => b.textContent), ['Open session', 'Open card', 'Open dependency'])
  assert.ok(items.every(b => !b.disabled))
  for (const b of items) await React.act(async () => b.click())
  const dep = row.actions.find(a => a.role === 'dependency')
  assert.deepEqual(opened, [['open_session', 'owner-chat'], ['open_card', row.id], ['open_card', dep.target.id]])
  // The chat already in focus is not offered again; a row with no dependency greys that entry out.
  row.actions = row.actions.filter(a => a.role !== 'dependency')
  await paint(m.renderModel(model, { onAction: () => {}, currentSession: 'owner-chat' }))
  const again = [...document.querySelector(`[data-row-menu="${row.key}"]`).querySelectorAll('[data-row-menu-item]')]
  assert.deepEqual(again.map(b => [b.textContent, b.disabled]), [['Open session', true], ['Open card', false], ['Open dependency', true]])
 } finally { globalThis.hubHarness.menus = false }
})

test('an older model labelled Open parent card still fills Open dependency', () => {
 const row = { id: 'a', actions: [{ kind: 'open_card', label: 'Open card', target: { id: 'a' } }, { kind: 'open_card', label: 'Open parent card', target: { id: 'p' } }] }
 const items = m.rowMenuItems(row)
 assert.equal(items.find(i => i.key === 'dependency').action.target.id, 'p')
 assert.equal(items.find(i => i.key === 'card').action.target.id, 'a')
 assert.equal(items.find(i => i.key === 'session').action, null)
})

test('process row menu dispatches exact owner without inline navigation', async () => {
 const model = structuredClone(cases.named_parent.model)
 const row = model.sections.waiting[0]
 const target = {id: 'proc_owned', session: 'owner-chat', gateway: 'owner', profile: 'work'}
 row.actions = [{kind: 'open_process', label: 'Open process', target}]
 const opened = []
 globalThis.hubHarness.menus = true
 try {
  await paint(m.renderModel(model, {onAction: (r, a) => opened.push(a), currentSession: 'chat'}))
  const menu = document.querySelector(`[data-row-menu="${row.key}"]`)
  const item = [...menu.querySelectorAll('button')].find(b => b.textContent === 'Open process')
  assert.ok(item && !item.disabled)
  assert.equal(document.querySelector('a[href*="proc_owned"]'), null)
  await React.act(async () => item.click())
  assert.deepEqual(opened, [{kind: 'open_process', label: 'Open process', target}])
 } finally { globalThis.hubHarness.menus = false }
})


test('Open session routes to the card owner gateway via host.openSession', async () => {
 const calls = []
 host.openSession = async (id, opts) => { calls.push([id, opts]) }
 globalThis.hubHarness.connectionForHubGateway = g => g === 'hub' ? 'conn-hub' : null
 try {
  assert.equal(await m.openSessionAction({ kind: 'open_session', target: { session: 's1', gateway: 'hub', profile: 'default' } }, current), true)
  assert.deepEqual(calls, [['s1', { route: { connectionId: 'conn-hub', mode: 'remote', profile: 'default', targetProfile: 'default' } }]])
  assert.equal(await m.openSessionAction({ kind: 'open_session', target: { session: 's2', gateway: 'gone' } }, current), false)
  assert.equal(calls.length, 1, 'an unconnected gateway opens nothing')
 } finally { delete host.openSession; delete window.__sessionTasks }
})

test('canonical publication boundary: producer expiry, mounted recovery and negative action custody',
 {skip: !coreAvailable && 'shared core Desktop dependencies unavailable'}, () => {
  const env={...process.env,HERMES_CORE_SOURCE:core};delete env.NODE_TEST_CONTEXT
  const result = spawnSync(process.execPath, ['--test', '--test-reporter=tap', fileURLToPath(new URL('./fixtures/hub-model-canonical.mjs', import.meta.url))],
    {encoding:'utf8',env,timeout:120000})
  assert.equal(result.error,undefined)
  assert.equal(result.status,0,result.stdout+'\n'+result.stderr)
  assert.match(result.stdout, /# fail 0/)
  process.stdout.write(result.stdout)
 })
