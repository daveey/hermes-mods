// Split from session-panel/view.js: base
import * as sdk from '@hermes/plugin-sdk'
import { host } from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { cachedModel, feedPeek, feedVouches, panelRoute, resetProjectionForTests, validModel } from './aurora-projection.js'

const gwStr = v => (v == null ? '' : String(v))
const normGatewayName = v => gwStr(v).trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')

function hostNamesFromUrl(rawUrl) {
  try {
    const h = new URL(gwStr(rawUrl)).hostname.toLowerCase()
    if (!h || h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]') return []
    return [...new Set([normGatewayName(h.split('.')[0]), normGatewayName(h)].filter(Boolean))]
  } catch {
    return []
  }
}

function configuredGateways() {
  try {
    const rows = host.state?.gateways?.get?.()
    return Array.isArray(rows) ? rows.filter(x => x && x.id) : []
  } catch {
    return []
  }
}

function uniqueGatewayId(list, pred) {
  const hits = list.filter(pred)
  return hits.length === 1 ? hits[0].id : null
}

/** Registry connection id of a gateway name: delegates to Desktop core `host.resolveGateway` when available,
 *  falling back to matching Desktop's configured gateways on older builds. */
export function connectionForHubGateway(gateway, gateways) {
  const g = gwStr(gateway).trim()
  if (!g) return null
  if (typeof host?.resolveGateway === 'function') return host.resolveGateway(g, gateways)
  const rows = gateways === undefined ? configuredGateways() : gateways
  const list = Array.isArray(rows) ? rows.filter(x => x && x.id) : []
  if (!list.length) return null
  const low = g.toLowerCase()
  const slug = normGatewayName(g)
  const exactId = list.find(x => String(x.id).toLowerCase() === low)
  if (exactId) return exactId.id
  if (slug) {
    const slugId = uniqueGatewayId(list, x => normGatewayName(x.id) === slug)
    if (slugId) return slugId
    const byRegistry = uniqueGatewayId(list, x => normGatewayName(x.gateway) === slug)
    if (byRegistry) return byRegistry
    const byAlias = uniqueGatewayId(list, x => {
      const inline = [
        x.gateway, x.device, x.hostname,
        ...(Array.isArray(x.aliases) ? x.aliases : []),
        ...hostNamesFromUrl(x.url)
      ].flatMap(v => {
        const s = gwStr(v).trim()
        return s ? [normGatewayName(s.split('.')[0]), normGatewayName(s)] : []
      }).filter(Boolean)
      return new Set(inline).has(slug)
    })
    if (byAlias) return byAlias
  }
  const byExactLabel = uniqueGatewayId(list, x => gwStr(x.label).trim().toLowerCase() === low)
  if (byExactLabel) return byExactLabel
  if (slug) {
    const bySlugLabel = uniqueGatewayId(list, x => normGatewayName(x.label) === slug)
    if (bySlugLabel) return bySlugLabel
  }
  if (low === 'hub' || low === 'hermes-hub') {
    return list.find(x => x.id === 'hermes-hub')?.id ||
      uniqueGatewayId(list, x => x.kind !== 'local' && x.mode !== 'local' && x.id !== 'local' && /\bhub\b/i.test(`${x.id} ${x.label || ''} ${x.name || ''} ${x.host || ''}`))
  }
  if (low === 'local' || slug === 'this-device') {
    const loc = list.find(x => x.kind === 'local')
    return loc ? loc.id : null
  }
  return null
}

// A card on another gateway opens in the Kanban drawer on its owner.
export function openTaskChip(chip) {
  const open = typeof window !== 'undefined' ? window.__hermesKanbanOpenTask : null
  const gw = gwStr(chip?.gateway || chip?.gatewayId).trim()
  const connection = chip?.connectionId || (gw ? connectionForHubGateway(gw) : null)
  if (typeof open !== 'function' || !connection || !chip?.profile || !open.supportsQualifiedOwners) return false
  return open(chip.id, chip.board, connection, chip.profile) !== false
}

