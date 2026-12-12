// Split from runners/view.js: ci
import { createElement as h, useState } from 'react'
import { SLOT_TITLE, ago, text } from './core.js'
import { SlotRepair } from './gateway-row.js'

export const CI_GROUPS = ['Macs', 'EC2 Linux', 'Metta', 'Ephemeral', 'Other']

// Same rule as fleet.category on the gateway; used when an older gateway sends no category.
export function ciCategory(m) {
  if (CI_GROUPS.includes(m.category)) return m.category
  const name = (m.name || '').toLowerCase()
  const labels = new Set((m.slots || []).flatMap((s) => s.labels || []).map((l) => l.toLowerCase()))
  if (m.ephemeral) return 'Ephemeral'
  if (name.startsWith('metta')) return 'Metta'
  if (labels.has('macos') || /(^|-)mac(-|$)/.test(name)) return 'Macs'
  if (name.startsWith('ec2-') || name.startsWith('hermes-hub') || labels.has('linux')) return 'EC2 Linux'
  return 'Other'
}

// CI machines -> one group per category with its capacity and health, in CI_GROUPS order.
export function groupCi(machines) {
  const by = new Map()
  for (const m of machines) {
    const k = ciCategory(m)
    if (!by.has(k)) by.set(k, [])
    by.get(k).push(m)
  }
  return CI_GROUPS.filter((k) => by.has(k)).map((name) => {
    const list = by.get(name), slots = list.flatMap((m) => m.slots)
    const busy = slots.filter((s) => s.state === 'busy').length
    const offline = slots.filter((s) => s.state === 'offline').length
    const warnings = list.reduce((n, m) => n + m.warnings.length, 0)
    const cpus = list.map((m) => m.load?.cpu_load1).filter((v) => typeof v === 'number')
    return {
      name, machines: list, busy, total: slots.length, offline, warnings,
      health: warnings ? 'bad' : offline ? 'warn' : 'good',
      load1Max: cpus.length ? Math.max(...cpus) : null
    }
  })
}


const CI_PROVIDERS = { blacksmith: 'Blacksmith', namespace: 'Namespace', 'hub-ci': 'hub CI VMs' }
export const CI_STALE_MS = 5 * 60000
// A runner last read longer ago than this is gone: never shown, counted, or allowed to age the chip.
export const CI_HISTORY_MAX_MS = 60 * 60000

// The backend supplies dimensions. Fallbacks keep older connected gateways usable during rollout.
function ciDimensions(m) {
  const labels = (m.slots || []).flatMap((s) => s.labels || [])
  const name = (m.name || '').toLowerCase()
  return {
    os: m.os || (m.category === 'Macs' || labels.some((l) => /macos|(^|-)mac(-|$)/i.test(l)) || ciCategory(m) === 'Macs' ? 'mac' : 'linux'),
    provider: m.provider === undefined ? (name.startsWith('blacksmith') ? 'blacksmith' : name.startsWith('nsc-') ? 'namespace' : m.ephemeral ? 'hub-ci' : null) : m.provider,
    size: m.size || null
  }
}

