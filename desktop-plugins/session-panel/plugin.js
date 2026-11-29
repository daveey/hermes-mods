/** Session Panel: render the hub's PanelModel v1; no local work-state inference. */
import { COMPOSER_AREAS, host, useValue } from '@hermes/plugin-sdk'
// Namespace: ContextMenu* are absent on older hosts (and in test stubs); rows then get no menu.
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

// Desktop's runtime loader accepts only @hermes/plugin-sdk and react imports: a sibling module
// (`./x.js`) fails the whole plugin load, so the process viewer lives here, not in its own file.
/** Resolve once per explicit open. Never fall back to the active backend for a named owner. */
export function processRoute(target, bridge, gateways) {
  if (!target?.id || !target.session || !target.gateway || !target.profile) throw Error('Process owner is unavailable.')
  const connectionId = bridge?.connectionForHubGateway?.(target.gateway)
  const gateway = gateways?.find(g => g?.id === connectionId)
  if (!connectionId || !gateway) throw Error('The gateway that holds this process is not connected.')
  return Object.freeze({ connectionId, mode: gateway.kind === 'local' ? 'local' : 'remote',
    profile: target.profile, targetProfile: target.profile })
}

/** Existing owner-scoped RPCs only; no shell, kill, log acknowledgement or ambient request. */
export async function readProcessView(target, route, request) {
  const attached = await request(route, 'session.resume', {session_id: target.session, lazy: true, omit_messages: true}, 30000, {spawnPriority: 'foreground'})
  if (attached?.stored_session_id !== target.session || !attached?.session_id) throw Error('The owning session changed. Refresh the panel before opening this process.')
  const result = await request(route, 'process.list', {session_id: attached.session_id}, 10000)
  if (!Array.isArray(result?.processes)) throw Error('Process status is unavailable.')
  const process = result.processes.find(p => p?.session_id === target.id)
  if (!process) throw Error('This process is no longer in the owning session’s live inventory. Its output may have expired.')
  return {id: target.id, command: String(process.command || target.id), status: String(process.status || 'unknown'),
    output: typeof process.output_tail === 'string' ? process.output_tail : '', exit_code: process.exit_code}
}

/** Read-only, explicit-refresh process viewer. Closing/switching owner cancels late presentation. */
export function ProcessView({target, route, onClose}) {
  const [value, setValue] = useState(null), [error, setError] = useState(null), [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setValue(null); setError(null)
    void readProcessView(target, route, (...args) => sdk.host.requestProfile(...args))
      .then(v => {if (active) setValue(v)}, e => {if (active) setError(String(e?.message || e))})
    return () => {active = false}
  }, [target, route, retry])
  const {Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription} = sdk
  if (!Dialog || !DialogContent || !DialogTitle) return null
  return jsx(Dialog, {open: true, onOpenChange: open => {if (!open) onClose()}, children:
    jsxs(DialogContent, {'data-process-view': target.id, children: [
      jsx(DialogHeader || 'div', {children: jsx(DialogTitle, {children: value?.command || target.title || target.id})}),
      jsx(DialogDescription || 'p', {children: `${target.gateway} / ${target.profile} · ${target.id}`}),
      target.detail && jsx('p', {'data-process-snapshot': '', children: `Panel observation at open: ${target.detail}`}),
      jsx('div', {role: 'status', children: error || (value ? value.status + (value.exit_code == null ? '' : ` · exit ${value.exit_code}`) : 'Loading process…')}),
      value && jsx('pre', {'data-process-output': '', style: {whiteSpace: 'pre-wrap', overflow: 'auto', maxHeight: '50vh'}, children: value.output || 'No output yet.'}),
      jsx('button', {type: 'button', onClick: () => setRetry(n => n + 1), children: 'Refresh'}),
      jsx('button', {type: 'button', onClick: onClose, children: 'Close'})
    ]})})
}