// Runtime data imports are static and plugin-local; the viewer stays presentation-only.
/** Resolve once per explicit open. Never fall back to the active backend for a named owner. */
export function processRoute(target, gateways, resolveConnection = connectionForHubGateway) {
  if (!target?.id || !target.session || !target.gateway || !target.profile) throw Error('Process owner is unavailable.')
  const connectionId = typeof resolveConnection === 'function' ? resolveConnection(target.gateway, gateways) : connectionForHubGateway(target.gateway, gateways)
  const list = gateways === undefined ? host.state?.gateways?.get?.() : gateways
  const gateway = list?.find(g => g?.id === connectionId)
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
    jsxs(DialogContent, {'data-process-view': target.id, 'data-selectable-text': 'true', style: {userSelect: 'text', WebkitUserSelect: 'text'}, children: [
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
export const ID = 'session-panel'
export const VERSION = 'session-panel-v33-modern-asks'
export const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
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
export const setOsApi = os => { osApi = os }
export const getOsApi = () => osApi
export const log = (...a) => console.info(`[${ID}]`, ...a)
export const clamp = n => ({ display: '-webkit-box', WebkitLineClamp: n, WebkitBoxOrient: 'vertical', overflow: 'hidden' })
export const pill = color => ({ fontSize: 10, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', color, border: '1px solid currentColor', borderRadius: 999, padding: '1px 6px', whiteSpace: 'nowrap' })
export const askLinkBtn = { background: 'none', border: 0, padding: 0, font: 'inherit', fontSize: 12, color: 'light-dark(#0969da, #58a6ff)', cursor: 'pointer' }
// Presentation-only receipt overlay. Never mutate the canonical cached model or
// infer executor state from a recorded choice. Exact source/owner/revision fences
// keep an unrelated ask (including another gateway's identical id) untouched.
export const provisionalDecisions = new Map()
export const modelApi = (path, opts) => window.hermesDesktop.api({ path, timeoutMs: 10_000, ...opts })
export const resetFeedForTests = () => { resetProjectionForTests(); provisionalDecisions.clear() }

/** A focused chat painted from cache while its feed does not vouch for it (no pushes reach this window, or the
 *  gateway has not confirmed it) or its cached model is stale: read it once in the background. The paint never
 *  waits for this. */
export function feedReconcile(route) {
  const cached = route?.connectionId && route?.session ? cachedModel(route) : null
  if (!cached) return null
  const vouched = feedVouches(route)
  if (vouched && !modelFreshness(cached, { vouched }).stale) return null
  return feedPeek({ connectionId: route.connectionId, profile: route.profile || 'default', sessions: [route.session] })
}
// Hub PanelModel v1 presentation and owner-qualified decisions.
export const MODEL_SECTIONS = [
  ['needs_you', 'Needs you'], ['stuck', 'Stuck'], ['running', 'In progress'],
  ['waiting', 'Waiting'], ['ready', 'Ready'], ['done', 'Done']
]
export const modelSmall = { fontSize: 12, lineHeight: 1.5, overflowWrap: 'anywhere' }

// Palette and shapes carried over from the pre-hub panel so the cutover keeps the same look: one coloured box per
// state (header pips and row markers read as one legend), red-edged ask cards, accent-filled recommended option.
// Text colours keep >= 4.5:1 contrast on both themes via light-dark(); ACCENT_FILL carries white text.
export const SECTION_COLOR = { needs_you: '#f85149', stuck: '#f0883e', running: '#3b82f6', waiting: '#d29922', ready: '#3fb950', done: '#8b949e' }
// Light blue: work waiting on CI or a deploy (row `wait_kind`, status reason `linked_work_delivery`). Not amber
// (nothing is wrong) and not grey (something is actively producing the result).
export const DELIVERY_COLOR = '#38bdf8'
// Purple: merged work waiting for a hub deploy (`wait_kind` deploy), so it reads apart from CI/clock/card waits.
export const DEPLOY_COLOR = '#a371f7'
// Scheduled waits beyond 48 hours (or explicitly tagged deferred) render as DEFERRED instead of TIMER.
export const DEFERRED_THRESHOLD_S = 48 * 3600
const DEFERRED_REASON_RE = /\[deferred\b|\bdeferred\s+track\b/i
const parseEpochSeconds = v => {
  if (typeof v === 'number' && Number.isFinite(v) && v > 0) return v
  if (typeof v === 'string' && v.trim()) {
    const ms = Date.parse(v.trim())
    if (Number.isFinite(ms) && ms > 0) return ms / 1000
  }
  return null
}
export function isDirectlyDeferred(row, now = Date.now() / 1000) {
  if (!row || row.status === 'blocked') return false
  const b = row.blocker
  if (row.is_deferred === true || b?.is_deferred === true) return true
  const isScheduled = b?.kind === 'TIMER' || row.wait_kind === 'clock' || row.status === 'scheduled'
  if (!isScheduled) return false
  if (row.effectively_deferred === true || b?.effectively_deferred === true) return true
  const clockParts = b?.status?.clock_text?.text
  const clockDue = Array.isArray(clockParts)
    ? clockParts.find(p => p && typeof p === 'object' && p.format === 'remaining' && Number.isFinite(p.timestamp))?.timestamp
    : null
  const due = parseEpochSeconds(b?.kind === 'TIMER' ? b.status?.since : null)
    ?? parseEpochSeconds(row.scheduled_until)
    ?? parseEpochSeconds(clockDue)
  if (Number.isFinite(due) && Number.isFinite(now) && (due - now) > DEFERRED_THRESHOLD_S) return true
  const texts = [row.schedule_reason, b?.target?.label, row.detail, ...(Array.isArray(row.details) ? row.details : [])]
  return texts.some(t => typeof t === 'string' && DEFERRED_REASON_RE.test(t))
}
export function isDeferredWait(row, now = Date.now() / 1000) {
  if (!row) return false
  const b = row.blocker
  if (row.is_deferred === true || b?.is_deferred === true
    || row.effectively_deferred === true || b?.effectively_deferred === true) return true
  return isDirectlyDeferred(row, now)
}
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
export const ACCENT_TEXT = 'light-dark(#0969da, #58a6ff)'
export const ALERT_TEXT = 'light-dark(#cf222e, #ff7b72)'
export const ACCENT_FILL = '#0969da'
export const muted = { color: 'var(--muted-foreground)', fontSize: 12 }
export const box = (section, row) => ({ width: 9, height: 9, borderRadius: 2, boxSizing: 'border-box', flex: 'none',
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
export const sectionsPips = (sections, counts, sourcePips = []) => MODEL_SECTIONS.filter(([key]) => counts[key] > 0).flatMap(([section, label]) =>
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
export const ghostBtn = { minHeight: 26, padding: '2px 10px', borderRadius: 6, border: '1px solid var(--border)', background: 'transparent', color: 'var(--foreground)', font: 'inherit', fontSize: 12, whiteSpace: 'nowrap' }
export const PANEL_CSS = `[data-session-panel] [data-choice-letter]:not(:disabled):hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] [data-choice-letter][data-recommended-row]:not(:disabled):hover{background:color-mix(in srgb,${ACCENT_FILL} 15%,transparent)}
[data-session-panel] [data-choice-letter]:disabled{cursor:default;opacity:.6}
[data-session-panel] [data-line-row]{border-radius:5px}[data-session-panel] [data-line-row]:hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] [data-resolve-in-session]:not(:disabled):hover{color:${ACCENT_TEXT}!important;background:color-mix(in srgb,${ACCENT_FILL} 16%,transparent)!important}
[data-session-panel] [data-resolve-in-session][data-resolving]{animation:sp-pulse 1.6s ease-in-out infinite}
@keyframes sp-pulse{0%,100%{opacity:1}50%{opacity:.38}}
[data-session-panel] summary{cursor:pointer}`
export const STATE_LABEL = { decision: 'needs your decision', needs_input: 'needs you', needs_user: 'needs you', working: 'working', done: 'done', stuck: 'stuck', idle: 'idle' }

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
  const reason = row.non_running_reason
  if (reason && reason.freshness === 'current' && row.attention !== 'triage_overdue') {
    const at = reason.observed_at, until = reason.valid_until
    if (!Number.isFinite(at) || !Number.isFinite(until) || !Number.isFinite(now) || now < at || now >= Math.min(until, at + 180)) {
      result.non_running_reason = { freshness: 'unknown', disposition: 'unknown', actor: 'unknown',
        observed_at: at, valid_until: until, unknown_reason: 'dispatcher_evidence_stale' }
      result.reason = 'reason-unknown'
      result.detail = 'ready · execution reason unknown'
      result.evidence_state = 'unknown'
      result.details = ['Reason freshness: unknown', 'The dispatcher evidence has expired; inspect fresh authoritative evidence.']
      delete result.clock_text
    }
  }
  return result
}
/** Withdraw expired row presentation, never rewrite canonical status or source clocks. */
function expiryPresentation(model, sections, diagnosticExpired = false, groups = model.groups) {
  const counts = { ...model.header.counts }
  for (const [key] of MODEL_SECTIONS) counts[key] = Math.max(0, (counts[key] || 0) + sections[key].length - model.sections[key].length)
  const delivery = sections.waiting.length > 0 && sections.waiting.every(row => row.wait_kind)
  const waitKind = delivery ? (sections.waiting.some(row => row.wait_kind === 'agent') ? 'agent' : sections.waiting[0].wait_kind) : null
  // Overdue triage is fresh operational red: it survives expiry only on rows or
  // shared-blocker groups that still claim it (a group alone can own the header's red).
  const overdue = [...sections.stuck, ...(Array.isArray(groups) ? groups : [])].some(row => row?.attention === 'triage_overdue')
  // Recompute every square from the effective rows (one per row-box colour); never carry the snapshot's pips.
  const pips = sectionsPips(sections, counts, model.header.pips)
  const withdrawnDerived = diagnosticExpired && model.header.source === 'derived' && !model.header.status &&
    !counts.needs_you && !counts.stuck && !counts.running
  const { attention, ...header } = model.header
  let label = !overdue && attention === 'triage_overdue' ? str(header.label).replace(/^overdue triage · /, '') : header.label
  // "waiting on card" is a live claim about running card work: withdraw it with the rows' wait kinds.
  if (label === 'waiting on card' && waitKind !== 'card') label = 'waiting'
  return { ...model, sections, ...(Array.isArray(groups) ? { groups } : {}), header: { ...header, label, counts, pips, wait_kind: waitKind, wait_eta: null,
    ...(overdue && attention ? { attention } : {}),
    ...(withdrawnDerived ? { state: 'unknown', label: 'execution reason unknown' } : {}) } }
}
/** Expiration can withdraw diagnostic attention, never create execution or human authority. */
export function expireDiagnostics(model, now) {
  let sections = null
  for (const [key, rows] of Object.entries(model.sections || {})) {
    for (const row of rows) {
      if (!row.non_running_reason || row.non_running_reason.freshness !== 'current') continue
      const clocked = clockRow(row, now)
      if (clocked.non_running_reason?.freshness !== 'unknown') continue
      sections ||= Object.fromEntries(Object.entries(model.sections).map(([k, v]) => [k, [...v]]))
      sections[key] = sections[key].filter(v => v !== row)
      sections.ready.push(clocked)
    }
  }
  return sections ? expiryPresentation(model, sections, true) : model
}
/** One source clock for header and row freshness; heartbeats cannot renew computed_at. */
export function modelFreshness(model, { now = Date.now() / 1000, vouched = null } = {}) {
  const f = model?.freshness
  if (!f) return { stale: vouched === false, age: null } // older producers
  const age = Number.isFinite(f.computed_at) ? now - f.computed_at : null
  const ttl = Number.isFinite(f.ttl_s) && f.ttl_s > 0 ? Math.min(60, f.ttl_s) : 60
  return { stale: age === null || age < 0 || age > ttl || vouched === false || (vouched !== true && f.trusted !== true), age }
}
/** Cached native task waits lose attention/action authority with their source snapshot. */
export function expireNativeWaits(model, now, vouched) {
  if (!modelFreshness(model, { now, vouched }).stale) return model
  const sections = Object.fromEntries(Object.entries(model.sections).map(([key, rows]) => [key, []]))
  for (const [key, rows] of Object.entries(model.sections)) for (const row of rows) {
    if (key === 'done' || row.kind !== 'card' || row.non_running_reason) {
      const { attention: _stale, ...kept } = row  // a stale snapshot never claims fresh operational red
      sections[key].push(row.attention === 'triage_overdue' ? kept : row)
      continue
    }
    const { attention: _overdue, last_wait_kind: _category, transitively_stuck: _stuck, stuck_roots: _roots, ...old } = clockRow(row, now)  // stale evidence never claims fresh operational red
    sections.waiting.push({ ...old, reason: 'source-stale', evidence_state: 'unknown',
      // A row the reducer already made historical keeps its one "status unknown · last known:" prefix.
      detail: old.retained_disposition?.text
        ? `${old.retained_disposition.text} · last recorded disposition; current status unknown`
        : /^status unknown\b/.test(str(old.detail)) ? old.detail
          : `status unknown · last known: ${key === 'running' && old.detail ? `running · ${old.detail}` : old.detail || key}`,
      // client_stale marks feed-lag expiry only; producer-unknown execution keeps its own last_known (t_ac5b75b41785415c).
      ...(old.blocker ? { blocker: { ...old.blocker, last_known: true, ...(old.blocker.last_known ? {} : { client_stale: true }) } } : {}),
      details: [...(old.details || []), 'Task source freshness: stale; read current authoritative task state before acting.'],
      actions: row.actions.filter(a => ['open_card', 'open_session', 'open_working_session', 'open_url', 'open_process'].includes(a.kind)),
      options: [], decision: old.decision, wait_kind: null, wait_eta: null, clock_text: null,
      // Last-known category is colour only (no ETA, no header dot): a row last seen running keeps its blue box
      // instead of turning amber just because the feed is late.
      ...(key === 'waiting' && waitCategory(row) ? { last_wait_kind: waitCategory(row) }
        : key === 'running' ? { last_wait_kind: 'agent' } : {}) })
  }
  // Shared-blocker groups come from the same stale snapshot: they lose overdue red
  // too and keep only explicitly historical text.
  const groups = Array.isArray(model.groups) ? model.groups.map(group => {
    if (group?.attention !== 'triage_overdue') return group
    const { attention: _overdue, ...old } = group
    return { ...old, section: 'waiting', reason: 'source-stale', evidence_state: 'unknown',
      detail: `status unknown · last known: ${old.detail || 'stuck'}`,
      details: ['Task source freshness: stale; read current authoritative task state before acting.'],
      wait_kind: null, wait_eta: null, clock_text: null }
  }) : model.groups
  return expiryPresentation(model, sections, false, groups)
}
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
    ...actions.filter(a => a?.kind === 'open_working_session' && a.target?.id).map(action => ({key: 'working-session', label: action.label || 'Open working session', action})),
    ...actions.filter(a => a?.kind === 'open_process' && a.target?.id).map(action => ({key: 'process', label: 'Open process', action}))
  ]
}
/** Owner-qualified identity of a bound ask row: [gateway, profile, request id]. */
export const boundAsk = row => {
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
export const frameStyle = { minWidth: 0, width: '100%', color: 'var(--foreground)', maxHeight: PANEL_MAX_HEIGHT, minHeight: 0,
  display: 'flex', flexDirection: 'column', overflow: 'hidden', boxSizing: 'border-box',
  borderBottom: '1px solid color-mix(in srgb, var(--border) 60%, transparent)', userSelect: 'text', WebkitUserSelect: 'text' }
// The panel mounts inside the composer form, whose assistant-ui ComposerPrimitive.Root cancels every left
// mousedown on non-interactive content (preventDefault + focus the editor). That killed drag-selection and ⌘C
// on panel text. Stop the press at the frame so the composer never sees it; buttons and menus are unaffected.
export const keepTextSelectable = event => { event.stopPropagation() }
export const bodyStyle = { minHeight: 0, minWidth: 0, flex: '1 1 auto', overflowY: 'auto', overflowX: 'hidden', overscrollBehavior: 'contain' }
/** A frame with no model header (loading, unsupported, empty model): still bounded, still scrolls inside. */
export function bodyFrame(...children) {
  return jsx('section', { 'data-session-panel': '', 'data-panel-frame': 'bare', 'data-selectable-text': 'true', 'aria-label': 'Session status', onMouseDown: keepTextSelectable, style: { ...frameStyle, padding: '6px 12px 8px' },
    children: jsxs('div', { 'data-panel-body': '', style: bodyStyle, children }) })
}
const emptyCoverage = state => ({ state, collapsed: false, drawn: {}, counted: {} })
export function companionFrame(companion) {
  let queue = null
  try { queue = companion?.(emptyCoverage('empty')) } catch { return null }
  return queue ? bodyFrame(queue) : null
}
function InlineReplyBox({ disabled = false, autoFocus = false, onSubmit }) {
  const [text, setText] = useState('')
  const send = e => {
    e?.preventDefault?.()
    e?.stopPropagation?.()
    const trimmed = text.trim()
    if (!trimmed || disabled) return
    setText('')
    onSubmit?.(trimmed)
  }
  return jsxs('div', {
    'data-ask-reply-form': '',
    style: { display: 'flex', gap: 6, alignItems: 'center', minWidth: 0, flex: '1 1 auto' },
    children: [
      jsx('input', {
        type: 'text',
        'data-ask-reply-input': '',
        autoFocus,
        value: text,
        disabled,
        placeholder: 'Add a note to unblock & release…',
        onChange: e => setText(e.target.value),
        onKeyDown: e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent?.isComposing) {
            e.preventDefault()
            e.stopPropagation()
            send()
          }
        },
        style: {
          flex: '1 1 auto', minWidth: 0, font: 'inherit', fontSize: 12, color: 'var(--foreground)',
          background: 'transparent', border: '1px solid var(--border)', borderRadius: 6, padding: '4px 8px'
        }
      }),
      jsx('button', {
        type: 'button',
        'data-ask-reply-send': '',
        disabled: disabled || !text.trim(),
        onClick: send,
        style: { ...ghostBtn, minHeight: 24, fontSize: 11.5, padding: '2px 10px', whiteSpace: 'nowrap', cursor: disabled || !text.trim() ? 'default' : 'pointer' },
        children: 'Reply & Release'
      })
    ]
  })
}
export function AskReplyDisclosure({ disabled = false, onSubmit }) {
  const [open, setOpen] = useState(false)
  if (!open) {
    return jsx('button', {
      type: 'button',
      'data-toggle-reply-note': '',
      disabled,
      onClick: e => { e.stopPropagation(); if (!disabled) setOpen(true) },
      style: { ...askLinkBtn, fontSize: 11.5, whiteSpace: 'nowrap', opacity: disabled ? 0.5 : 0.9, cursor: disabled ? 'default' : 'pointer' },
      children: 'Reply with note…'
    })
  }
  return jsxs('div', {
    'data-ask-reply-expanded': '',
    style: { flex: '1 1 100%', display: 'flex', gap: 6, alignItems: 'center', minWidth: 0, paddingTop: 2 },
    children: [
      jsx(InlineReplyBox, { disabled, autoFocus: true, onSubmit: text => { setOpen(false); onSubmit?.(text) } }),
      jsx('button', {
        type: 'button',
        'data-cancel-reply-note': '',
        onClick: e => { e.stopPropagation(); setOpen(false) },
        style: { ...askLinkBtn, fontSize: 11.5, color: 'var(--muted-foreground)', whiteSpace: 'nowrap' },
        children: 'Cancel'
      })
    ]
  })
}

const SLOW_CI_WAIT_S = 45 * 60
const OVERDUE_CI_WAIT_S = 2 * 3600

/** Format compact human duration (e.g. '17m', '1h 20m', '45s') for header wait countdowns. */
export function formatShortWait(secs) {
  const s = Math.max(0, Math.round(Number(secs) || 0))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60), rm = m % 60
  if (h < 24) return rm ? `${h}h ${rm}m` : `${h}h`
  const d = Math.floor(h / 24), rh = h % 24
  return rh ? `${d}d ${rh}h` : `${d}d`
}

/** Format wait_summary into display parts { prefix, target, timeText, overdue, moreCount, moreTitle, url, kind }. */
export function formatWaitSummary(ws, now) {
  if (!ws || typeof ws !== 'object' || !str(ws.label).trim()) return null
  const kind = str(ws.kind).toUpperCase() || 'UNKNOWN'
  const prefix = kind === 'READY' ? 'queued for' : 'on'
  let timeText = null, overdue = false, slow = false
  if (Number.isFinite(ws.eta_at) && ws.eta_at > 0) {
    const rem = ws.eta_at - now
    if (rem > 0) timeText = `${ws.eta_exact ? '' : '~'}${formatShortWait(rem)} left`
    else { timeText = `overdue +${formatShortWait(-rem)}`; overdue = true }
  } else if (Number.isFinite(ws.waiting_since) && ws.waiting_since > 0 && ws.waiting_since <= now) {
    const elapsed = now - ws.waiting_since
    timeText = `waiting ${formatShortWait(elapsed)}`
    if (['CI', 'PR', 'DEPLOY'].includes(kind)) {
      if (elapsed >= OVERDUE_CI_WAIT_S) overdue = true
      else if (elapsed >= SLOW_CI_WAIT_S) slow = true
    }
  }
  const moreCount = Number.isInteger(ws.more_count) && ws.more_count > 0 ? ws.more_count : 0
  const others = Array.isArray(ws.others) ? ws.others.filter(Boolean) : []
  const url = /^https?:\/\//.test(str(ws.url)) ? str(ws.url) : null
  return { kind, prefix, target: str(ws.label).trim(), timeText, overdue, slow, moreCount, moreTitle: others.length ? `Also waiting on: ${others.join(', ')}` : '', url }
}

/** Structural row health + live elapsed wait anomaly detection (never regexes prose). */
export function rowAnomaly(row, section, now, deferred = false, sidecarHealth = null) {
  const h = (row?.health && typeof row.health === 'object') ? row.health
    : (sidecarHealth && typeof sidecarHealth === 'object') ? sidecarHealth : {}
  const attempts = Array.isArray(h.attempts) ? h.attempts : []
  const recentEvents = Array.isArray(h.recent_events) ? h.recent_events : []
  const baseState = str(h.state) || 'ok'
  if (section === 'done') return { state: 'ok', label: null, severity: 'ok', attempts, recentEvents }
  if (baseState === 'looping') return { state: 'looping', label: str(h.label) || 'Looping', severity: 'error', attempts, recentEvents }
  if (baseState === 'quiet') return { state: 'quiet', label: str(h.label) || 'Quiet run', severity: 'warning', attempts, recentEvents }
  // `unknown` (an unread external job state) is a live structural wait, not a stall; older
  // backends still emit it, so it falls through to the structural checks below.
  if (baseState === 'stuck' || section === 'stuck' || row?.attention === 'triage_overdue') {
    if (row?.reason === 'unsuccessful_outcome') {
      const co = str(row?.completion_outcome).toLowerCase()
      const outcomeLabel = co === 'partial' ? 'Partial' : co === 'unverified' ? 'Unverified' : 'Failed'
      return { state: 'stuck', label: str(h.label) || outcomeLabel, severity: 'error', attempts, recentEvents }
    }
    return { state: 'stuck', label: str(h.label) || (row?.attention === 'triage_overdue' ? 'Overdue triage' : 'Stuck'), severity: 'error', attempts, recentEvents }
  }
  if (section === 'waiting' && !deferred && row?.evidence_state !== 'unknown' && row?.transitively_stuck === true) {
    return { state: 'warn', label: 'Blocked on stuck prerequisite', severity: 'warning', attempts, recentEvents }
  }
  const b = row?.blocker
  // Slow/overdue compares a known in-flight job with its history; an unread job state is no such evidence.
  const isExternalWait = section === 'waiting' && !deferred && b && !b.last_known && ['CI', 'PR', 'DEPLOY'].includes(b.kind)
    && ['running', 'queued'].includes(str(b.status?.word))
  if (isExternalWait && Number.isFinite(row.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now) {
    const waited = now - row.waiting_since
    const exp = Number.isFinite(row.wait_eta?.expected_s) && row.wait_eta.expected_s > 0 ? row.wait_eta.expected_s : null
    const overdueAt = exp ? Math.max(exp * 2, OVERDUE_CI_WAIT_S) : OVERDUE_CI_WAIT_S
    const slowAt = exp ? Math.max(exp * 1.5, SLOW_CI_WAIT_S) : SLOW_CI_WAIT_S
    const kindWord = b.kind === 'DEPLOY' ? 'deploy' : b.kind
    if (waited >= overdueAt) return { state: 'overdue', label: `Overdue ${kindWord}`, severity: 'error', attempts, recentEvents }
    if (waited >= slowAt) return { state: 'slow', label: `Slow ${kindWord}`, severity: 'warning', attempts, recentEvents }
  }
  return { state: 'ok', label: null, severity: 'ok', attempts, recentEvents }
}

/** Build a structured prompt asking the active session to inspect and resolve one card. */
export function buildResolvePrompt(row, { note = '', now = Date.now() / 1000, section = 'waiting' } = {}) {
  const title = plain(row?.title) || str(row?.id) || 'this task'
  const idPart = row?.id ? `card ${row.id} ("${title}")` : `"${title}"`
  const deferred = section === 'waiting' && isDeferredWait(row, now)
  const anom = rowAnomaly(row, section, now, deferred)
  const trimmedNote = str(note).trim()
  if (section === 'needs_you') {
    const askParts = []
    if (anom.label) askParts.push(anom.label)
    if (plain(row?.situation)) askParts.push(plain(row.situation))
    if (plain(row?.only_you) && plain(row.only_you) !== plain(row?.situation)) askParts.push(plain(row.only_you))
    const ctx = askParts.length ? ` — ${askParts.join(' · ')}` : ''
    return `Look at human-ask ${idPart}${ctx}. Check whether you or a worker can verify, unblock, or handle this directly without needing me; if so, resolve, release, or archive it now, and only re-ask via kanban_ask_human with concrete options if it genuinely requires my product/spend decision or physical device action.${trimmedNote ? `\n\nGuidance: ${trimmedNote}` : ''}`
  }
  const b = row?.blocker
  const waited = Number.isFinite(row?.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now
    ? formatClockText([{ timestamp: row.waiting_since, format: 'elapsed' }], now)
    : null
  const parts = []
  if (anom.label) parts.push(anom.label)
  if (waited) parts.push(`waiting ${waited}`)
  if (b?.target?.label) parts.push(`on ${b.kind} ${b.target.label}${b.status?.word ? ` (${b.status.word})` : ''}`)
  else if (row?.detail) parts.push(str(row.detail))
  const ctx = parts.length ? ` — ${parts.join(', ')}` : ''
  return `Look at ${idPart}${ctx}. Inspect its recent runs, events, and blocker, figure out why it isn't progressing, and do what you think is best (unblock, adjust scope, fix, or archive; only ask me if it needs a genuine product or spend decision).${trimmedNote ? `\n\nGuidance: ${trimmedNote}` : ''}`
}
/** Build a structured prompt asking the active session to inspect and resolve multiple stalled/looping cards. */
export function buildBatchResolvePrompt(rows, { now = Date.now() / 1000 } = {}) {
  const list = rows.map(({ row, section }) => {
    const title = plain(row?.title) || str(row?.id)
    const anom = rowAnomaly(row, section, now, section === 'waiting' && isDeferredWait(row, now))
    const waited = Number.isFinite(row?.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now
      ? formatClockText([{ timestamp: row.waiting_since, format: 'elapsed' }], now)
      : null
    const tag = [anom.label, waited ? `waiting ${waited}` : null].filter(Boolean).join(', ')
    return `• ${row?.id ? `${row.id}: ` : ''}"${title}"${tag ? ` (${tag})` : ''}`
  }).join('\n')
  return `Look at these ${rows.length} stalled/looping cards in this session:\n${list}\n\nInspect each one's runs, events, and blockers, figure out what's stuck or looping, and do what you think is best to get the session moving again (unblock, adjust, fix, or archive duplicates; only ask me if something needs a genuine product or spend decision).`
}
export async function sendResolveToSession(sessionId, prompt) {
  if (!sessionId || !prompt) return null
  try {
    const sent = host.composer?.submit?.(sessionId, prompt)
    if (sent) return 'submitted'
  } catch {}
  try {
    if (typeof host.composer?.setDraft === 'function') {
      await host.composer.setDraft(sessionId, prompt)
      host.composer?.focus?.(sessionId)
      host.notify?.({ kind: 'info', message: 'Prompt placed in composer — press Enter to send.' })
      return 'drafted'
    }
  } catch (e) {
    host.notify?.({ kind: 'error', message: `Could not hand off to session: ${e?.message || e}` })
  }
  return null
}
export const aiDiamondSvg = () => jsx('svg', {
  width: 13, height: 13, viewBox: '0 0 16 16', fill: 'currentColor', 'aria-hidden': true,
  children: jsx('path', { d: 'M8 1.2L9.8 6.2L14.8 8L9.8 9.8L8 14.8L6.2 9.8L1.2 8L6.2 6.2L8 1.2Z' })
})
export function formatEventClock(ts) {
  if (!Number.isFinite(ts) || ts <= 0) return ''
  try {
    const d = new Date(ts * 1000)
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  } catch { return '' }
}
/** Optional 1-line guidance input + Resolve in session submit button (no nested <form>). */
export function ResolveNoteBox({ resolving, onResolve }) {
  const [note, setNote] = useState('')
  const submit = () => {
    if (resolving) return
    onResolve(note.trim())
    setNote('')
  }
  return jsxs('div', {
    'data-resolve-note-box': '',
    onClick: e => e.stopPropagation(),
    style: { display: 'flex', gap: 6, alignItems: 'center', marginTop: 6, flexWrap: 'wrap' },
    children: [
      jsx('input', {
        type: 'text', value: note, disabled: resolving,
        placeholder: 'Optional note for the session (or leave blank to let it decide)…',
        'aria-label': 'Optional guidance for Resolve in session',
        onChange: e => setNote(e.target.value),
        onKeyDown: e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); submit() } },
        style: {
          flex: '1 1 200px', minWidth: 0, padding: '4px 8px', borderRadius: 6, fontSize: 11.5,
          border: '1px solid var(--border)', background: 'var(--background, transparent)',
          color: 'var(--foreground)', font: 'inherit'
        }
      }),
      jsxs('button', {
        type: 'button', disabled: resolving, onClick: submit,
        'data-drawer-resolve': '',
        style: {
          ...ghostBtn, minHeight: 24, fontSize: 11.5, padding: '2px 10px',
          display: 'inline-flex', alignItems: 'center', gap: 5,
          borderColor: ACCENT_FILL, background: resolving ? 'transparent' : ACCENT_FILL,
          color: resolving ? ACCENT_TEXT : '#fff', fontWeight: 600,
          cursor: resolving ? 'default' : 'pointer', opacity: resolving ? 0.75 : 1
        },
        children: [aiDiamondSvg(), jsx('span', { children: resolving ? 'Resolving in session…' : 'Resolve in session' })]
      })
    ]
  })
}
export function detectSessionLane(model, currentSession = null) {
  const fromHeader = str(model?.header?.lane).trim()
  if (fromHeader) return fromHeader
  for (const [section] of MODEL_SECTIONS) {
    const rows = model?.sections?.[section]
    if (!Array.isArray(rows)) continue
    for (const row of rows) {
      const lane = str(row?.lane || row?.metadata?.lane || row?.context?.lane).trim()
      if (lane) return lane
    }
  }
  const sid = str(currentSession || model?.session_id || '').trim()
  if (sid.startsWith('project_inbox_')) return sid.slice('project_inbox_'.length)
  return ''
}
// All operator requests stay on the focused/qualified Desktop gateway; CP credentials never enter the renderer.
const panelApi = (path, panel, opts = {}) => modelApi(`/api/plugins/session-panel/${path}`, {
  connectionId: panel?.connectionId, profile: panel?.profile || 'default', ...opts
})
/** IPC errors may wrap a JSON HTTP detail in a message string. Keep the useful conflict text. */
export function panelErrorMessage(error) {
  let message = String(error?.message || error).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
  let detail = error?.detail || error?.body?.detail
  if (!detail) {
    const start = message.indexOf('{')
    if (start >= 0) { try { const parsed = JSON.parse(message.slice(start)); detail = parsed.detail || parsed } catch {} }
  }
  if (typeof detail === 'string') message = detail
  else if (detail && typeof detail === 'object') message = detail.message || detail.reason || detail.error || detail.code || message
  if (/card_running_locked/.test(`${message} ${detail?.code || ''} ${detail?.error || ''}`)) {
    return 'This card is running and cannot be changed here. Use Send Directive to guide the running worker.'
  }
  return String(message)
}
export function readLaneControl(lane, panel = panelRoute()) {
  return panelApi(`lane-control?lane=${encodeURIComponent(lane)}`, panel, { method: 'GET' })
}
export function updateLaneControl(lane, action, expected_epoch, reason = '', panel = panelRoute()) {
  if (!lane || !['pause', 'resume'].includes(action) || !Number.isSafeInteger(expected_epoch) || expected_epoch < 0) throw Error('Refresh lane state before changing it.')
  return panelApi('lane-control', panel, { method: 'POST', body: { lane, action, expected_epoch, reason } })
}
const knownLane = (value, lane) => value?.name === lane && typeof value.paused === 'boolean' && Number.isSafeInteger(value.pause_epoch) && value.pause_epoch >= 0
/** Keyed by route + lane at the call site: late reads/writes never paint another owner. */
export function LaneControl({ lane, panel }) {
  const [value, setValue] = useState(null), [error, setError] = useState(''), [pending, setPending] = useState(false)
  const [guard] = useState(() => ({ active: false, reading: false, writing: false }))
  const read = async () => {
    if (guard.reading || guard.writing) return
    guard.reading = true
    try {
      const result = await readLaneControl(lane, panel)
      if (!knownLane(result?.lane, lane)) throw Error('Lane state unavailable. Refresh before changing it.')
      if (guard.active) setValue(result.lane)
    } catch (e) {
      if (guard.active) { setValue(null); setError(panelErrorMessage(e)) }
    } finally { guard.reading = false }
  }
  useEffect(() => {
    guard.active = true
    void read()
    const timer = setInterval(() => { if (typeof document === 'undefined' || !document.hidden) void read() }, 30_000)
    return () => { guard.active = false; clearInterval(timer) }
  }, [])
  const change = async () => {
    if (guard.writing || guard.reading || !knownLane(value, lane)) return
    guard.writing = true; setPending(true); setError('')
    try {
      const result = await updateLaneControl(lane, value.paused ? 'resume' : 'pause', value.pause_epoch, '', panel)
      if (!knownLane(result?.lane, lane)) throw Error('Lane update outcome unknown. Refresh before changing it again.')
      if (guard.active) setValue(result.lane)
    } catch (e) {
      const message = panelErrorMessage(e)
      const stale = /stale_pause_epoch/.test(`${message} ${e?.message || ''} ${e?.detail?.code || ''} ${e?.detail?.error || ''}`)
      if (guard.active) {
        setValue(null)
        setError(stale ? 'Lane changed elsewhere. Refreshing current state; click again to apply your choice.' : message)
      }
      // Read-only recovery, never repeat a POST (including ambiguous transport failures).
      guard.writing = false
      if (stale && guard.active) await read()
    } finally { guard.writing = false; if (guard.active) setPending(false) }
  }
  return jsxs('span', { 'data-lane-control': lane, style: { display: 'inline-flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }, children: [
    value?.paused && jsx('span', { 'data-lane-paused': '', title: value.pause_reason || `${lane} is paused`, style: pill(SECTION_COLOR.waiting), children: 'Paused' }),
    jsx('button', { type: 'button', 'data-lane-toggle': '', disabled: pending || !knownLane(value, lane), onClick: change,
      title: `Control dispatch for lane ${lane}`, style: { ...ghostBtn, fontSize: 11, padding: '1px 6px' }, children: pending ? 'Updating…' : value?.paused ? 'Resume Lane' : 'Pause Lane' }),
    error && jsx('span', { role: 'alert', 'data-lane-error': '', style: { fontSize: 11, color: ALERT_TEXT }, children: error }),
    error && jsx('button', { type: 'button', disabled: pending, onClick: () => { setError(''); void read() }, style: { ...ghostBtn, fontSize: 11 }, children: 'Refresh lane' })
  ] })
}
export function directiveRoute(row, panel = panelRoute()) {
  const target = (row.actions || []).find(a => a.kind === 'open_card')?.target
    || (row.actions || []).find(a => a.target?.id)?.target
  const gateway = target?.gateway || row.gateway
  const connectionId = gateway && String(gateway).toLowerCase() !== 'aurora' ? connectionForHubGateway(gateway) : panel?.connectionId
  if (!connectionId) throw Error('Card owner connection unavailable.')
  return { connectionId, profile: target?.profile || row.profile || panel?.profile || 'default', session: panel?.session }
}
export function sendCardDirective(row, body, panel = panelRoute()) {
  const card_id = row.card_id || row.id
  if (!card_id || !str(body).trim()) throw Error('A card and nonempty directive are required.')
  const route = directiveRoute(row, panel)
  return panelApi('directive', route, { method: 'POST', body: { card_id, body: str(body).trim(), ...(route.session ? { session: route.session } : {}) } })
}
export function DirectiveComposer({ row, panel }) {
  const [open, setOpen] = useState(false), [draft, setDraft] = useState(''), [pending, setPending] = useState(false)
  const [message, setMessage] = useState(''), [guard] = useState(() => ({ pending: false, active: true }))
  useEffect(() => { guard.active = true; return () => { guard.active = false } }, [])
  const submit = async () => {
    if (guard.pending || !draft.trim()) return
    guard.pending = true; setPending(true); setMessage('')
    try {
      const result = await sendCardDirective(row, draft, panel)
      if (!result?.directive) throw Error('No directive receipt received; outcome unknown.')
      if (guard.active) { setDraft(''); setMessage('Directive sent; awaiting worker acknowledgement.'); void feedReconcile(panel) }
    } catch (e) {
      if (guard.active) setMessage(`${panelErrorMessage(e)} Draft kept. Check the card before sending again if the outcome is unknown.`)
    } finally { guard.pending = false; if (guard.active) setPending(false) }
  }
  return jsxs('div', { 'data-directive-composer': row.id, onClick: e => e.stopPropagation(), style: { marginTop: 3, fontSize: 11, display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }, children: [
    jsx('button', { type: 'button', 'data-directive-open': '', disabled: pending, onClick: () => setOpen(v => !v), 'aria-expanded': open, style: { ...askLinkBtn, fontSize: 11 }, children: 'Send Directive' }),
    open && jsx('input', { 'data-directive-input': '', 'aria-label': `Directive for ${row.id}`, value: draft, disabled: pending, placeholder: 'Guide the running worker…',
      onChange: e => setDraft(e.target.value), onKeyDown: e => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); void submit() } },
      style: { flex: '1 1 160px', minWidth: 0, border: '1px solid var(--border)', borderRadius: 4, background: 'transparent', color: 'var(--foreground)', padding: '2px 6px', font: 'inherit' } }),
    open && jsx('button', { type: 'button', 'data-directive-send': '', disabled: pending || !draft.trim(), onClick: submit, style: { ...ghostBtn, fontSize: 11 }, children: pending ? 'Sending…' : 'Send' }),
    message && jsx('span', { role: 'status', 'data-directive-result': '', children: message })
  ] })
}

export async function submitSessionIdea({ lane = '', title = '', priority = 'P2' } = {}, panel = panelRoute()) {
  const cleanTitle = str(title).trim()
  if (!cleanTitle) return false
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (typeof bridge !== 'function') return false
  try {
    await bridge({
      path: '/api/plugins/inbox/loops/idea',
      connectionId: panel?.connectionId,
      profile: str(panel?.profile || 'default'),
      method: 'POST',
      timeoutMs: 15_000,
      body: { lane: str(lane).trim() || undefined, title: cleanTitle, priority }
    })
    host.notify?.({ kind: 'info', message: `Idea recorded${lane ? ` for ${lane}` : ''}.` })
    return true
  } catch (e) {
    host.notify?.({ kind: 'error', message: `Couldn’t record idea: ${e?.message || e}` })
    return false
  }
}