export function ciModel(ci, now = Date.now()) {
  const sections = ['mac', 'linux'].map((os) => ({ os, name: os === 'mac' ? 'Mac' : 'Linux', fixed: [], elastic: [], unobserved: 0, readinessWarnings: [] }))
  let hidden = ci.hidden_finished || 0, historical = false, dropped = 0
  const historicalTimes = []
  const displaySlot = (slot) => {
    // Source age applies to live slots too. A transport heartbeat or collector
    // tick cannot renew the GitHub observation behind them.
    if (slot.state !== 'unknown' || !['busy', 'idle', 'offline'].includes(slot.last_observed?.state)) {
      if (slot.last_observed) historicalTimes.push(Date.parse(slot.last_observed.observed_at))
      return slot
    }
    // A runner not read for longer than the bound is gone, not capacity: drop it from display and from
    // the staleness age, so one dead ephemeral runner cannot pin the chip stale or inflate its number.
    const seen = Date.parse(slot.last_observed.observed_at)
    if (Number.isFinite(seen) && now - seen > CI_HISTORY_MAX_MS) { dropped++; return { ...slot, state: 'dropped' } }
    historicalTimes.push(seen)
    historical = true
    return { ...slot, state: slot.last_observed.state, authoritativeSlot: slot }
  }
  for (const m of ci.machines || []) {
    const dim = ciDimensions(m), section = sections.find((s) => s.os === dim.os) || sections[1]
    section.readinessWarnings.push(...(m.warnings || []))
    if (dim.provider) {
      let pool = section.elastic.find((p) => p.id === dim.provider)
      if (!pool) section.elastic.push(pool = { id: dim.provider, name: CI_PROVIDERS[dim.provider] || dim.provider, busy: 0, sizes: {} })
      for (const raw of m.slots || []) {
        const slot = displaySlot(raw)
        if (!['busy', 'idle', 'offline'].includes(slot.state)) { if (slot.state !== 'dropped') section.unobserved++; continue }
        // Idle/offline, current or last observed, is finished history; only a slot never read is unobserved.
        if (slot.state !== 'busy') { hidden++; continue }
        pool.busy++
        if (dim.size) pool.sizes[dim.size] = (pool.sizes[dim.size] || 0) + 1
      }
    } else for (const raw of m.slots || []) {
      const slot = displaySlot(raw)
      if (!['busy', 'idle', 'offline'].includes(slot.state)) { if (slot.state !== 'dropped') section.unobserved++; continue }
      const warning = slot.warning ?? (m.warnings || []).some((w) => w.startsWith(`${slot.runner}:`))
      section.fixed.push({ ...slot, machine: m.name, labels: m.labels || slot.labels || [], warning })
    }
  }
  for (const s of sections) {
    s.fixed.sort((a, b) => Number(b.warning) - Number(a.warning) || ({ busy: 0, idle: 1, offline: 2 }[a.state] - { busy: 0, idle: 1, offline: 2 }[b.state]) || (a.runner || '').localeCompare(b.runner || ''))
    s.online = s.fixed.filter((r) => r.state !== 'offline')
    s.offline = s.fixed.filter((r) => r.state === 'offline')
    s.busy = s.fixed.filter((r) => r.state === 'busy').length
    const ready = s.online.filter((r) => !r.warning)
    s.full = ready.length > 0 && ready.every((r) => r.state === 'busy')
    s.elastic.sort((a, b) => Object.keys(CI_PROVIDERS).indexOf(a.id) - Object.keys(CI_PROVIDERS).indexOf(b.id))
    s.running = s.elastic.reduce((n, p) => n + p.busy, 0)
    s.warnings = s.fixed.filter((r) => r.warning)
    s.title = `${s.name}: ${[
      `${s.busy}/${s.online.length} self-hosted busy`,
      s.offline.length ? `${s.offline.length} offline` : null,
      s.warnings.length ? `${s.warnings.map((r) => r.runner).join(', ')}: readiness check failed` : null,
      ...s.readinessWarnings.filter((w) => !s.warnings.some((r) => w.startsWith(`${r.runner}:`))),
      ...s.elastic.filter((p) => p.busy).map((p) => `${p.name} ${p.busy} running`),
      s.unobserved ? `${s.unobserved} not observed` : null
    ].filter(Boolean).join(' · ')}`
  }
  const times = [Date.parse(ci.observed_at), ...historicalTimes]
  const at = times.every(Number.isFinite) ? Math.min(...times) : NaN
  const age = Number.isFinite(at) ? Math.max(0, now - at) : null
  const stale = historical || !['ready', 'not_configured'].includes(ci.state) || (age != null && age > CI_STALE_MS)
  // Data really old (or unknown): the chip says so and shows no number or pips, so nothing old reads as live.
  const expired = age == null || age > CI_HISTORY_MAX_MS
  const minutes = age == null ? null : Math.round(age / 60000)
  return { sections, stale, expired, dropped, minutes, age, hidden, total: sections.reduce((n, s) => n + s.busy + s.running, 0),
    tone: sections.some((s) => s.warnings.length || s.readinessWarnings.length) ? 'bad' : stale ? 'warn' : null,
    title: sections.map((s) => s.title).join('\n') + (stale ? `\nCI data ${minutes == null ? 'age unknown' : `${minutes} min old`}` : '')
      + (dropped ? `\n${dropped} runner${dropped === 1 ? '' : 's'} not seen for over ${CI_HISTORY_MAX_MS / 3600000} h hidden` : '') }
}