// Identical in the two standalone disk plugins; matches core lib/wait-eta.ts.
export function formatWaitDuration(seconds) {
  const s = Math.max(0, Number.isFinite(seconds) ? seconds : 0)
  for (const [size, unit] of [[86400, 'd'], [3600, 'h'], [60, 'm']]) {
    if (s >= size) {
      const value = s / size
      return unit === 'm' || value >= 10 ? `${Math.round(value)}${unit}` : `${value.toFixed(1).replace(/\.0$/, '')}${unit}`
    }
  }
  return `${Math.round(s)}s`
}
export function waitReadout(eta, now) {
  if (!eta || !['ci', 'deploy', 'clock'].includes(eta.wait_kind) || !Number.isFinite(eta.waited_since)) return null
  const waitedS = Math.max(0, now - eta.waited_since), waited = formatWaitDuration(waitedS)
  const what = `Waiting on ${{ ci: 'CI', deploy: 'deploy', clock: 'timer' }[eta.wait_kind]}`
  const source = typeof eta.estimate_source === 'string' ? eta.estimate_source.trim() : ''
  if (!Number.isFinite(eta.expected_s)) return { waited, expected: null, left: '—', over: false,
    title: `${what} · ${waited} so far · no estimate${source ? ` (${source})` : ''}` }
  const leftS = eta.expected_s - waitedS, expected = formatWaitDuration(eta.expected_s), over = leftS < 0
  const left = over ? `+${formatWaitDuration(-leftS)}` : formatWaitDuration(leftS)
  return { waited, expected, left, over,
    title: `${what} · waited ${waited} · expected ${expected}${source ? ` (${source})` : ''} · ${over ? `${left.slice(1)} over` : `${left} left`}` }
}
export function renderWaitEta(eta, now, props = {}) {
  const r = waitReadout(eta, now)
  return r && jsxs('span', { ...props, 'data-wait-eta': eta.wait_kind, title: r.title,
    style: { display: 'inline-grid', gridTemplateColumns: '4ch 5ch 5ch', columnGap: 2, alignItems: 'baseline',
      fontSize: 11, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', flex: 'none', textAlign: 'right', ...props.style },
    children: [jsx('span', { style: { opacity: .75 }, children: r.waited }),
      jsx('span', { style: { color: 'var(--muted-foreground)', textAlign: 'left', paddingLeft: 2 }, children: `/ ${r.expected ?? '?'}` }),
      jsx('span', { 'data-eta-left': '', style: { color: r.over ? '#f0883e' : eta.wait_kind === 'deploy' ? '#a371f7' : '#38bdf8' }, children: r.left })] })
}

const ID = 'session-panel'
const VERSION = 'session-panel-v29-frame'
const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
// Emoji-presentation glyphs the Desktop fonts draw as tofu (a Hermes-bug title carried "⛔"); the model strips them
// too, this covers a cached older model.
const EMOJI_RANGES = [
  [0x1F000, 0x1FAFF], [0x231A, 0x231B], [0x23E9, 0x23F3], [0x23F8, 0x23FA],
  [0x25FD, 0x25FE], [0x2614, 0x2615], [0x2648, 0x2653], [0x267F, 0x267F],
  [0x2693, 0x2693], [0x26A1, 0x26A1], [0x26AA, 0x26AB], [0x26BD, 0x26BE],
  [0x26C4, 0x26C5], [0x26CE, 0x26CE], [0x26D4, 0x26D4], [0x26EA, 0x26EA],
  [0x26F2, 0x26F3], [0x26F5, 0x26F5], [0x26FA, 0x26FA], [0x26FD, 0x26FD],
  [0x2705, 0x2705], [0x270A, 0x270B], [0x2728, 0x2728], [0x274C, 0x274C],
  [0x274E, 0x274E], [0x2753, 0x2755], [0x2757, 0x2757], [0x2795, 0x2797],
  [0x27B0, 0x27B0], [0x27BF, 0x27BF], [0x2B1B, 0x2B1C], [0x2B50, 0x2B50],
  [0x2B55, 0x2B55], [0xFE0F, 0xFE0F], [0x200D, 0x200D], [0x20E3, 0x20E3]
]
export const plain = v => Array.from(str(v)).filter(c => !EMOJI_RANGES.some(([lo, hi]) => lo <= c.codePointAt(0) && c.codePointAt(0) <= hi)).join('').replace(/\s+/g, ' ').trim()
let osApi = null // ctx.os, set in register()
const log = (...a) => console.info(`[${ID}]`, ...a)
const clamp = n => ({ display: '-webkit-box', WebkitLineClamp: n, WebkitBoxOrient: 'vertical', overflow: 'hidden' })
const pill = color => ({ fontSize: 10, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', color, border: '1px solid currentColor', borderRadius: 999, padding: '1px 6px', whiteSpace: 'nowrap' })
const askLinkBtn = { background: 'none', border: 0, padding: 0, font: 'inherit', fontSize: 12, color: 'light-dark(#0969da, #58a6ff)', cursor: 'pointer' }

const panelRoute = () => {
  const owner = host.state?.focusedSessionOwner?.get?.()
  return {
    connectionId: owner ? owner.connectionId : host.state?.connectionId?.get?.() || null,
    profile: owner ? (owner.targetProfile || owner.profile || 'default') : (host.state?.profile?.get?.() || 'default'),
    session: host.state?.focusedStoredSessionId?.get?.() || null
  }
}
const routeKey = r => JSON.stringify([r.connectionId || '', r.profile, r.session])

// The core owns subscription, replay, incarnation and freshness. No plugin status clock/cache.
const tasksBridge = () => ({ ...(typeof window !== 'undefined' ? window.__sessionTasks : null), connectionForHubGateway: sdk.connectionForHubGateway })
const modelSubs = new Set()
const modelChanged = () => modelSubs.forEach(fn => fn())
const canonicalView = route => sdk.sessionState?.view?.({connectionId: route.connectionId, profile: route.profile}, route.session) || null
export const cachedModel = route => canonicalModel(canonicalView(route))
export const covers = route => !!cachedModel(route)
export const feedIsLive = covers
export const feedVouches = covers

/** Shape adapter only: classification, source validity and revision stay core-owned. */
export function canonicalModel(view) {
  const object = view?.object
  if (!object || object.version !== 2) return null
  const sections = Object.fromEntries(['needs_you','stuck','running','waiting','ready','done'].map(key => [key, object.sections[key] || []]))
  let groups = object.groups
  const resolvingRow = row => ({...row, attention:undefined, detail:'Resolving…', nested_detail:undefined,
    clock_text:undefined, options:[], actions:row.actions.filter(a => a.kind !== 'decide'), decision:undefined})
  // The sole UI overlay is the shared request-bound resolving latch.
  for (const card of Object.values(object.cards)) {
    if (!view.resolvingCards.includes(card.key)) continue
    for (const key of ['needs_you','stuck']) {
      const rows = sections[key].filter(row => row.key === card.view.key)
      sections[key] = sections[key].filter(row => row.key !== card.view.key)
      sections.waiting = [...sections.waiting, ...rows.map(row => ({...resolvingRow(row), kind:'card'}))]
    }
    // Closure cards are displayed as uncounted shared blockers, not section rows.
    // Their published group key is the classifier key with the producer's blocker prefix.
    groups = groups.map(row => (row.key === card.view.key || row.key === `blocker:${card.view.key}`)
      ? {...resolvingRow(row), section:'waiting'} : row)
  }
  return {version:1, session_state:true, revision:object.rev, sections, groups,
    header:{...object.header, state:view.status, label:view.resolving ? 'Resolving…' : view.status,
      source:'canonical', status:{presentation:{stripe:view.stripe}}, colour:view.colour,
      counts:view.resolvingCards.length ? Object.fromEntries(Object.entries(sections).map(([key,rows]) => [key,rows.length])) : object.header.counts,
      pips:view.resolvingCards.length ? Object.entries(sections).flatMap(([key,rows]) => sectionPips(key,rows)) : object.header.pips},
    diagnostics:Object.entries(object.sources).filter(([,source]) => source.coverage === 'unknown').map(([name,source]) => `${name}: ${source.reason || 'unavailable'}`)}
}
const MODEL_SECTIONS = [
  ['needs_you', 'Needs you'], ['stuck', 'Stuck'], ['running', 'In progress'],
  ['waiting', 'Waiting'], ['ready', 'Ready'], ['done', 'Done']
]
const modelSmall = { fontSize: 12, lineHeight: 1.5, overflowWrap: 'anywhere' }

export const validModel = model => model?.version === 1 && !!model.header?.counts && Array.isArray(model.header?.pips) &&
  MODEL_SECTIONS.every(([section]) => Array.isArray(model.sections?.[section]))

// Palette and shapes carried over from the pre-hub panel so the cutover keeps the same look: one coloured box per
// state (header pips and row markers read as one legend), red-edged ask cards, accent-filled recommended option.
// Text colours keep >= 4.5:1 contrast on both themes via light-dark(); ACCENT_FILL carries white text.
export const SECTION_COLOR = { needs_you: '#f85149', stuck: '#f0883e', running: '#3b82f6', waiting: '#d29922', ready: '#3fb950', done: '#8b949e' }
// Light blue: work waiting on CI or a deploy (row `wait_kind`, status reason `linked_work_delivery`). Not amber
// (nothing is wrong) and not grey (something is actively producing the result).
export const DELIVERY_COLOR = '#38bdf8'
// Purple: merged work waiting for a hub deploy (`wait_kind` deploy), so it reads apart from CI/clock/card waits.
export const DEPLOY_COLOR = '#a371f7'
/** Backend-selected producer wait; administrative agent decisions use ordinary blue. Live authority only (ETA). */
export const deliveryWait = item => ['ci', 'deploy', 'clock', 'card'].includes(item?.wait_kind)
/** The one wait colour category a row box and the numbered waiting square share: the live `wait_kind`, else the
 *  `last_wait_kind` a stale/unknown row last showed (colour only: no ETA, no header dot, no live producer claim). */
export const waitCategory = item => item?.wait_kind || item?.last_wait_kind || null
export const waitColor = item => {
  const kind = waitCategory(item)
  return kind === 'agent' ? SECTION_COLOR.running : kind === 'deploy' ? DEPLOY_COLOR
    : ['ci', 'clock', 'card'].includes(kind) ? DELIVERY_COLOR : SECTION_COLOR.waiting
}
const ACCENT_TEXT = 'light-dark(#0969da, #58a6ff)', ALERT_TEXT = 'light-dark(#cf222e, #ff7b72)', ACCENT_FILL = '#0969da'
const muted = { color: 'var(--muted-foreground)', fontSize: 12 }
const box = (section, row) => ({ width: 9, height: 9, borderRadius: 2, boxSizing: 'border-box', flex: 'none',
  ...(row?.attention === 'triage_overdue' ? { background: SECTION_COLOR.needs_you }
    : section === 'waiting' ? { border: `1.5px solid ${waitColor(row)}` } : { background: SECTION_COLOR[section] || SECTION_COLOR.done }) })
// Section -> shared card-square category (Desktop `CardCountSquare`), matching the row boxes' colours.
const SECTION_CATEGORY = { needs_you: 'red', stuck: 'orange', running: 'blue', ready: 'green', done: 'grey' }
export const pipCategory = pip => pip.attention === 'triage_overdue' ? 'red' : pip.section !== 'waiting' ? SECTION_CATEGORY[pip.section] || 'grey'
  : waitCategory(pip) === 'deploy' ? 'violet' : ['agent', 'ci', 'clock', 'card'].includes(waitCategory(pip)) ? 'blue' : 'amber'
// Row-box partitions, the same as the hub's `section_pips`: overdue triage red on any row, waiting rows by wait
// category, everything else the section colour. Fixed order so the hub and client expiry agree.
const WAIT_PARTITION = { agent: 'blue', ci: 'blue', clock: 'blue', card: 'blue', deploy: 'violet' }
const PARTITION_ORDER = ['red', 'blue', 'violet', 'plain']
const rowPartition = (section, row) => row?.attention === 'triage_overdue' ? 'red'
  : section === 'waiting' ? WAIT_PARTITION[waitCategory(row)] || 'plain' : 'plain'
/** One numbered square per row-box colour, each displayed row counted once. `count` is the section total
 *  (the hub's value adjusted for withdrawn rows); any rows it counts beyond those shown read as plain. */
export function sectionPips(section, rows, count = rows.length, label = section) {
  const parts = {}
  for (const row of rows) (parts[rowPartition(section, row)] ||= []).push(row)
  const extra = count - rows.length
  if (extra > 0) (parts.plain ||= []).push(...Array(extra).fill(null))
  return PARTITION_ORDER.filter(part => parts[part]?.length).map(part => {
    const members = parts[part], pip = { section, label, count: members.length }
    if (part === 'red') pip.attention = 'triage_overdue'
    if (part === 'blue' || part === 'violet') {
      const kinds = members.map(waitCategory), kind = kinds.includes('agent') ? 'agent' : kinds[0]
      pip[members.every(row => row.wait_kind) ? 'wait_kind' : 'last_wait_kind'] = kind
    }
    return pip
  })
}
const sectionsPips = (sections, counts, sourcePips = []) => MODEL_SECTIONS.filter(([key]) => counts[key] > 0).flatMap(([section, label]) =>
  sectionPips(section, sections[section], counts[section], sourcePips.find(p => p.section === section)?.label || label))
// Same look as the Desktop's shared numbered card square, for Desktops whose SDK predates `CardCountSquare`.
const SQUARE_BORDER = { red: '#ef4444', orange: '#f97316', green: '#10b981', amber: '#f59e0b', blue: '#38bdf8', grey: '#71717a', violet: '#8b5cf6' }
/** One numbered card square: the count inside an outline in the category's colour. */
export function CountSquare({ category, count }) {
  if (typeof sdk.CardCountSquare === 'function') return jsx(sdk.CardCountSquare, { category, count })
  return jsx('span', { 'data-card-colour': category, style: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    boxSizing: 'border-box', height: 16, minWidth: 16, padding: '0 2px', borderRadius: 2, flex: 'none', fontSize: 10, lineHeight: 1,
    fontVariantNumeric: 'tabular-nums', color: 'var(--ui-text-secondary, var(--muted-foreground))', fontWeight: 400,
    border: `1px solid ${SQUARE_BORDER[category] || SQUARE_BORDER.grey}` }, children: count })
}
const ghostBtn = { minHeight: 26, padding: '2px 10px', borderRadius: 6, border: '1px solid var(--border)', background: 'transparent', color: 'var(--foreground)', font: 'inherit', fontSize: 12, whiteSpace: 'nowrap' }
const PANEL_CSS = `[data-session-panel] [data-choice-letter]:not(:disabled):hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] [data-choice-letter][data-recommended-row]:not(:disabled):hover{background:color-mix(in srgb,${ACCENT_FILL} 15%,transparent)}
[data-session-panel] [data-choice-letter]:disabled{cursor:default;opacity:.6}
[data-session-panel] [data-line-row]{border-radius:5px}[data-session-panel] [data-line-row]:hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] summary{cursor:pointer}`
const STATE_LABEL = { decision: 'needs your decision', needs_input: 'needs you', needs_user: 'needs you', working: 'working', done: 'done', stuck: 'stuck', idle: 'idle' }

/** Pure model -> React tree. No parsing, classification, I/O, clock or ambient state. */
/** Rows that reopen a collapsed panel: any ask or stuck item not already seen when it was collapsed. */
export const attentionKeys = model => validModel(model) ? ['needs_you', 'stuck'].flatMap(section => model.sections[section].map(row => str(row.key))) : []
const COLLAPSED_KEY = 'hermes.sessionPanel.collapsed.v2'
/** Collapsed state for one chat: the attention keys present when the user collapsed it, or null (expanded). */
export function readCollapsed(scope) {
  try { const all = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) || '{}'); return Array.isArray(all[scope]) ? all[scope] : null } catch { return null }
}
export function writeCollapsed(scope, keys) {
  try {
    const all = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) || '{}')
    if (keys) all[scope] = keys; else delete all[scope]
    // Bounded: keep the 200 most recently written chats.
    const entries = Object.entries(all).slice(-200)
    window.localStorage.setItem(COLLAPSED_KEY, JSON.stringify(Object.fromEntries(entries)))
  } catch {}
}
/** Collapsed only while every current ask/stuck row was already present when the user collapsed the panel. */
export const isCollapsed = (model, stored) => !!stored && attentionKeys(model).every(k => stored.includes(k))

