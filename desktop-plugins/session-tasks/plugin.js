/** Compact composer presentation of the core-owned SessionState publication.
 * No status reads, polling, execution classification, ancestry walks or local caches.
 * Missing publications/SDK support are unknown; only core may settle work. */
import { COMPOSER_AREAS, host, useValue } from '@hermes/plugin-sdk'
import * as SDK from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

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

const ID = 'session-tasks'
const COLOURS = { red: '#f85149', amber: '#d29922', blue: 'var(--accent, #3b82f6)', light_blue: '#38bdf8', purple: '#a371f7', green: '#3fb950', grey: '#8b949e' }
const GLYPHS = { process: 'server-process', subagent: 'agent', card: 'tasklist', machine: 'vm', unknown: 'warning' }
const text = value => typeof value === 'string' ? value : ''
const list = value => Array.isArray(value) ? value : []
const truncate = value => value.length > 38 ? `${value.slice(0, 37)}…` : value
export const chipColor = colour => COLOURS[colour] || COLOURS.grey
export function chipFrame(colour) {
  const c = chipColor(colour)
  return { border: `1px solid color-mix(in srgb, ${c} 60%, transparent)`, background: `color-mix(in srgb, ${c} 14%, transparent)` }
}
export function elapsed(since, now = Date.now()) {
  if (!Number.isFinite(since) || since <= 0) return ''
  const s = Math.max(0, Math.floor(now / 1000 - since))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}`
  return `${Math.floor(s / 86400)}d`
}

/** A present but unresolved owner must never borrow the ambient connection/profile. */
export function focusedRoute() {
  const owner = host.state.focusedSessionOwner?.get?.()
  const connectionId = owner ? owner.connectionId : host.state.connectionId?.get?.()
  const profile = owner ? owner.targetProfile || owner.profile : host.state.profile?.get?.()
  return connectionId && profile ? { connectionId, profile } : null
}

/** Capture only explicit row coordinates, or the publication's exact local owner.
 * A remote card cannot inherit this publication's connection/profile. */
export function cardOwner(card, object, scope) {
  const row = card.view || {}
  if (row.gateway !== undefined && row.gateway !== card.gateway) return null
  if (row.connectionId && row.profile && row.gateway === card.gateway)
    return { connectionId: row.connectionId, profile: row.profile }
  if (scope && card.gateway === object.identity.gateway && (row.profile === undefined || row.profile === object.identity.profile))
    return { connectionId: scope.connectionId, profile: object.identity.profile }
  const connectionId = SDK.connectionForHubGateway?.(card.gateway)
  return connectionId && row.profile ? {connectionId,profile:row.profile} : null
}
export function openTaskChip(chip) {
  const open = typeof window !== 'undefined' && window.__hermesKanbanOpenTask
  const owner = chip.owner || (chip.connectionId && chip.profile ? {connectionId:chip.connectionId,profile:chip.profile} : null)
  if (!owner?.connectionId || !owner.profile || !chip.board || !chip.id || !open?.supportsQualifiedOwners) return false
  return open(chip.id, chip.board, owner.connectionId, owner.profile) !== false
}

/** Adapt fields for layout only. Ordering, membership, hierarchy and wording stay backend-owned. */
export function rowColour(row, section) {
  // Presentation palette for the producer's category; never inspect time or task prose.
  if (row.attention === 'triage_overdue') return 'red'
  const wait = row.wait_kind || row.last_wait_kind
  return wait === 'deploy' ? 'purple' : ['ci','clock','card'].includes(wait) ? 'light_blue'
    : wait === 'agent' ? 'blue' : ({needs_you:'red',stuck:'amber',running:'blue',waiting:'amber',ready:'green',done:'grey'}[section] || 'grey')
}
/** Format producer-owned clock parts only; elapsed ticks never classify work. */
export function displayRow(row, now = Date.now() / 1000) {
  const duration = value => {
    const n = Math.max(0, Math.floor(value)), m = Math.floor(n / 60), h = Math.floor(n / 3600), d = Math.floor(n / 86400)
    return d ? `${d}d${h % 24 ? ` ${h % 24}h` : ''}` : h ? `${h}h${m % 60 ? ` ${m % 60}m` : ''}` : m ? `${m}m` : `${n}s`
  }
  const format = parts => list(parts).map(p => {
    if (typeof p === 'string') return p
    if (!p || !Number.isFinite(p.timestamp) || p.timestamp <= 0) return ''
    const age = Math.max(0, Math.floor(now - p.timestamp))
    if (p.format === 'elapsed') return duration(age)
    if (p.format === 'remaining') return duration(p.timestamp - now)
    return p.format === 'ago' ? age < 60 ? 'just now' : age < 3600 ? `${Math.floor(age / 60)} min ago` : age < 86400 ? `${Math.floor(age / 3600)} h ago` : `${Math.floor(age / 86400)} d ago` : ''
  }).join('')
  return {...row, ...(row.clock_text?.detail ? {detail:format(row.clock_text.detail)} : {}),
    ...(row.clock_text?.nested_detail ? {nested_detail:format(row.clock_text.nested_detail)} : {})}
}
export function canonicalChips(view, scope) {
  if (!view?.object) return [{ key: 'unknown', kind: 'unknown', state: 'unknown', label: 'Session state unknown', detail: 'Canonical SessionState unavailable', colour: 'grey' }]
  const object = view.object
  const cards = Object.values(object.cards || {}).filter(card => card.linked && card.section !== 'done').map(card => {
    const row = displayRow(card.view || {})
    return {
    key: card.key, kind: 'card', id: card.id, board: card.board,
    owner: cardOwner(card, object, scope), label: text(row.title) || card.title, detail: typeof row.detail === 'string' ? row.detail : card.detail,
    state: text(row.evidence_state) || card.lifecycle, colour: text(row.colour) || rowColour(row,card.section), waitEta: row.wait_eta && {...row.wait_eta,wait_kind:card.wait_kind},
    resolving: list(view.resolvingCards).includes(card.key),
    since: card.run?.started_at
  }})
  const sections = Object.entries(object.sections || {}).flatMap(([section,rows]) => list(rows).map(row => ({row,section})))
  const work = (rows, kind) => list(rows).flatMap((raw, index) => {
    const id = text(raw.id).replace(new RegExp(`^${kind}:`), '')
    const found = sections.find(({row}) => row.kind === kind && (row.id === raw.id || row.id === id))
    if (found?.section === 'done') return []
    const row = displayRow(found?.row || raw)
    return [{key: `${kind}:${text(row.id) || index}`, kind, id:text(row.id),
      label:text(row.title) || text(row.label) || text(row.id) || kind, detail:text(row.detail),
      state:text(row.evidence_state) || text(row.state) || 'unknown',
      colour:text(row.colour) || (found ? rowColour(row,found.section) : 'grey'), since:row.started_at}]
  })
  const machines = sections.filter(({row}) => row.kind === 'machine').map(({row,section}) => ({
    key:row.key,kind:'machine',id:text(row.id),label:text(row.title),detail:text(row.detail),
    state:text(row.evidence_state) || 'unknown',colour:text(row.colour) || rowColour(row,section)
  }))
  return [...cards, ...work(object.session?.processes, 'process'), ...work(object.session?.subagents, 'subagent'), ...machines]
}

export function Chip({ chip, now }) {
  const machine = chip.kind === 'machine' && typeof window.__computeRentalsShow === 'function'
  const clickable = chip.kind === 'card' && chip.owner && typeof window.__hermesKanbanOpenTask === 'function' && window.__hermesKanbanOpenTask.supportsQualifiedOwners || machine
  const age = elapsed(chip.since, now)
  const state = chip.resolving ? 'resolving' : chip.state
  return jsxs(clickable ? 'button' : 'span', {
    type: clickable ? 'button' : undefined,
    onClick: clickable ? () => machine ? window.__computeRentalsShow(chip.id) : openTaskChip(chip) : undefined,
    title: [chip.label, chip.detail].filter(Boolean).join('\n'),
    'data-session-task': chip.kind, 'data-state': state,
    style: { display: 'inline-flex', alignItems: 'center', gap: 5, maxWidth: 280, minHeight: clickable ? 44 : undefined,
      padding: '1px 8px', borderRadius: 999, ...chipFrame(chip.colour), color: 'var(--muted-foreground, inherit)',
      fontSize: 11, lineHeight: '18px', whiteSpace: 'nowrap', cursor: clickable ? 'pointer' : 'default', fontFamily: 'inherit' },
    children: [jsx('span', { 'aria-hidden': true, 'data-chip-pip': '', className: chip.state === 'running' ? 'session-tasks-pulse' : undefined, style: { width: 6, height: 6, borderRadius: 999, background: chipColor(chip.colour), flex: 'none' } }),
      jsx('i', { 'aria-hidden': true, className: `codicon codicon-${GLYPHS[chip.kind]}`, style: { fontSize: 12 } }),
      chip.kind === 'card' && jsx('span', { style: { fontFamily: 'var(--font-mono, monospace)', opacity: .7 }, children: chip.id }),
      jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' }, children: truncate(chip.label) }),
      jsx('span', { style: { color: chipColor(chip.colour) }, children: state }),
      chip.waitEta && renderWaitEta(chip.waitEta,now / 1000),
      age && jsx('span', { style: { opacity: .6, fontVariantNumeric: 'tabular-nums' }, children: age })]
  })
}

/** Canonical sections/groups already contain the hierarchy's display text. No scope parsing or title synthesis. */
export function Hierarchy({ object }) {
  return jsxs('div', { 'data-session-task-hierarchy': '', children: [
    ...Object.entries(object.sections || {}).map(([section, rows]) => jsx('section', {
      'data-section': section, children: list(rows).map((row, index) => jsxs('div', {
        'data-row-key': row.key, 'data-parent': row.parent, 'data-depth': row.depth,
        style: { marginInlineStart: Number.isFinite(row.depth) ? row.depth * 12 : 0 },
        children: [jsx('span', { children: text(row.title) }), row.detail && jsx('span', { children: text(row.nested_detail ?? row.detail) })]
      }, row.key || index))
    }, section)),
    ...list(object.groups).map((group, index) => jsxs('div', {
      'data-group-key': group.key, children: [jsx('span', { children: text(group.title) }), group.detail && jsx('span', { children: text(group.detail) })]
    }, group.key || index))]
  })
}

export function Strip() {
  const stored = useValue(host.state.focusedStoredSessionId)
  useValue(host.state.focusedSessionOwner || host.state.connectionId)
  useValue(host.state.connectionId)
  useValue(host.state.profile || host.state.connectionId)
  const scope = focusedRoute()
  // SDK capability is fixed for a plugin incarnation; unsupported hosts get explicit unknown.
  const view = typeof SDK.sessionState?.useView === 'function' ? SDK.sessionState.useView(scope, stored) : null
  const [now, setNow] = useState(Date.now())
  const [, repaint] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) setNow(Date.now()) }, 1000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    const changed = () => repaint(n => n + 1)
    window.addEventListener('hermes:session-panel-hosting', changed)
    return () => window.removeEventListener('hermes:session-panel-hosting', changed)
  }, [])
  if (!stored) return null
  const owns = window.__sessionPanel?.ownsProgress
  if (scope && owns?.({ ...scope, session: stored })) return null
  const chips = canonicalChips(view, scope)
  if (!chips.length && !Object.values(view?.object.sections || {}).some(rows => list(rows).length) && !list(view?.object.groups).length && ['idle', 'done'].includes(view?.status)) return null
  return jsxs('details', { 'data-slot': ID, 'data-rev': view?.rev, 'data-status': view?.status || 'unknown',
    'data-colour': view?.colour || 'grey', 'data-stripe': view?.stripe, 'data-resolving': view?.resolving || undefined,
    style: { width: '100%', minWidth: 0, marginBottom: 2 }, children: [
      jsx('summary', { style: { minHeight: 44, cursor: 'pointer' }, children: view?.resolving ? 'resolving' : view?.status || 'Session state unknown' }),
      jsx('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 4 }, children: chips.map(chip => jsx(Chip, { chip, now }, chip.key)) }),
      view?.object && jsx(Hierarchy, { object: view.object })]
  })
}

/** No rental coverage exists in the current canonical contract. Never claim an empty inventory.
 * Archive remains a warning, not permission to terminate or release a machine. */
export async function archiveGuard({ sessionId, profile, connectionId } = {}) {
  if (!sessionId) return []
  if (connectionId === undefined) {
    try { connectionId = (await host.connections()).find(connection => connection.primary)?.id } catch {}
  }
  const object = connectionId && profile && SDK.sessionState?.read?.({ connectionId, profile }, sessionId)
  const known = object ? canonicalChips({ object }, { connectionId, profile }).filter(chip => chip.kind === 'machine') : []
  return [...known.map(chip => ({ label: 'Rented machine', value: `${chip.label} (${chip.state})` })),
    { label: 'Unverified rented machines', value: object
      ? 'Canonical SessionState does not publish complete rental coverage; other rented machines may still be active.'
      : 'Canonical SessionState unavailable for this owner; linked work or rented machines may still be active.' }]
}

export default { id: ID, name: 'Session Tasks', register(ctx) {
  let style = document.getElementById(`${ID}-style`)
  if (!style) {
    style = document.createElement('style')
    style.id = `${ID}-style`
    style.textContent = '@keyframes session-tasks-pulse{0%,100%{opacity:1}50%{opacity:.35}}.session-tasks-pulse{animation:session-tasks-pulse 1.6s ease-in-out infinite}@media(prefers-reduced-motion:reduce){.session-tasks-pulse{animation:none}}'
    document.head.appendChild(style)
  }
  ctx.register({ id: 'strip', area: COMPOSER_AREAS.top, order: -10, render: () => jsx(Strip, {}) })
  ctx.registerArchiveGuard?.(archiveGuard)
  // Read-only diagnostic: no legacy refresh/feed ingestion/cache mutators survive.
  const surface = { version: 'session-state-v2', read: (scope, session) => SDK.sessionState?.view?.(scope, session) || null, openTaskChip }
  const dispose = () => { if (window.__sessionTasks === surface) { delete window.__sessionTasks; style.remove() } }
  ctx.onDispose?.(dispose)
  window.__sessionTasks = surface
  ctx.bindSessionTasksDiagnostic?.(surface)
  return dispose
} }