function CiPips({ section }) {
  return h('span', { className: 'hermes-ci-grid', 'aria-hidden': true }, ...section.fixed.map((r) => h('span', {
    key: r.id || r.runner, title: `${r.runner}: ${r.warning ? 'readiness check failed' : r.state}`,
    className: `hermes-ci-pip is-${r.warning ? 'warn' : r.state === 'busy' && section.full ? 'full' : r.state}${r.warning && r.state === 'busy' ? ' is-busy-warn' : ''}`
  })))
}

export function CiChip({ model }) {
  return h('span', { className: `hermes-ci-chip${model.stale ? ' is-stale' : ''}`, title: model.title },
    h('span', { className: 'hermes-ci-label' }, model.expired ? 'CI stale' : 'CI'),
    model.tone ? h('span', { className: `hermes-ci-dot is-${model.tone}`, 'data-ci-tone': model.tone }) : null,
    ...(model.expired ? [] : model.sections).flatMap((s, i) => [i ? h('span', { key: 'divider', className: 'hermes-ci-divider' }) : null,
      h('span', { key: s.os, className: 'hermes-ci-section', 'data-ci-os': s.os }, h(CiPips, { section: s }),
        s.running ? h('span', { className: 'hermes-ci-number' }, s.running) : null)]))
}

function CiFixedRow({ slot, section, repairClient, route, onOpen }) {
  const interactive = !!(repairClient && route)
  const title = `${slot.runner} · ${slot.warning ? 'readiness check failed' : SLOT_TITLE[slot.state]}\n${slot.labels.join(', ')}`
  return h('div', { className: 'hermes-ci-row', 'data-machine': slot.machine },
    h('span', { className: 'hermes-ci-name', title: slot.runner }, text(slot.runner)),
    h('span', { className: 'hermes-ci-row-detail' },
      h(interactive ? 'button' : 'span', { type: interactive ? 'button' : undefined, className: 'hermes-ci-slot-action',
        title, 'aria-label': title, 'data-runner-slot': slot.id,
        onClick: interactive ? () => onOpen(slot) : undefined, onMouseEnter: interactive ? () => onOpen(slot) : undefined
      }, h(CiPips, { section: { ...section, fixed: [slot] } })),
      h('span', { className: 'hermes-ci-labels', title: slot.labels.join(', ') }, slot.labels.join(', '))),
    h('span', { className: 'hermes-ci-count' }, `${slot.state === 'busy' ? 1 : 0}/1`))
}

function CiOfflineNote({ section, repairClient, route, onOpen }) {
  const interactive = !!(repairClient && route)
  return h('div', { className: 'hermes-ci-note' },
    section.offline.length ? `${section.offline.length} offline: ` : null,
    ...section.offline.flatMap((slot, i) => [i ? ', ' : null, h(interactive ? 'button' : 'span', {
      key: slot.id || slot.runner, className: 'hermes-ci-offline-name', type: interactive ? 'button' : undefined,
      title: `${slot.runner}: offline`, 'data-runner-slot': slot.id,
      onClick: interactive ? () => onOpen(slot) : undefined, onMouseEnter: interactive ? () => onOpen(slot) : undefined
    }, slot.runner)]),
    section.unobserved ? `${section.offline.length ? ' · ' : ''}${section.unobserved} not observed (no fresh reading)` : null)
}