/** Only display text ages locally. Never refresh evidence, classify rows or read the network. */
export function formatClockText(parts, now = Date.now() / 1000) {
  const duration = value => {
    const n = Math.max(0, Math.floor(value)), m = Math.floor(n / 60), h = Math.floor(n / 3600), d = Math.floor(n / 86400)
    return d ? `${d}d${h % 24 ? ` ${h % 24}h` : ''}` : h ? `${h}h${m % 60 ? ` ${m % 60}m` : ''}` : m ? `${m}m` : `${n}s`
  }
  return Array.isArray(parts) ? parts.map(p => {
    if (typeof p === 'string') return p
    if (!p || !Number.isFinite(p.timestamp) || p.timestamp <= 0) return ''
    const age = Math.max(0, Math.floor(now - p.timestamp))
    if (p.format === 'elapsed') return duration(age)
    if (p.format === 'remaining') return duration(p.timestamp - now)
    if (p.format === 'ago') return age < 60 ? 'just now' : age < 3600 ? `${Math.floor(age / 60)} min ago` : age < 86400 ? `${Math.floor(age / 3600)} h ago` : `${Math.floor(age / 86400)} d ago`
    return ''
  }).join('') : ''
}
export function clockRow(row, now = Date.now() / 1000) {
  const result = { ...row }
  for (const key of ['detail', 'nested_detail', 'text']) if (row.clock_text?.[key]) result[key] = formatClockText(row.clock_text[key], now)
  if (row.clock_text?.details) result.details = row.clock_text.details.map(parts => formatClockText(parts, now))
  if (row.decision) result.decision = clockRow(row.decision, now)
  return result
}
// Freshness is projected by the canonical producer and shared connection cache, never a panel TTL.
export const modelFreshness = () => ({stale:false, age:null})
/** The three right-click entries for a row, in order. `action` is null when the row has nothing to open there
 *  (no owning chat, no dependency, or the owning chat is the one already in focus). */
export function rowMenuItems(row, currentSession = null) {
  const actions = Array.isArray(row?.actions) ? row.actions : []
  const cards = actions.filter(a => a?.kind === 'open_card' && a.target?.id)
  const own = cards.find(a => str(a.target.id) === str(row.id)) || null
  // Older producers label the dependency "Open parent card" without a role: any other card target is it.
  const dependency = cards.find(a => a.role === 'dependency') || cards.find(a => a !== own) || null
  const session = actions.find(a => a?.kind === 'open_session' && str(a.target?.session)) || null
  return [
    { key: 'session', label: 'Open session', action: session && str(session.target.session) !== str(currentSession) ? session : null },
    { key: 'card', label: 'Open card', action: own },
    { key: 'dependency', label: 'Open dependency', action: dependency },
    ...actions.filter(a => a?.kind === 'open_process' && a.target?.id).map(action => ({key: 'process', label: 'Open process', action}))
  ]
}
/** Owner-qualified identity of a bound ask row: the same [gateway, profile, request id] key user-steps uses. */
const boundAsk = row => {
  if (!row?.request_id || !Number.isSafeInteger(row.request_revision)) return null
  const a = (row.actions || []).find(x => x?.kind === 'decide' && x.request_id === row.request_id && x.revision === row.request_revision && str(x.owner?.gatewayId))
  return a ? JSON.stringify([a.owner.gatewayId, a.owner.profile || 'default', row.request_id]) : null
}
/** Every bound ask the model carries: what a collapsed header still counts. */
// Overdue-triage cards (Stuck, kind 'overdue') carry bound choices exactly like asks.
export const askRows = model => [...(model?.sections?.needs_you || []).filter(r => r?.kind !== 'blocker'),
  ...(model?.sections?.stuck || []).filter(r => r?.kind === 'overdue')]
export const modelAsks = model => Object.fromEntries(askRows(model)
  .map(r => [boundAsk(r), r.request_revision]).filter(([k]) => k))
// One combined height budget for the session-status frame (rows + decision companion). The header never scrolls.
export const PANEL_MAX_HEIGHT = '55vh'
const frameStyle = { minWidth: 0, width: '100%', color: 'var(--foreground)', maxHeight: PANEL_MAX_HEIGHT, minHeight: 0,
  display: 'flex', flexDirection: 'column', overflow: 'hidden', boxSizing: 'border-box',
  borderBottom: '1px solid color-mix(in srgb, var(--border) 60%, transparent)', userSelect: 'text', WebkitUserSelect: 'text' }
const bodyStyle = { minHeight: 0, minWidth: 0, flex: '1 1 auto', overflowY: 'auto', overflowX: 'hidden', overscrollBehavior: 'contain' }
/** A frame with no model header (loading, unsupported, empty model): still bounded, still scrolls inside. */
export function bodyFrame(...children) {
  return jsx('section', { 'data-session-panel': '', 'data-panel-frame': 'bare', 'aria-label': 'Session status', style: { ...frameStyle, padding: '6px 12px 8px' },
    children: jsxs('div', { 'data-panel-body': '', style: bodyStyle, children }) })
}
const emptyCoverage = state => ({ state, collapsed: false, drawn: {}, counted: {} })
/** No rows to show: the companion stays mounted (it keeps polling for a new ask) inside a frame that paints nothing
 *  (no padding, no border) until the companion has something to draw. */
function companionFrame(companion) {
  const queue = companion?.(emptyCoverage('empty'))
  if (!queue) return null
  const us = typeof window !== 'undefined' ? window.__userSteps : null
  if (typeof us?.queueVisible !== 'function' || us.queueVisible()) return bodyFrame(queue)
  // Not a landmark: an unpainted idle frame must not announce an empty "Session status" region.
  return jsx('div', { 'data-session-panel': '', 'data-panel-frame': 'idle', style: { ...frameStyle, borderBottom: 0, padding: 0 },
    children: jsx('div', { 'data-panel-body': '', style: bodyStyle, children: queue }) })
}
export function renderModel(model, { onChoose, onAction, decisionStatus = () => null, onCheck, collapsed = false, onToggle, now = Date.now() / 1000, vouched = null, currentSession = null, companion = null } = {}) {
  if (!validModel(model)) return companionFrame(companion)
  // Spec: hidden when there is neither open work nor finished history.
  if (!MODEL_SECTIONS.some(([section]) => model.sections[section].length)) return companionFrame(companion)
  // Asks this render actually draws with their options (exact owner/request/revision), for the companion.
  const drawn = {}
  const freshness = modelFreshness(model, { now, vouched })
  const status = freshness.stale ? null : model.header.status
  const hasHeader = status || model.header.source === 'derived'
  const state = !freshness.stale && hasHeader ? str(model.header.state) : 'unknown'
  // Vouch exclusion/TTL expiry remove current trust, not the last backend-authored state.
  // This is historical display only: effective state/stripe stay unknown/neutral. Never
  // describe a missing or future source clock as a successful sync (including "0s ago").
  const dated = Number.isFinite(freshness.age) && freshness.age >= 0 && model.freshness?.computed_at > 0
  const lastSeen = freshness.stale && dated && model.header.source && str(model.header.state) && model.header.state !== 'unknown'
  const ageText = dated ? formatClockText([{ timestamp: model.freshness.computed_at, format: 'elapsed' }], now) : null
  const structuredWaiting = model.sections.waiting.some(row => row.blocker)
  const label = freshness.stale
    ? structuredWaiting ? lastSeen ? str(model.header.label) || model.header.state : 'status unknown (stale)' : lastSeen ? `${str(model.header.label) || model.header.state} · synced ${ageText} ago` : `status unknown (stale${ageText === null ? '' : ` · ${ageText} old`})`
    : hasHeader ? str(model.header.label) || state : 'unknown'
  const stripe = freshness.stale ? 'none' : model.header.attention === 'triage_overdue' ? 'stuck' : status?.presentation?.stripe || 'attention'
  // Presentation palette only: no local activity/count/kind classification.
  const statusColor = model.session_state ? ({red:'#f85149',amber:'#d29922',blue:'#3b82f6',light_blue:'#38bdf8',purple:'#a371f7',green:'#3fb950',grey:'#8b949e'}[model.header.colour] || '#8b949e') : { done: 'var(--color-emerald-500)', stuck: 'var(--color-red-500)', attention: 'var(--color-amber-500)',
    blocked: 'var(--color-zinc-400)', waiting: hasHeader && model.header.wait_kind ? waitColor(model.header) : 'var(--color-zinc-400)', none: 'var(--muted-foreground)' }[stripe]
  const details = row => row.details?.length > 0 && jsxs('details', { 'data-ask-details': '', style: { ...modelSmall, ...muted, flex: 1, minWidth: 0 }, children: [
    jsx('summary', { style: { fontSize: 11.5 }, children: 'Details' }),
    ...row.details.map((text, i) => jsx('div', { style: { whiteSpace: 'pre-wrap', marginTop: 4, fontSize: 11.5 }, children: text }, i))
  ] })
  // A line row's own card opens by double-clicking its state square, so its links skip that action.
  const ownCard = row => row.actions.find(action => action.kind === 'open_card' && str(action.target?.id) === str(row.id))
  // Card/dependency/session opens live in the row's right-click menu (rowMenuItems); only an ask row keeps its own
  // Open card button, and web links (CI, PR) stay buttons.
  const openLinks = (row, ...skip) => row.actions.filter(action => !skip.includes(action) && ((action.kind === 'open_card' && action === ownCard(row)) || (action.kind === 'open_url' && /^https?:\/\//.test(str(action.url))))).map((action, i) => jsx('button', { type: 'button', 'data-open-card': action.kind === 'open_card' ? '' : undefined, 'data-open-url': action.kind === 'open_url' ? '' : undefined,
    style: { ...askLinkBtn, fontSize: 11.5, whiteSpace: 'nowrap', cursor: onAction ? 'pointer' : 'default' }, disabled: !onAction, onClick: () => onAction?.(row, action), children: action.label }, `open${i}`))
  // Right-click menu: Open session / Open card / Open dependency. Absent SDK menu (older host) = no menu.
  const withMenu = (row, element) => {
    const { ContextMenu, ContextMenuTrigger, ContextMenuContent, ContextMenuItem } = sdk
    if (!onAction || !ContextMenu || !ContextMenuTrigger || !ContextMenuContent || !ContextMenuItem) return element
    const items = rowMenuItems(row, currentSession)
    if (!items.some(item => item.action)) return element
    return jsxs(ContextMenu, { children: [
      jsx(ContextMenuTrigger, { asChild: true, children: element }),
      jsx(ContextMenuContent, { 'data-row-menu': row.key, children: items.map(item => jsx(ContextMenuItem, {
        'data-row-menu-item': item.key, disabled: !item.action, onSelect: () => item.action && onAction(row, item.action), children: item.label }, item.key)) })
    ] }, row.key)
  }
  const askRow = (row, hidden = false) => {
    const bound = boundAsk(row)
    if (bound && !hidden) drawn[bound] = row.request_revision
    const status = decisionStatus(row)
    const enabled = option => !!onChoose && !!row.request_id && !!option.choice_id && row.actions.some(a => a.kind === 'decide' && a.owner && a.request_id === row.request_id && a.revision === row.request_revision) && !status?.locked
    const decision = row.options.length > 0
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-ask-row': row.source, 'data-ask-binding': bound || undefined,
      style: { border: '1px solid var(--border)', borderLeft: `3px solid ${SECTION_COLOR.needs_you}`, borderRadius: 8, padding: '10px 12px', marginBottom: 8, minWidth: 0, display: 'grid', gap: 8 }, children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 8, minWidth: 0 }, children: [
        jsx('span', { 'data-ask-kind': '', style: { fontSize: 10.5, fontWeight: 700, letterSpacing: 0.5, textTransform: 'uppercase', color: ALERT_TEXT, whiteSpace: 'nowrap' }, children: row.kind === 'overdue' ? 'Parked too long · decide' : decision ? 'Needs your decision' : 'Needs you' }),
        // The card id is a link that opens the card, never text to retype.
        row.id && (row.source === 'card' && ownCard(row) && onAction
          ? jsx('button', { type: 'button', 'data-ask-card': '', 'data-card-link': '', title: 'Open card', onClick: () => onAction(row, ownCard(row)), style: { ...askLinkBtn, marginLeft: 'auto', fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.id })
          : jsx('span', { 'data-ask-card': '', style: { ...muted, marginLeft: 'auto', fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.source === 'card' ? row.id : 'question' }))
      ] }),
      jsx('strong', { 'data-ask-title': '', style: { fontWeight: 600, fontSize: 14, lineHeight: 1.35, overflowWrap: 'anywhere', marginTop: -4 }, children: plain(row.title) || row.id }),
      row.detail && jsx('div', { style: { ...modelSmall, ...muted }, children: row.detail }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text }),
      row.situation && jsx('div', { 'data-ask-situation': '', title: row.situation, style: { ...modelSmall, fontSize: 12.5, ...clamp(3) }, children: row.situation }),
      decision && jsx('div', { 'data-ask-options': '', style: { display: 'grid', gap: 6 }, children: row.options.map(option => {
        const rec = !!option.recommended, on = enabled(option)
        return jsxs('button', { type: 'button', 'data-choice-letter': option.letter, ...(rec ? { 'data-recommended-row': '' } : {}), disabled: !on,
          'aria-label': `Choose option ${option.letter}: ${option.name}`, onClick: () => onChoose?.(row, option),
          style: { textAlign: 'left', font: 'inherit', color: 'inherit', border: `1px solid ${rec ? ACCENT_FILL : 'var(--border)'}`, borderRadius: 6, padding: '8px 10px',
            background: rec ? `color-mix(in srgb, ${ACCENT_FILL} 9%, transparent)` : 'transparent', display: 'grid', gridTemplateColumns: '22px minmax(0,1fr) auto', columnGap: 10, alignItems: 'start', cursor: on ? 'pointer' : 'default', minWidth: 0 }, children: [
          jsx('span', { 'data-option-badge': '', 'aria-hidden': true, style: { width: 22, height: 22, borderRadius: 999, display: 'grid', placeItems: 'center', fontSize: 11.5, fontWeight: 700, background: rec ? ACCENT_FILL : 'color-mix(in srgb, var(--foreground) 12%, transparent)', color: rec ? '#fff' : 'var(--foreground)' }, children: option.letter }),
          jsxs('span', { style: { minWidth: 0 }, children: [
            jsxs('span', { style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }, children: [
              jsx('strong', { 'data-option-label': '', style: { fontWeight: 600, fontSize: 13 }, children: option.name }),
              rec && jsx('span', { style: pill(ACCENT_TEXT), children: 'Recommended' })
            ] }),
            jsx('span', { 'data-option-detail': '', title: option.detail, style: { display: 'block', fontSize: 12, lineHeight: 1.45, marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: 'var(--muted-foreground)' }, children: option.detail }),
            rec && option.reason && jsx('span', { 'data-option-reason': '', style: { display: 'block', fontSize: 12, lineHeight: 1.45, marginTop: 3, color: ACCENT_TEXT }, children: `Why: ${option.reason}` })
          ] }),
          jsx('span', { 'aria-hidden': true, style: { ...ghostBtn, alignSelf: 'center', display: 'inline-flex', alignItems: 'center', ...(rec ? { background: ACCENT_FILL, borderColor: ACCENT_FILL, color: '#fff', fontWeight: 600 } : {}) }, children: `Choose ${option.letter}` })
        ] }, option.letter)
      }) }),
      row.only_you && jsx('div', { 'data-ask-only-you': '', style: { ...modelSmall, ...muted }, children: row.only_you }),
      row.source === 'card' && !row.request_id && decision && jsx('div', { role: 'status', style: { ...muted, fontSize: 11 }, children: 'Answer unavailable until the exact owner ask is mirrored. Open the card for details.' }),
      status?.text && jsx('div', { role: 'status', style: { ...modelSmall, color: status.locked ? 'var(--foreground)' : ALERT_TEXT }, children: status.text }),
      status?.locked && onCheck && jsx('button', { type: 'button', style: { ...ghostBtn, justifySelf: 'start', cursor: 'pointer' }, onClick: () => onCheck(row), children: status.retry ? 'Retry decision' : 'Check status' }),
      (row.details?.length > 0 || row.actions.some(a => a.kind === 'open_card')) && jsxs('div', { style: { display: 'flex', alignItems: 'flex-start', gap: 12, minWidth: 0 }, children: [
        details(row), ...openLinks(row)
      ] })
    ] }, row.key))
  }
  // Structured waits never parse the compatibility prose; it remains available in the tooltip.
  const waitingRow = row => {
    const b = row.blocker, own = ownCard(row), title = plain(row.title) || row.id
    const historical = !!b.last_known
    const color = historical ? 'var(--muted-foreground)' : b.kind === 'YOU' ? ALERT_TEXT : b.kind === 'DEPLOY' ? DEPLOY_COLOR
      : ['AGENT', 'RUNNING'].includes(b.kind) ? SECTION_COLOR.running : ['CI', 'PR', 'TIMER', 'CARD'].includes(b.kind) ? DELIVERY_COLOR : SECTION_COLOR.waiting
    const statusColor = historical ? color : ({failed: ALERT_TEXT, overdue: ALERT_TEXT, passed: SECTION_COLOR.ready, succeeded: SECTION_COLOR.ready, merged: SECTION_COLOR.ready, approved: SECTION_COLOR.ready}[b.status?.word] || color)
    const displayNow = historical && Number.isFinite(model.freshness?.computed_at) && model.freshness.computed_at <= now ? model.freshness.computed_at : now
    const age = timestamp => Number.isFinite(timestamp) && timestamp > 0 && timestamp <= now
      ? formatClockText([{ timestamp, format: 'elapsed' }], displayNow) : '—'
    const status = b.status || {}, statusText = status.clock_text?.text
      ? formatClockText(status.clock_text.text, displayNow) : status.text || null
    const hover = [title, row.detail, ...(row.details || [])].filter(Boolean).join('\n')
    const url = /^https?:\/\//.test(str(b.url)) ? b.url : null
    const action = url && ((row.actions || []).find(a => a.kind === 'open_url' && a.url === url) || {kind: 'open_url', url, label: 'Open blocker'})
    const token = { minWidth: 0, overflowWrap: 'anywhere' }
    const checks = b.checks
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '', 'data-waiting-row': b.kind,
      'data-last-known': historical ? '' : undefined, title: hover,
      style: { display: 'grid', gridTemplateColumns: '12px minmax(0,1fr) 64px', columnGap: 8, rowGap: 2, alignItems: 'start', padding: '3px 4px', fontSize: 13, minWidth: 0 }, children: [
      jsx('span', { 'aria-hidden': true, 'data-row-pip': 'waiting', 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': waitCategory(row) || undefined,
        ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: () => onAction?.(row, own) } : {}),
        style: { ...box('waiting', row), ...(historical ? { border: `1.5px dashed ${waitColor(row)}` } : {}), justifySelf: 'center', marginTop: 5, ...(own && onAction ? {cursor: 'pointer'} : {}) } }),
      jsx('strong', { 'data-ask-title': '', title: hover, style: { minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title }),
      jsxs('span', { 'data-wait-age': '', style: { gridColumn: 3, gridRow: '1 / 3', textAlign: 'right', color: historical ? 'var(--muted-foreground)' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums', fontSize: 13, minWidth: 0 }, children: [
        jsx('span', { style: {display: 'block'}, children: age(b.kind === 'RUNNING' ? status.since : row.waiting_since) }),
        jsx('span', { style: {display: 'block', fontSize: 10.5, ...muted}, children: b.kind === 'RUNNING' ? 'running' : 'waiting' })] }),
      jsxs('div', { 'data-row-detail': '', 'data-blocker-line': '', style: { ...muted, gridColumn: 2, gridRow: 2, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '3px 7px', minWidth: 0, fontVariantNumeric: 'tabular-nums' }, children: [
        jsx('span', { 'data-blocker-kind': '', style: {fontSize: 10, fontWeight: 600, color, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px'}, children: b.kind }),
        jsx('span', { 'data-blocker-target': '', style: token, children: b.target?.label }),
        jsxs('span', { 'data-blocker-status': '', style: {...token, display: 'inline-flex', alignItems: 'baseline', flexWrap: 'wrap', gap: 4}, children: [
          jsx('span', { 'data-blocker-dot': historical ? 'hollow' : 'solid', 'aria-hidden': true, style: {display: 'inline-block', width: 6, height: 6, borderRadius: '50%', border: `1px solid ${statusColor}`, background: historical ? 'transparent' : statusColor, flex: 'none'}, children: null }),
          jsx('span', { children: statusText || status.word || 'unknown' }),
          !statusText && Number.isFinite(status.since) && jsx('span', { 'data-blocker-age': '', style: {color}, children: age(status.since) })] }),
        checks && jsxs('span', { 'data-blocker-checks': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: 4}, children: [
          jsx('span', { 'data-check-meter': '', role: 'img', 'aria-label': `${checks.passed} passed, ${checks.failed} failed, ${checks.running} running of ${checks.total} checks`, style: {display: 'inline-flex', flexWrap: 'wrap', gap: 2, maxWidth: '100%'}, children: Array.from({length: Math.min(40, Math.max(0, checks.total))}, (_, i) => {
            const n = i * Math.max(1, checks.total) / Math.min(40, Math.max(1, checks.total))
            return jsx('span', { 'aria-hidden': true, style: {width: 5, height: 8, borderRadius: 1, background: n < checks.passed ? SECTION_COLOR.ready : n < checks.passed + checks.failed ? ALERT_TEXT : n < checks.passed + checks.failed + checks.running ? DELIVERY_COLOR : 'var(--border, #30363d)'} }, i)
          }) }),
          jsx('span', {children: `${checks.passed}/${checks.total}`}),
          checks.failed > 0 && jsx('span', {style: {color: ALERT_TEXT}, children: `· ${checks.failed} failed`})] }),
        b.then && jsxs('span', { 'data-blocker-then': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', gap: 5}, children: [
          jsx('span', {children: '→'}),
          jsx('span', {style: {fontSize: 10, fontWeight: 600, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px'}, children: b.then.kind}),
          jsx('span', {style: token, children: b.then.label}),
          b.then.status?.word && jsx('span', { 'data-blocker-leaf-status': '', children: b.then.status.clock_text?.text ? formatClockText(b.then.status.clock_text.text, displayNow) : b.then.status.word })] }),
        action && jsx('button', { type: 'button', 'data-open-url': '', 'data-blocker-link': '', title: url, 'aria-label': 'Open blocker', disabled: !onAction,
          style: {...askLinkBtn, fontSize: 12}, onClick: () => onAction?.(row, action), children: '↗' })] }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, gridColumn: '2 / 4', overflowWrap: 'anywhere' }, children: row.decision.text })
    ] }, row.key))
  }
  // Every other section: one compact line per row — state box, title, short detail; details/open on the right.
  // In progress keeps the old one-line shape: title, then where · model · how long right-aligned beside it.
  const lineRow = (row, section) => {
    if (section === 'waiting' && row.blocker) return waitingRow(row)
    // A finished row is already under "Done": its own `done`/`archived` label says nothing.
    const detail = section === 'done' && /^(done|archived)$/i.test(str(row.detail).trim()) ? '' : str(row.detail)
    // One line per row: title left, detail right. Only Stuck keeps its (orange) reason on a line of its own.
    const inline = (section !== 'stuck' || row.attention === 'triage_overdue') && !!detail
    const compact = section === 'waiting' || section === 'ready'
    const title = plain(row.title) || row.id
    const own = ownCard(row)
    const eta = section === 'waiting' && deliveryWait(row) && renderWaitEta({ ...row.wait_eta, wait_kind: row.wait_kind }, now,
      own ? { 'data-open-own-card': '', onDoubleClick: () => onAction?.(row, own) } : {})
    // The backend names the word of the detail that opens a link (`inline: "CI"`): that word is the link, no button.
    const word = action => {
      const w = str(action.inline).replace(/[^A-Za-z0-9 ]/g, '')
      const m = w && new RegExp(`(^|[^A-Za-z0-9_])(${w})(?![A-Za-z0-9_])`).exec(detail)
      return m ? { index: m.index + m[1].length, text: m[2] } : null
    }
    const linked = row.actions.find(action => action.kind === 'open_url' && /^https?:\/\//.test(str(action.url)) && word(action))
    const hit = linked && word(linked)
    const detailText = hit ? [detail.slice(0, hit.index),
      jsx('button', { type: 'button', 'data-open-url': '', 'data-inline-link': '', title: linked.label, disabled: !onAction, onClick: () => onAction?.(row, linked),
        style: { ...askLinkBtn, fontSize: 'inherit', padding: 0, cursor: onAction ? 'pointer' : 'default' }, children: hit.text }, 'inline'),
      detail.slice(hit.index + hit.text.length)] : detail
    const hover = [title, ...(row.details || [])].join('\n')
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '',
      style: { display: 'grid', gridTemplateColumns: '12px minmax(0,1fr) auto', columnGap: 8, alignItems: 'start', padding: '3px 4px', fontSize: 13, minWidth: 0 }, children: [
      // The state box always draws (light blue for CI/clock, purple for deploy): the ETA readout sits at the far
      // right of a wide panel, so dropping the box left a delivery wait with no colour at all.
      jsx('span', { 'aria-hidden': true, 'data-row-pip': section, 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': (section === 'waiting' && waitCategory(row)) || undefined, ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: () => onAction?.(row, own) } : {}),
        style: { ...box(section, row), justifySelf: 'center', marginTop: 5, ...(own && onAction ? { cursor: 'pointer' } : {}) } }),
      jsxs('div', { style: { minWidth: 0 }, children: [
        jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 10, minWidth: 0, flexWrap: 'wrap', rowGap: 1 }, children: [
          jsx('strong', { 'data-ask-title': '', title: hover, style: { flex: 1, minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title }),
          inline && jsx('span', { 'data-row-detail': '', 'data-run-meta': '', title: row.details?.join('\n') || detail,
            // Runtime ends in an elapsed clock. An unshrinkable metadata line
            // can extend past the clipped panel even though its DOM text exists.
            // Wrap the entire detail when necessary; never ellipsize its clock.
            style: { ...muted, flex: '0 1 auto', ...(compact ? { maxWidth: '60%', overflow: 'hidden', textOverflow: 'ellipsis' } : { maxWidth: '100%', overflowWrap: 'anywhere' }), whiteSpace: compact ? 'nowrap' : 'normal', ...(section === 'waiting' || row.attention === 'triage_overdue' ? { flex: '0 0 100%', maxWidth: '100%', overflow: 'visible', whiteSpace: 'normal', overflowWrap: 'anywhere' } : {}), fontVariantNumeric: 'tabular-nums', ...(row.quiet ? { color: SECTION_COLOR.stuck } : {}) }, children: detailText })
        ] }),
        !inline && detail && jsx('div', { 'data-row-detail': '', style: { ...muted, overflowWrap: 'anywhere', ...(section === 'stuck' ? { color: SECTION_COLOR.stuck } : {}) }, children: detail }),
        // An answered ask: one status line on its own card ("Done · delivers when this turn ends"); gone once delivered.
        row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text })
      ] }),
      jsxs('span', { style: { display: 'flex', gap: 8, paddingTop: 2 }, children: [eta, ...openLinks(row, own, hit ? linked : null)] })
    ] }, row.key))
  }
  // The backend owns parent/depth. Keep classification/counts on the original
  // section while drawing each row only once, beneath its published parent.
  const entries = MODEL_SECTIONS.flatMap(([section]) => model.sections[section].map(row => ({ row, section })))
  const nodes = new Map(entries.map(entry => [entry.row.key, entry]))
  for (const row of model.groups || []) nodes.set(row.key, { row, section: row.section || 'waiting' })
  const children = new Map()
  for (const entry of entries) {
    const parent = entry.row.parent
    if (parent && nodes.has(parent)) children.set(parent, [...(children.get(parent) || []), entry])
  }
  // Rows under the closed "done" disclosure are not visibly drawn: they never count as presented asks.
  const drawTree = ({ row: raw, section }, visited = new Set(), hidden = section === 'done') => {
    if (visited.has(raw.key)) return null
    const row = clockRow(raw, now)
    if (raw.parent && nodes.has(raw.parent) && typeof row.nested_detail === 'string') row.detail = row.nested_detail
    const next = new Set([...visited, raw.key])
    return jsxs('div', { 'data-tree-node': row.key, 'data-tree-depth': row.depth || 0,
      'data-tree-parent': row.parent || undefined, children: [
      (section === 'needs_you' && row.kind !== 'blocker') || row.kind === 'overdue' ? askRow(row, hidden) : lineRow(row, section),
      children.has(row.key) && jsx('div', { 'data-tree-guide': '', style: {
        // Desktop publishes --dt-border, not the legacy --border alias. Keep
        // geometry independent of color resolution so missing tokens cannot erase guides.
        marginLeft: 9, paddingLeft: 15, borderLeftWidth: 1, borderLeftStyle: 'solid',
        borderLeftColor: 'var(--dt-border, var(--border, #768390))', minWidth: 0
      }, children: children.get(row.key).map(child => drawTree(child, next, hidden)) })
    ] }, row.key)
  }
  const roots = new Map(MODEL_SECTIONS.map(([section]) => [section, []]))
  const placedGroups = new Set()
  for (const entry of entries) {
    if (!entry.row.parent || !nodes.has(entry.row.parent)) roots.get(entry.section).push(entry)
    else {
      const parent = nodes.get(entry.row.parent)
      if (parent.row.kind === 'blocker' && !placedGroups.has(parent.row.key)) {
        roots.get(entry.section).push(parent)
        placedGroups.add(parent.row.key)
      }
    }
  }
  return jsxs('section', { 'data-session-state-rev': model.revision, 'data-session-panel': '', 'data-hub-model': model.revision, 'aria-label': 'Session status',
    'data-collapsed': collapsed ? '' : undefined,
    // The frame never scrolls; only its body does, so the header (and its collapse control) stays reachable however
    // many rows and companion decisions the body holds.
    style: { ...frameStyle, padding: collapsed ? '6px 12px 4px' : '6px 12px 8px' }, children: [
    jsx('style', { 'data-panel-css': '', children: PANEL_CSS }),
    jsxs('header', { 'data-panel-header': '', style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12, lineHeight: '18px', minWidth: 0, flexShrink: 0 }, children: [
      // The caret minimizes the panel to this header line; a new ask or stuck item reopens it.
      jsxs(onToggle ? 'button' : 'span', { ...(onToggle ? { type: 'button', 'data-panel-toggle': '', 'aria-expanded': !collapsed,
          'aria-label': collapsed ? 'Expand session status' : 'Collapse session status',
          title: collapsed ? 'Expand' : 'Collapse (reopens when something new needs you or gets stuck)', onClick: onToggle } : {}),
        style: { display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--muted-foreground)', background: 'transparent', border: 0, padding: 0, font: 'inherit', cursor: onToggle ? 'pointer' : 'default' }, children: [
        onToggle && jsx('span', { 'aria-hidden': true, 'data-panel-caret': '', style: { display: 'inline-block', width: 10, fontSize: 10, transform: collapsed ? 'rotate(-90deg)' : 'none', transition: 'transform 120ms' }, children: '\u25be' }),
        jsx('span', { 'aria-hidden': true, 'data-panel-status-stripe': stripe, 'data-panel-status-revision': status?.revision,
          style: { width: 7, height: 7, borderRadius: '50%', background: statusColor } }),
        jsx('span', { children: 'This session' })
      ] }),
      jsx('span', { 'data-session-status': '', title: STATE_LABEL[state] || state, style: { color: statusColor }, children: label }),
      jsx('span', { 'data-panel-freshness': '', title: dated ? `Source snapshot ${ageText} old` : 'Source snapshot age unavailable', style: { ...muted, marginLeft: 'auto', fontSize: 11 }, children: dated ? `data ${Math.floor(freshness.age / 60)}m old` : 'data age unknown' }),
      // Header counts are numbered card squares (the Desktop's shared look); the section words are the tooltip.
      ...model.header.pips.map((pip, i) => jsx('span', { 'data-model-pip': pip.section, 'data-pip-category': pipCategory(pip), title: `${pip.count} ${pip.label}`, 'aria-label': `${pip.count} ${pip.label}`,
        style: { display: 'inline-flex' }, children: jsx(CountSquare, { category: pipCategory(pip), count: pip.count }) }, i)),
      // Counts are the hub's values, not row lengths, even if a test deliberately makes them disagree.
      ...MODEL_SECTIONS.map(([section]) => jsx('span', { 'data-model-count': section, hidden: true, children: model.header.counts[section] }, section))
    ] }),
    // Collapsing removes the rows and every ask the header still counts. The body itself stays visible: what the
    // header does not count (delivery Check status / Retry, an ask the model omits, a queue error) is drawn by the
    // companion and must not disappear behind a quiet header.
    jsxs('div', { 'data-panel-body': '', 'data-body-collapsed': collapsed ? '' : undefined, style: bodyStyle, children: [
    ...MODEL_SECTIONS.map(([section, label]) => {
      if (collapsed || !roots.get(section).length) return false
      const tally = new Map()
      if (section === 'waiting') for (const row of model.sections.waiting) if (row.blocker?.kind) tally.set(row.blocker.kind, (tally.get(row.blocker.kind) || 0) + 1)
      const tallyText = [...tally].map(([kind, count]) => `${count} ${{CARD: 'card', AGENT: 'agent decision', RUNNING: 'running'}[kind] || kind}`).join(' · ')
      const heading = jsx('h3', { 'data-section': section.replaceAll('_', '-'), style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: section === 'needs_you' ? ALERT_TEXT : section === 'stuck' ? SECTION_COLOR.stuck : 'var(--muted-foreground)' }, children: `${label} · ${model.header.counts[section]}${tallyText ? ` · ${tallyText}` : ''}` })
      const rows = roots.get(section).map(entry => drawTree(entry))
      // Finished history stays one click away (closed by default), as before the cutover.
      if (section === 'done') return jsxs('details', { 'data-model-section': section, style: { marginTop: 12 }, children: [
        jsx('summary', { style: { margin: '0 0 6px', listStylePosition: 'inside', color: 'var(--muted-foreground)' }, children: heading }), ...rows
      ] }, section)
      return jsxs('div', { 'data-model-section': section, children: [jsx('div', { style: { margin: '12px 0 6px' }, children: heading }), ...rows] }, section)
    }),
    // Evaluated after the sections above (array order), so `drawn` holds exactly the asks this render drew.
    companion?.({ state: 'presented', collapsed: !!collapsed, drawn: collapsed ? {} : { ...drawn }, counted: modelAsks(model) }) || null
    ] })
  ] })
}