export function CiPanel({ view, now = Date.now(), repairClient }) {
  const [openSlot, setOpenSlot] = useState(null)
  const model = ciModel(view.ci, now)
  const slotKey = (s) => s.id || s.runner
  const open = openSlot && model.sections.flatMap((s) => s.fixed).find((s) => slotKey(s) === openSlot)
  const onOpen = (slot) => setOpenSlot(slotKey(slot))
  return h('div', { className: 'hermes-ci-panel', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-ci-head' }, h('span', null, 'CI (GitHub Actions)'), h('span', null, `${model.total} running`)),
    h(SectionNote, { section: view.ci }),
    model.stale ? h('div', { className: 'hermes-ci-note', role: 'status' },
      `Last-observed CI display · ${model.minutes == null ? 'age unknown' : `${model.minutes} min old`}; not current capacity.`) : null,
    ...model.sections.map((s) => h('section', { key: s.os, 'data-ci-section': s.os },
      h('div', { className: 'hermes-ci-section-head' }, h('b', null, s.name), h(CiPips, { section: s }),
        h('span', null, `${s.busy}/${s.online.length} self-hosted busy${s.running ? ` · ${s.running} elastic running` : ''}`)),
      ...s.online.toSorted((a, b) => (a.runner || '').localeCompare(b.runner || '')).map((slot) => h(CiFixedRow, { key: slot.id || slot.runner, slot, section: s, repairClient, route: view.ci.route, onOpen })),
      ...s.elastic.map((p) => h('div', { key: p.id, className: 'hermes-ci-row', 'data-ci-provider': p.id },
        h('span', { className: 'hermes-ci-name' }, p.name, ' ', h('span', { className: 'hermes-ci-labels' }, 'elastic')),
        h('span', { className: 'hermes-ci-row-detail' },
          p.busy ? h('span', { className: 'hermes-ci-elastic-strip', 'aria-hidden': true }, ...Array.from({ length: p.busy }, (_, i) => h('i', { key: i }))) : null,
          h('span', { className: 'hermes-ci-labels' }, Object.entries(p.sizes).map(([size, count]) => `${count} × ${size}`).join(' · ') || (p.busy ? `${p.busy} running` : 'idle'))),
        h('span', { className: 'hermes-ci-count' }, p.busy))),
      h(CiOfflineNote, { section: s, repairClient, route: view.ci.route, onOpen }),
      s.readinessWarnings.length ? h('div', { className: 'hermes-ci-note' }, s.readinessWarnings.join(' · ')) : null)),
    open && repairClient && view.ci.route ? h('div', null,
      h('button', { type: 'button', onClick: () => setOpenSlot(null), 'aria-label': 'Close CI runner actions' }, 'Close actions'),
      h(SlotRepair, { key: slotKey(open), slot: open.authoritativeSlot || open, repairClient, route: view.ci.route, sourceError: view.ci.error })) : null,
    h('div', { className: 'hermes-ci-note' }, `${model.hidden} finished elastic registrations and ${view.ci.hidden_deregistered || 0} deregistered runners hidden`),
    h('div', { className: 'hermes-fleet-foot' }, `GitHub observations ${model.age == null ? 'age unknown' : ago(model.age)} · received ${ago(now - view.at)}`))
}
export function SectionNote({ section }) {
  if (section.state === 'ready') return null
  const msg = {
    not_configured: 'Not configured on any connected gateway.',
    unknown: `Unknown: ${section.reason || 'no data yet'}`,
    unavailable: `Unavailable: ${section.reason || 'error'}`,
    stale: `Stale: ${section.reason || 'old data'}`
  }[section.state] || section.state
  return h('div', { className: 'hermes-fleet-note', role: 'status' }, msg)
}

// ── worker lifecycle timeline ────────────────────────────────────────────────────────────────────────────
// `gateways.events` (plugins/runners fleet.worker_events: the autoscaler's ledger, last 24 h, `at` in epoch
// seconds). One tick per event on a 24 h axis ending now. Absent (older gateway) or empty: nothing is drawn.
export const TIMELINE_WINDOW_MS = 24 * 3600 * 1000
export const TIMELINE_LANES = 4
// Closest two ticks of one lane may sit, as a share of the axis: ~5 px of the 680 px minimum panel.
export const TIMELINE_GAP = 0.008
export const EVENT_WORDS = { launched: 'launched', ready: 'ready for scheduling', draining: 'draining', removed: 'removed' }
const LANE_PX = 10

// Share of the axis (0 = window start, 1 = now), or null outside the window.
export function timelineX(atMs, now, windowMs = TIMELINE_WINDOW_MS) {
  const x = (atMs - (now - windowMs)) / windowMs
  return Number.isFinite(x) && x >= 0 && x <= 1 ? x : null
}

// Local wall-clock HH:MM.
export function clockTime(ms) {
  const d = new Date(ms)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

// "worker-3 · draining · consolidating spare capacity · 03:41"
export function eventTip(e) {
  return [text(e.worker), EVENT_WORDS[e.kind] || text(e.kind), text(e.reason).trim(), clockTime(e.at * 1000)].filter(Boolean).join(' · ')
}

// Events -> ticks `{key, worker, kind, at, x, pos, lane, tip}`, oldest first. `x` is the event's time on the
// axis; `pos` is where the tick is drawn. A worker keeps one lane for the whole window, so its life reads left
// to right. Workers are placed in order of their first event (then name), each in the lane where fewest of its
// ticks land within `gap` of a tick already there (lowest lane on a tie): workers acting at the same moment
// stack instead of covering each other. Ticks still closer than `gap` in one lane (one worker launched and
// ready within minutes, or more busy workers than lanes) are drawn `gap` apart, later ones moved right, so
// every tick keeps its own hover target. Same input, same output.
export function timelineTicks(events, now, { windowMs = TIMELINE_WINDOW_MS, lanes = TIMELINE_LANES, gap = TIMELINE_GAP } = {}) {
  if (!Array.isArray(events)) return []
  const ticks = []
  events.forEach((e, i) => {
    if (!e || typeof e.at !== 'number' || typeof e.worker !== 'string' || !e.worker.trim() || !(e.kind in EVENT_WORDS)) return
    const x = timelineX(e.at * 1000, now, windowMs)
    if (x == null) return
    ticks.push({ key: `${e.at}:${e.worker}:${e.kind}:${i}`, worker: e.worker, kind: e.kind, at: e.at, x, pos: x, lane: 0, tip: eventTip(e), i })
  })
  ticks.sort((a, b) => a.at - b.at || a.i - b.i)
  const byWorker = new Map()
  for (const t of ticks) byWorker.set(t.worker, [...(byWorker.get(t.worker) || []), t])
  const order = [...byWorker.keys()].sort((a, b) => byWorker.get(a)[0].at - byWorker.get(b)[0].at || (a < b ? -1 : a > b ? 1 : 0))
  const placed = Array.from({ length: Math.max(1, lanes) }, () => [])
  for (const worker of order) {
    const mine = byWorker.get(worker)
    const clashes = placed.map((xs) => mine.filter((t) => xs.some((x) => Math.abs(x - t.x) < gap)).length)
    const lane = clashes.indexOf(Math.min(...clashes))
    for (const t of mine) t.lane = lane
    placed[lane].push(...mine.map((t) => t.x))
  }
  for (let lane = 0; lane < placed.length; lane++) {
    const row = ticks.filter((t) => t.lane === lane)
    for (let i = 1; i < row.length; i++) row[i].pos = Math.max(row[i].x, row[i - 1].pos + gap)
    // Pushed past "now": pull the tail back from the right edge instead.
    if (row.length && row[row.length - 1].pos > 1) {
      row[row.length - 1].pos = 1
      for (let i = row.length - 2; i >= 0; i--) row[i].pos = Math.max(0, Math.min(row[i].pos, row[i + 1].pos - gap))
    }
  }
  return ticks.map(({ i, ...t }) => t)
}

// Hour labels at local round hours, every `stepHours`: [{x, label}].
export function timelineAxis(now, windowMs = TIMELINE_WINDOW_MS, stepHours = 6) {
  const start = now - windowMs, d = new Date(start), out = []
  d.setMinutes(0, 0, 0)
  if (d.getTime() < start) d.setHours(d.getHours() + 1)
  for (let guard = 0; d.getHours() % stepHours && guard < 24; guard++) d.setHours(d.getHours() + 1)
  for (let guard = 0; d.getTime() <= now && guard < 48; guard++, d.setHours(d.getHours() + stepHours))
    out.push({ x: timelineX(d.getTime(), now, windowMs), label: clockTime(d.getTime()) })
  return out.filter((a) => a.x != null)
}

const pct = (x) => `${(x * 100).toFixed(3)}%`

export function Timeline({ events, now }) {
  const ticks = timelineTicks(events, now)
  if (!ticks.length) return null
  const lanes = Math.max(...ticks.map((t) => t.lane)) + 1
  const axis = timelineAxis(now)
  return h('div', {
    className: 'hermes-fleet-timeline', 'data-timeline': ticks.length, role: 'group',
    'aria-label': `Worker lifecycle, last 24 hours: ${ticks.length} event${ticks.length === 1 ? '' : 's'}`
  },
    h('div', { className: 'hermes-fleet-tl-track', 'data-lanes': lanes, style: { height: `${lanes * LANE_PX}px` } },
      ...axis.map((a) => h('i', { key: `g${a.x}`, className: 'hermes-fleet-tl-grid', 'aria-hidden': 'true', style: { left: pct(a.x) } })),
      ...ticks.map((t) => h('span', {
        key: t.key, className: `hermes-fleet-tl-tick is-${t.kind}`, role: 'img', title: t.tip, 'aria-label': t.tip,
        'data-kind': t.kind, 'data-worker': t.worker, 'data-lane': t.lane,
        style: { left: pct(t.pos), top: `${t.lane * LANE_PX + 1}px` }
      }))),
    // The label slides from left-aligned at the window start to right-aligned at now, so none is cut off.
    h('div', { className: 'hermes-fleet-tl-axis', 'aria-hidden': 'true' },
      ...axis.map((a) => h('span', { key: `l${a.x}`, style: { left: pct(a.x), transform: `translateX(-${pct(a.x)})` } }, a.label))),
    h('div', { className: 'hermes-fleet-tl-legend', 'data-legend': 'worker-events' },
      ...Object.keys(EVENT_WORDS).map((k) => h('span', { key: k, 'data-kind': k },
        h('i', { className: `hermes-fleet-tl-key is-${k}`, 'aria-hidden': 'true' }), EVENT_WORDS[k]))))
}

// Machines that were shut down on purpose get one line under the grid, not a row each: a row of
// dotted slots and hours-old CPU/RAM numbers for a machine that is off reads as "still there".
export function StoppedNote({ machines, now, hiddenProbes = 0, hiddenStopped = 0 }) {
  if (!machines.length && !hiddenProbes && !hiddenStopped) return null
  return h('div', { className: 'hermes-fleet-note hermes-fleet-stopped', 'data-stopped': machines.length },
    hiddenProbes || hiddenStopped ? `${hiddenProbes} probes and ${hiddenStopped} long-stopped machines hidden. ` : null,
    machines.length ? `${machines.length} off: ` : '',
    ...machines.flatMap((m, i) => [i ? ', ' : null, h('span', {
      key: m.name, 'data-machine': m.name,
      title: `stopped: ${m.hold_reason ? text(m.hold_reason) : 'no reason recorded'} (held by ${m.hold_owner ? text(m.hold_owner) : m.hold_by ? text(m.hold_by) : 'unknown'}, ${typeof m.hold_at === 'number' ? ago(now - m.hold_at) : 'time unknown'}); machine is off (${text(m.reason)})`
    }, text(m.name))]))
}