const MODEL_INTENT_PREFIX = 'hermes.sessionPanel.sessionStateAction.v2:'
const LEGACY_INTENT_PREFIX = 'hermes.sessionPanel.decision.v1:'
const modelDecisionKey = row => JSON.stringify([row.actions.find(a => a.kind === 'decide')?.owner, row.request_id, row.request_revision])
const modelDecisions = new Map()
export const resetDecisionForTests = () => modelDecisions.clear()
export const decisionPresentation = model => model
export function modelDecisionStatus(row) {
  const key = modelDecisionKey(row)
  if (modelDecisions.has(key)) return modelDecisions.get(key)
  try {
    if (window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || window.localStorage.getItem(LEGACY_INTENT_PREFIX + key))
      return {locked:true,text:'Decision outcome unknown. Check status before choosing again.'}
  } catch { return {locked:true,text:'Decision history unavailable. No new choice can be submitted.'} }
  return null
}
/** The existing fenced decision adapter is reached only through the shared action endpoint. */
export async function chooseModelOption(row, option, route) {
  const key = modelDecisionKey(row)
  if (modelDecisionStatus(row)?.locked) return
  const view = canonicalView(route), action = row.actions.find(a => a.kind === 'decide')
  const card = Object.values(view?.object.cards || {}).find(c => c.view.key === row.key)
  if (!card || !action?.owner || action.request_id !== row.request_id || action.revision !== row.request_revision || !option.choice_id || !sdk.sessionState?.act) throw Error('No canonical decision binding')
  // The caller may retain an older row across a push. Bind to the current
  // publication, not merely a self-consistent caller-provided action.
  const current = Object.values(view.object.sections).flat().find(r => r.key === row.key) ||
    view.object.groups?.find(r => r.key === row.key)
  const binding = current?.actions?.find(a => a.kind === 'decide')
  if (!binding || current.request_id !== row.request_id || current.request_revision !== row.request_revision ||
      binding.request_id !== action.request_id || binding.revision !== action.revision ||
      JSON.stringify(binding.owner) !== JSON.stringify(action.owner) ||
      JSON.stringify(binding.admission) !== JSON.stringify(action.admission) ||
      !current.options?.some(o => o.choice_id === option.choice_id)) throw Error('The canonical decision binding changed')
  const choice = binding.admission?.choices?.find(c => c.id === option.choice_id)
  if (!choice || action.admission.state !== 'open' || action.admission.resolved || !['approve','answer','decline'].includes(choice.effect) ||
      (['approve','answer'].includes(choice.effect) && !action.admission.scope_complete) || choice.id === 'answer-text') throw Error('This choice requires the complete scope or text in the decision queue.')
  const request = {action:'answer',session_id:route.session,card:card.key,episode:card.block_episode,
    request_id:row.request_id,request_revision:row.request_revision,choice_id:option.choice_id,
    request_owner:action.owner,idempotency_key:globalThis.crypto.randomUUID()}
  window.localStorage.setItem(MODEL_INTENT_PREFIX + key,JSON.stringify({route,request}))
  return submitCanonicalDecision(row,route,request)
}
async function submitCanonicalDecision(row,route,request) {
  const key = modelDecisionKey(row)
  modelDecisions.set(key,{locked:true,text:'Resolving…'}); modelChanged()
  try {
    const object = await sdk.sessionState.act({connectionId:route.connectionId,profile:route.profile},request)
    const receipt = object.resolutions.find(r => r.request_id === request.request_id && r.card === request.card && r.episode === request.episode)
    modelDecisions.set(key,{locked:true,text:receipt?.delivery === 'committed' ? 'Decision delivered.' : 'Decision recorded; delivery pending. Check status.'})
  } catch(e) {
    // A lost response never authorizes another choice/key. Check replays the same fenced operation.
    modelDecisions.set(key,{locked:true,text:`Outcome unknown: ${e.message}. Check status before choosing again.`})
  }
  modelChanged()
}
export async function checkModelDecision(row) {
  const key = modelDecisionKey(row)
  try {
    const intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
    if (intent) return submitCanonicalDecision(row,intent.route,intent.request)
    const legacy = JSON.parse(window.localStorage.getItem(LEGACY_INTENT_PREFIX + key) || 'null')
    if (!legacy) return
    const owner = row.actions.find(a => a.kind === 'decide')?.owner
    if (JSON.stringify(legacy.owner) !== JSON.stringify(owner) || legacy.requestId !== row.request_id ||
        legacy.decision?.expectedRevision !== row.request_revision || !legacy.route?.connectionId ||
        legacy.route.profile !== owner.profile || legacy.route.session !== owner.storedSessionId || !legacy.decision?.idempotencyKey)
      throw Error('The retained decision owner does not match this question.')
    // Read-only recovery of pre-cutover operations. Never repost under a new provenance/key.
    const query = `?session=${encodeURIComponent(legacy.route.session)}&idempotencyKey=${encodeURIComponent(legacy.decision.idempotencyKey)}`
    const data = await window.hermesDesktop.api({...legacy.route,path:`/api/plugins/user-steps/operations${query}`,timeoutMs:10000})
    const operation = data?.operation
    if (!operation || operation.requestId !== row.request_id || operation.idempotencyKey !== legacy.decision.idempotencyKey ||
        (operation.owner && JSON.stringify(operation.owner) !== JSON.stringify(owner))) throw Error('No matching earlier operation receipt is available yet.')
    modelDecisions.set(key,{locked:true,text:`Earlier decision delivery: ${operation.dispatchState || operation.state || 'unknown'}.`})
  } catch(e) { modelDecisions.set(key,{locked:true,text:`Decision outcome unknown: ${e.message}. No new choice submitted.`}) }
  modelChanged()
}
/** Open the chat that owns a card, on that card's gateway (a remote gateway gets an explicit owner route). */
export async function openSessionAction(action, panel = panelRoute()) {
  const t = action?.target
  if (!str(t?.session) || typeof host.openSession !== 'function') return false
  const profile = str(t.profile) || 'default'
  const connectionId = t.gateway ? tasksBridge()?.connectionForHubGateway?.(t.gateway) : panel.connectionId
  if (!connectionId) { host.notify?.({ kind: 'error', message: 'The gateway that holds this session is not connected.' }); return false }
  let kind = null
  try { kind = (host.state?.gateways?.get?.() || []).find(g => g?.id === connectionId)?.kind || null } catch {}
  const route = { connectionId, mode: kind === 'local' ? 'local' : 'remote', profile, targetProfile: profile }
  try { await host.openSession(str(t.session), { route }); return true }
  catch (e) { host.notify?.({ kind: 'error', message: `Couldn’t open session: ${e?.message || e}` }); return false }
}
/** Open an http(s) link from a row (CI run, PR) with the OS handler; never a navigation of the Desktop window. */
export async function openUrl(url) {
  if (!/^https?:\/\//.test(str(url))) return false
  try { if (await osApi?.openExternal?.(url)) return true } catch {}
  try { if (typeof window !== 'undefined' && window.open?.(url, '_blank', 'noopener')) return true } catch {}
  host.notify?.({ kind: 'error', message: `Couldn’t open ${url}` })
  return false
}
/** True while the focused chat's cached hub model carries the one status line for this answered request, so the
 *  decision queue (user-steps) stays silent about it. */
export function showsDecision(requestId, route = panelRoute()) {
  const model = cachedModel(route)
  return !!requestId && !!model && MODEL_SECTIONS.some(([section]) => model.sections[section].some(row => row.decision?.request_id === requestId))
}
export function PendingModel({ waiting, onRetry }) {
  return jsxs('div', { 'data-hub-model-pending': '', role: 'status', children: [
    waiting ? 'Loading session status…' : 'Session status is taking longer than usual. ',
    !waiting && jsx('button', { type: 'button', onClick: onRetry, children: 'Retry' })
  ] })
}
// Each mounted panel owns a short lease; sidebar registrations are not visibility.
// Scopes whose mounted Panel hosts the user-steps decision companion in its body (user-steps reads this to decide
// whether its "panel missing" error applies).
const hostedScopes = new Map()
const hostingChanged = () => { try { window.dispatchEvent?.(new window.Event('hermes:session-panel-hosting')) } catch {} }
/** A mounted panel replaces legacy progress even while its model is loading or unavailable.
 * Never use this presentation predicate as decision or data authority. */
export function ownsProgress(route) {
  const own = panelRoute()
  return !!route?.connectionId && route.connectionId === own.connectionId && !!route.session && route.session === own.session &&
    (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** Whether a mounted Panel hosts the companion for the focused chat. The connection comes from this plugin's own
 * route (one source); the caller's session and profile must still be the focused ones. */
export function hostsQueue(route) {
  const own = panelRoute()
  return !!route?.session && route.session === own.session && (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** The user-steps companion inside the panel body. Read at every render (the panel ticks each second), so a
 *  late-registered or hot-reloaded user-steps attaches without a reload; keyed by version, so exactly one mounts. */
export function companionFor(coverage) {
  const us = typeof window !== 'undefined' ? window.__userSteps : null
  return typeof us?.ActionQueue === 'function' ? jsx(us.ActionQueue, { coverage }, `user-steps:${str(us.version)}`) : null
}
export function Panel() {
  const [, tick] = useState(0)
  const [process, setProcess] = useState(null)
  useValue(host.state.focusedStoredSessionId)
  useValue(host.state.focusedSessionOwner || host.state.connectionId)
  useValue(host.state.connectionId)
  useValue(host.state.profile || host.state.connectionId)
  const route = panelRoute(), scope = routeKey(route)
  useEffect(() => setProcess(null), [scope])
  useEffect(() => {
    if (!route.session) return
    hostedScopes.set(scope, (hostedScopes.get(scope) || 0) + 1); hostingChanged()
    return () => { const n = (hostedScopes.get(scope) || 1) - 1; if (n > 0) hostedScopes.set(scope, n); else hostedScopes.delete(scope); hostingChanged() }
  }, [scope])
  useEffect(() => {
    if (typeof window === 'undefined') return
    const fn = () => tick(v => v + 1)
    window.addEventListener?.('hermes:user-steps-changed', fn)
    return () => window.removeEventListener?.('hermes:user-steps-changed', fn)
  }, [])
  useEffect(() => { const fn = () => tick(v => v + 1); modelSubs.add(fn); return () => modelSubs.delete(fn) }, [])
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) tick(v => v + 1) }, 1000)
    return () => clearInterval(timer)
  }, [])
  useValue(sdk.sessionState?.scopes || host.state.connectionId)
  useValue(sdk.sessionState?.actions || host.state.connectionId)
  const model = cachedModel(route)
  if (!route.session) return null
  if (!sdk.sessionState?.view) return bodyFrame(jsx('div',{role:'alert',children:'SessionState requires a newer Desktop build.'}),companionFor(emptyCoverage('unsupported')))
  if (!model) return bodyFrame(jsx('div',{role:'status','data-session-state-unknown':'',children:'Session status unknown; waiting for the canonical gateway publication.'}),companionFor(emptyCoverage('loading')))
  const collapsed = isCollapsed(model, readCollapsed(scope))
  const panel = renderModel(model, {
    companion: companionFor,
    // Cold/legacy cache has no source clock: absence of a heartbeat is not a voucher.
    vouched: true,
    collapsed,
    currentSession: route.session,
    onToggle: () => { writeCollapsed(scope, collapsed ? null : attentionKeys(model)); tick(v => v + 1) },
    onChoose: (row, option) => void chooseModelOption(row, option, route).catch(e => host.notify?.({kind:'error',message:e.message})),
    decisionStatus: modelDecisionStatus, onCheck: row => void checkModelDecision(row),
    onAction: (row, action) => {
      if (action.kind === 'open_url') { void openUrl(action.url); return }
      if (action.kind === 'open_session') { void openSessionAction(action, route); return }
      if (action.kind === 'open_process') {
        try {
          if (typeof host.requestProfile !== 'function' || !sdk.Dialog) throw Error('Opening processes requires a newer Desktop build.')
          const target = Object.freeze({...action.target, title: row.title, detail: row.detail})
          const ownerRoute = processRoute(target, tasksBridge(), host.state?.gateways?.get?.())
          setProcess({target, route: ownerRoute, scope})
        } catch (e) { host.notify?.({kind: 'error', message: String(e?.message || e)}) }
        return
      }
      const t = action.target
      if (!t?.id) return
      const connectionId = t.gateway ? tasksBridge()?.connectionForHubGateway?.(t.gateway) : route.connectionId
      if (!connectionId) { host.notify?.({ kind: 'error', message: 'Card owner connection unavailable.' }); return }
      void tasksBridge()?.openTaskChip?.({ id: t.id, kind: 'kanban', gatewayId: t.gateway, profile: t.profile, board: t.board, connectionId })
    }
  })
  return jsxs('div', {children: [panel, process?.scope === scope && jsx(ProcessView, {
    target: process.target, route: process.route, onClose: () => setProcess(null)
  })]})
}

export default {
  id: ID,
  name: 'Session Panel',
  register(ctx) {
    osApi = ctx?.os || null
    if (typeof window !== 'undefined') window.__sessionPanel = { active: true, version: VERSION, covers, ownsProgress, feedVouches, feedIsLive, cachedModel, showsDecision, clockRow, hostsQueue }
    ctx.register({ id: 'panel', area: COMPOSER_AREAS.top, order: -30, render: () => jsx(Panel, {}) })
    return () => {
      if (typeof window !== 'undefined' && window.__sessionPanel?.version === VERSION) delete window.__sessionPanel
    }
  }
}
