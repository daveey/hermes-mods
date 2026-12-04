// Merge queues: native GitHub merge queues, merge trains and PR queues of the repos the gateway's
// merge-queues.yaml names (plugins/merge-queues), as an `MQ` status-bar chip beside CI and a popover panel.
// Single-file module: no relative imports. Data: GET /api/plugins/merge-queues/v1/status?range=6h|24h|7d,
// pushed as `plugin.merge_queues.snapshot` while this window reads it.
import {
  host,
  useQuery,
  useQueryClient,
  STATUSBAR_AREAS,
  PALETTE_AREA,
  Popover,
  PopoverTrigger,
  PopoverContent,
  StatusDot
} from '@hermes/plugin-sdk'
import { createElement as h, useState, useEffect, useMemo, useSyncExternalStore } from 'react'

const BAR =
  'inline-flex h-full items-center gap-1.5 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
// Pushes: the gateway checks every 15 s and pushes on change (60 s heartbeat) while a window read GET /v1/status in
// the last 5 minutes. While pushes from a connection's gateway keep arriving (the last within PUSH_TRUST_MS) it is
// not polled, only read every SAFETY_MS (which renews the gateway's interest); when they stop, POLL_MS polls resume.
export const SNAPSHOT_EVENT = 'plugin.merge_queues.snapshot'
export const PUSH_TRUST_MS = 120000
export const SAFETY_MS = 240000
export const POLL_MS = 30000
export const BACKOFF_MAX_MS = 300000
export const REQUEST_TIMEOUT_MS = 8000
export const STALE_MS = 120000
export const RANGES = ['6h', '24h', '7d']
export const MAX_PIPS = 6
export const PIP_ORDER = ['blocked', 'stalled', 'checks', 'review', 'mergeable', 'queued']
const QUERY_KEY = ['merge-queues', 'status']
const text = (v, n = 300) => String(v ?? '').slice(0, n)

let os = null
function openExternal(url) {
  if (typeof url !== 'string' || !/^https:\/\//.test(url)) return
  try { Promise.resolve(os?.openExternal?.(url)).catch(() => {}) } catch { /* no browser bridge */ }
}

// -- formatting -----------------------------------------------------------------------------------------------------
export function fmtDur(s) {
  if (s == null || !Number.isFinite(s)) return '—'
  s = Math.max(0, Math.round(s))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) { const m = Math.floor((s % 3600) / 60); return `${Math.floor(s / 3600)}h${m ? ` ${m}m` : ''}` }
  const hr = Math.floor((s % 86400) / 3600)
  return `${Math.floor(s / 86400)}d${hr ? ` ${hr}h` : ''}`
}
export function fmtAgo(ms) {
  if (ms == null || !Number.isFinite(ms)) return 'never'
  return ms < 5000 ? 'just now' : `${fmtDur(ms / 1000)} ago`
}
const fmtK = (n) => (n == null ? '—' : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n))

const isHubConn = (id, hubId = null) =>
  (!!hubId && id === hubId) || id === 'hermes-hub' || (id !== 'local' && /\bhub\b/i.test(String(id || '')))

export function pickHubConnectionId(list) {
  const items = Array.isArray(list)
    ? list.map((g) => (typeof g === 'string' ? { id: g } : g)).filter((g) => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find((g) => g.id === 'hermes-hub')
  if (exact) return exact.id
  const named = items.find(
    (g) => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' && /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`)
  )
  return named ? named.id : null
}

export async function resolveFleetConnectionId(hostRef = host, win = globalThis.window) {
  try {
    const fromGws = pickHubConnectionId(hostRef?.state?.gateways?.get?.())
    if (fromGws) return fromGws
  } catch {}
  try {
    const conns = win?.hermesDesktop?.connections
    if (Array.isArray(conns)) {
      const hit = pickHubConnectionId(conns)
      if (hit) return hit
    } else if (Array.isArray(conns?.list)) {
      const hit = pickHubConnectionId(conns.list)
      if (hit) return hit
    } else if (typeof conns?.list === 'function') {
      const listed = await conns.list()
      const hit = pickHubConnectionId(Array.isArray(listed) ? listed : listed?.connections)
      if (hit) return hit
    }
  } catch {}
  try {
    if (typeof hostRef?.profileRoutes === 'function') {
      const routes = await hostRef.profileRoutes()
      const hit = pickHubConnectionId(
        Array.isArray(routes) ? routes.map((r) => ({ id: r?.connectionId, mode: r?.mode })) : []
      )
      if (hit) return hit
    }
  } catch {}
  return null
}

// -- transport ------------------------------------------------------------------------------------------------------
// One request per connection (the status is gateway-wide, not per profile). A failing connection backs off
// (30 s, 60 s ... 5 min) and keeps its last answer, shown as stale.
export function createTransport(ctx, hostRef = host, clock = () => Date.now()) {
  const conns = new Map()
  let resolvedHubId = null
  async function fetchConn(id, range, force) {
    const s = conns.get(id) || { id, failures: 0, nextAt: 0 }
    conns.set(id, s)
    const now = clock()
    if (!force && now < s.nextAt) return
    const trusted = s.body && s.body.range === range && !s.dirty &&
      now - (s.liveAt ?? -Infinity) < PUSH_TRUST_MS && now - (s.fetchedAt ?? -Infinity) < SAFETY_MS
    if (!force && trusted) return
    try {
      const body = await ctx.rest(`/v1/status?range=${encodeURIComponent(range)}`,
        { connectionId: id, timeoutMs: REQUEST_TIMEOUT_MS })
      if (body?.contract_version !== 1 || !Array.isArray(body.repos) || !body.summary) throw Error('Invalid merge-queues response')
      conns.set(id, { ...conns.get(id), body, at: clock(), fetchedAt: clock(), failures: 0, nextAt: 0, error: null, dirty: false })
    } catch (e) {
      const failures = s.failures + 1
      const status = e?.status ?? e?.statusCode
      conns.set(id, { ...conns.get(id), failures,
        error: status === 404 || /^404/.test(e?.message || '') ? 'merge-queues plugin not installed on this gateway' : text(e?.message || 'unreachable'),
        nextAt: clock() + Math.min(POLL_MS * 2 ** (failures - 1), BACKOFF_MAX_MS) })
    }
  }
  async function connectionIds() {
    const routes = (await hostRef.profileRoutes?.()) || []
    const ids = [...new Set(routes.map((r) => r?.connectionId).filter((x) => typeof x === 'string' && x.trim()))]
    resolvedHubId = await resolveFleetConnectionId(hostRef)
    if (resolvedHubId && !ids.includes(resolvedHubId)) ids.unshift(resolvedHubId)
    for (const k of conns.keys()) if (!ids.includes(k)) conns.delete(k)
    return ids
  }
  async function poll(range = '24h', { force = false } = {}) {
    const ids = await connectionIds()
    await Promise.all(ids.map((id) => fetchConn(id, range, force)))
    return view(range)
  }
  // A push names its gateway process (`feed`); apply it to the connection whose last answer came from it.
  function applyPush(p, range = '24h') {
    if (!p || typeof p.feed !== 'string') return false
    const now = clock()
    let changed = false
    for (const [id, s] of conns) {
      if (s.body?.feed !== p.feed) continue
      const got = p.statuses && typeof p.statuses === 'object' ? p.statuses[range] : null
      if (got && got.contract_version === 1 && Array.isArray(got.repos)) {
        conns.set(id, { ...s, body: got, at: now, liveAt: now, failures: 0, nextAt: 0, error: null, dirty: false })
        changed = true
      } else if (p.heartbeat) {
        conns.set(id, { ...s, liveAt: now }) // nothing moved but waits, which the panel computes itself
      } else {
        conns.set(id, { ...s, liveAt: now, dirty: true }) // too big, or another range: read it next poll
      }
    }
    return changed
  }
  async function refresh(range = '24h') {
    const ids = await connectionIds()
    const configured = ids.filter((id) => conns.get(id)?.body?.configured)
    const targets = configured.length ? configured : ids
    const results = await Promise.all(targets.map(async (id) => {
      try { await ctx.rest('/v1/refresh', { connectionId: id, method: 'POST', body: {}, timeoutMs: REQUEST_TIMEOUT_MS }); return null }
      catch (e) { return text(e?.message || 'refresh failed', 120) }
    }))
    return results.find(Boolean) || null
  }
  function view(range = '24h') {
    return pick([...conns.values()], range, clock(), resolvedHubId)
  }
  return { poll, applyPush, refresh, view, conns }
}

// The connection to show: hermes-hub first when configured, else the freshest configured one, else whatever answered.
export function pick(states, range, now = Date.now(), hubId = null) {
  const answered = states.filter((s) => s.body)
  const configured = answered.filter((s) => s.body.configured)
    .sort((a, b) => Number(isHubConn(b.id, hubId)) - Number(isHubConn(a.id, hubId)) || (b.body.generated_at || 0) - (a.body.generated_at || 0))
  const fallback = [...answered].sort((a, b) => Number(isHubConn(b.id, hubId)) - Number(isHubConn(a.id, hubId)))
  const s = configured[0] || fallback[0]
  if (!s) {
    const err = states.find((x) => x.error)
    return { status: null, error: err ? err.error : null, range, connectionId: null }
  }
  return { status: s.body, error: s.error || null, range, connectionId: s.id, fetchedAt: s.at, now }
}

const transports = new WeakMap()
export function transportFor(ctx) {
  let t = transports.get(ctx)
  if (!t) transports.set(ctx, (t = createTransport(ctx)))
  return t
}

// -- model ----------------------------------------------------------------------------------------------------------
// Waits keep growing between snapshots: recompute them from enqueued_at.
export function liveWait(entry, nowMs) {
  if (entry?.enqueued_at) return Math.max(0, nowMs / 1000 - entry.enqueued_at)
  return entry?.wait_s ?? null
}
export function pipState(e) {
  if (e.stalled) return 'stalled'
  if (e.state === 'UNMERGEABLE' || e.state === 'LOCKED' || e.slowest?.phase === 'failed') return 'blocked'
  if (e.state === 'AWAITING_REVIEW') return 'review'
  if (e.state === 'MERGEABLE') return 'mergeable'
  if (e.state === 'AWAITING_CHECKS') return 'checks'
  return 'queued'
}
export function isWaitingEntry(e) {
  return pipState(e) === 'queued'
}
export function stateLabel(state, hasTrain = false) {
  if (state === 'blocked') return hasTrain ? 'held' : 'blocked'
  if (state === 'stalled') return 'stalled'
  if (state === 'checks') return hasTrain ? 'testing' : 'checks'
  if (state === 'review') return 'needs review'
  if (state === 'mergeable') return 'ready'
  return 'waiting'
}
// Bounded-width pip strip: individual 4px pips for small queues (<= MAX_PIPS); for larger queues,
// small state buckets (<= 2) stay individual pips and larger buckets merge into a single count pip.
export function compactPips(entries) {
  const list = entries || []
  if (!list.length) return []
  if (list.length <= MAX_PIPS) return list.map((e) => ({ state: pipState(e), count: 1 }))
  const counts = Object.fromEntries(PIP_ORDER.map((k) => [k, 0]))
  for (const e of list) counts[pipState(e)] = (counts[pipState(e)] || 0) + 1
  const out = []
  for (const state of PIP_ORDER) {
    const n = counts[state]
    if (!n) continue
    if (n <= 2) {
      for (let i = 0; i < n; i++) out.push({ state, count: 1 })
    } else {
      out.push({ state, count: n })
    }
  }
  return out
}
export function summarizeEntries(entries, nowMs) {
  const list = entries || []
  const counts = Object.fromEntries(PIP_ORDER.map((k) => [k, 0]))
  const active = []
  const waiting = []
  let hasTrain = false
  for (const e of list) {
    const st = pipState(e)
    counts[st] = (counts[st] || 0) + 1
    if (e.train_state) hasTrain = true
    if (st === 'queued') waiting.push(e)
    else active.push(e)
  }
  const waitingWaits = waiting.filter((e) => e.alarm !== false).map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const allWaitingWaits = waiting.map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const laneMap = new Map()
  for (const e of waiting) {
    const key = e.lane || ''
    const cur = laneMap.get(key) || { lane: key, count: 0, minPos: Infinity, maxPos: -Infinity }
    cur.count += 1
    const pos = e.lane_position ?? e.position
    if (typeof pos === 'number' && Number.isFinite(pos)) {
      if (pos < cur.minPos) cur.minPos = pos
      if (pos > cur.maxPos) cur.maxPos = pos
    }
    laneMap.set(key, cur)
  }
  const waitingLanes = [...laneMap.values()].map((l) => ({
    lane: l.lane,
    count: l.count,
    minPos: Number.isFinite(l.minPos) ? l.minPos : null,
    maxPos: Number.isFinite(l.maxPos) ? l.maxPos : null
  }))
  const badges = PIP_ORDER.filter((st) => counts[st] > 0).map((st) => ({
    state: st,
    count: counts[st],
    label: `${counts[st]} ${stateLabel(st, hasTrain)}`
  }))
  return {
    total: list.length,
    counts,
    badges,
    active,
    waiting,
    hasTrain,
    waitingOldestS: waitingWaits.length ? Math.max(...waitingWaits) : (allWaitingWaits.length ? Math.max(...allWaitingWaits) : null),
    waitingNewestS: allWaitingWaits.length ? Math.min(...allWaitingWaits) : null,
    waitingAlarmOldestS: waitingWaits.length ? Math.max(...waitingWaits) : null,
    waitingLanes
  }
}
export function staleMs(status, nowMs) {
  return status?.generated_at ? nowMs - status.generated_at * 1000 : null
}
export function isManualEntry(repo, entry) {
  return repo?.mode === 'pr_queue' && entry?.alarm === false
}
export function partitionEntries(repos) {
  const queued = []
  const manual = []
  for (const r of repos || []) {
    for (const e of r?.entries || []) {
      if (isManualEntry(r, e)) manual.push(e)
      else queued.push(e)
    }
  }
  return { queued, manual }
}
export function chipModel(v, nowMs = Date.now()) {
  const s = v?.status
  if (!s) return { label: 'MQ', count: 0, wait: null, pips: [], tone: v?.error ? 'warn' : null, dim: true,
    title: v?.error ? `Merge queues: ${v.error}` : 'Merge queues: loading' }
  if (!s.configured) return { label: 'MQ', count: 0, wait: null, pips: [], tone: s.config_error ? 'warn' : null, dim: true,
    title: s.config_error ? `Merge queues: ${s.config_error}` : 'Merge queues: not configured on this gateway' }
  const { queued, manual } = partitionEntries(s.repos)
  const sum = summarizeEntries(queued, nowMs)
  const alarmed = queued.filter((e) => e.alarm !== false).map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const wait = alarmed.length ? Math.max(...alarmed) : null
  const age = staleMs(s, nowMs)
  let tone = s.summary?.severity === 'bad' ? 'bad' : s.summary?.severity === 'warn' ? 'warn' : null
  if (!tone && age != null && age > STALE_MS) tone = 'warn'
  const count = manual.length > 0 ? queued.length : (s.summary?.total_queued ?? queued.length)
  const top = (s.bottlenecks || [])[0]
  const breakdown = sum.badges.length ? ` (${sum.badges.map((b) => b.label).join(', ')})` : ''
  const manualNote = manual.length ? `${manual.length} manual open PR${manual.length === 1 ? '' : 's'}` : null
  const title = [`Merge queues: ${count} queued${breakdown}${wait != null ? `, oldest ${fmtDur(wait)}` : ''}`,
    manualNote, top ? top.title : null, age != null && age > STALE_MS ? `data ${fmtAgo(age)}` : null].filter(Boolean).join(' · ')
  return { label: 'MQ', count, wait: count && wait != null && wait >= 60 ? wait : null,
    pips: compactPips(queued), tone, dim: count === 0, title }
}
const MODE = { native_mq: 'Native MQ', merge_train: 'Merge Train', pr_queue: 'Open PRs (manual)', auto: 'Auto' }
export function modePill(r) {
  const base = MODE[r.mode] || r.mode
  return r.mode === 'native_mq' && r.strategy ? `${base} · ${r.strategy}` : base
}
export function shortRepo(name) { return text(name).split('/').pop() }
export function checkLine(e) {
  const s = e.slowest
  if (!s) return null
  return [s.name, `${s.phase} ${fmtDur(s.elapsed_s)}`, s.runner, s.step && s.phase !== 'queued' ? s.step : null]
    .filter(Boolean).join(' · ')
}
export function waitTone(sec) {
  const warn = 1800, crit = 3600
  if (sec == null) return ''
  return sec >= crit ? 'is-crit' : sec >= warn ? 'is-warn' : ''
}
export function expandedByDefault(r) {
  return (r.depth || 0) > 0 || r.main_health?.state === 'failure' || r.severity === 'blocked'
}
export function isIdleClearRepo(r) {
  return !(r.depth > 0) && !(r.entries?.length) && !(r.train_candidates?.length) &&
    !r.error && r.severity !== 'blocked' && r.main_health?.state !== 'failure'
}

// -- components -----------------------------------------------------------------------------------------------------
// CSS tooltips only (data-tip): native `title` tooltips are not used inside the popover.
const tip = (t) => (t ? { 'data-tip': text(t, 400) } : {})

function Ext({ url, children, className = 'hermes-mq-link', label }) {
  if (!url) return h('span', { className }, children)
  return h('a', { href: url, className, 'aria-label': label,
    onClick: (e) => { e.preventDefault(); e.stopPropagation(); openExternal(url) } }, children)
}

export function Chip({ model }) {
  return h('span', { className: `hermes-mq-chip${model.dim ? ' is-dim' : ''}` },
    h('span', { className: 'hermes-mq-chip-label' }, `MQ ${model.count}`),
    model.wait != null ? h('span', { className: 'hermes-mq-chip-wait' }, `· ${fmtDur(model.wait)}`) : null,
    model.pips.length ? h('span', { className: 'hermes-mq-pips', 'aria-hidden': true },
      ...model.pips.map((p, i) => p.count > 1
        ? h('span', { key: `${p.state}-${i}`, className: `hermes-mq-pip-count is-${p.state}` }, String(p.count))
        : h('span', { key: `${p.state}-${i}`, className: `hermes-mq-pip is-${p.state}` }))) : null)
}

function Header({ v, range, setRange, onRefresh, refreshing, refreshError, nowMs }) {
  const s = v.status
  const age = staleMs(s, nowMs)
  const rl = s?.rate_limit?.remaining
  return h('div', { className: 'hermes-mq-head' },
    h('span', { className: 'hermes-mq-title' }, 'MERGE QUEUES'),
    h('span', { className: 'hermes-mq-ranges', role: 'group', 'aria-label': 'Range' },
      ...RANGES.map((r) => h('button', { key: r, type: 'button', 'aria-pressed': r === range,
        className: `hermes-mq-range${r === range ? ' is-on' : ''}`, onClick: () => setRange(r) }, r))),
    h('span', { className: 'hermes-mq-spacer' }),
    s?.generated_at ? h('span', { className: `hermes-mq-fresh${age > STALE_MS ? ' is-stale' : ''}`,
      ...tip(s.stale_reason ? `Stale: ${s.stale_reason}` : 'Time of the last GitHub poll') }, `updated ${fmtAgo(age)}`) : null,
    rl != null ? h('span', { className: `hermes-mq-rate${rl < 1000 ? ' is-low' : ''}`,
      ...tip(`GitHub API requests left this hour: ${rl}${s.poll_interval_s ? ` · polling every ${s.poll_interval_s}s` : ''}`) },
    `API ${fmtK(rl)}`) : null,
    h('button', { type: 'button', className: 'hermes-mq-refresh', disabled: refreshing || !s?.configured,
      'aria-label': 'Refresh now', onClick: onRefresh, ...tip(refreshError || 'Poll GitHub now') }, refreshing ? '…' : '↻'))
}

function Kpi({ label, value, sub, tone, dataKpi }) {
  return h('div', { className: `hermes-mq-kpi${tone ? ` is-${tone}` : ''}`, ...(dataKpi ? { 'data-kpi': dataKpi } : {}) },
    h('div', { className: 'hermes-mq-kpi-label' }, label),
    h('div', { className: 'hermes-mq-kpi-value' }, value),
    sub ? h('div', { className: 'hermes-mq-kpi-sub' }, sub) : null)
}

export function runnerWaitLine(pools) {
  return (pools || []).filter((p) => p.queued || p.in_progress)
    .map((p) => `${p.short || p.pool} ${fmtDur(p.queued ? p.max_wait_s : (p.median_wait_s ?? 0))}`).join(' · ')
}

function Kpis({ s, range, wait, queuedSum, backedUpCount, manualCount }) {
  const sum = s.summary
  const rw = runnerWaitLine(sum.runner_wait)
  const hasQueuedJobs = (sum.runner_wait || []).some((p) => p.queued > 0)
  let aggText
  if (queuedSum.badges.length) {
    aggText = queuedSum.badges.map((b) => b.label).join(' · ')
    if (manualCount > 0) aggText += ` · +${manualCount} manual PR${manualCount === 1 ? '' : 's'}`
  } else if (manualCount > 0) {
    aggText = `${manualCount} manual open PR${manualCount === 1 ? '' : 's'}`
  } else {
    aggText = 'nothing waiting'
  }
  const backedVal = backedUpCount > 0 && wait != null
    ? h('span', { className: 'hermes-mq-kpi-valrow' }, String(backedUpCount), h('span', { className: 'hermes-mq-kpi-inline' }, `oldest ${fmtDur(wait)}`))
    : String(backedUpCount)
  return h('div', { className: 'hermes-mq-kpis' },
    h(Kpi, { label: 'Backed up', value: backedVal, sub: aggText, dataKpi: 'backed-up',
      tone: backedUpCount > 0 && wait != null && wait >= 3600 ? 'crit' : backedUpCount > 0 && wait != null && wait >= 1800 ? 'warn' : null }),
    h(Kpi, { label: `Throughput · ${range}`, value: `${sum.merged} merged`, sub: `${sum.merges_per_hour} PRs/hr` }),
    h(Kpi, { label: 'Cycle time', value: sum.cycle_median_s != null ? `${fmtDur(sum.cycle_median_s)} median` : '—',
      sub: sum.cycle_p90_s != null ? `p90 ${fmtDur(sum.cycle_p90_s)}` : 'no merges yet' }),
    h(Kpi, { label: 'Runner wait', value: rw || 'no CI jobs',
      sub: rw ? (hasQueuedJobs ? 'queued jobs: longest wait' : 'median start wait') : null,
      tone: (sum.runner_wait || []).some((p) => p.queued && p.max_wait_s >= 300) ? 'warn' : null }))
}

function Banner({ bottlenecks }) {
  if (!bottlenecks?.length) return null
  return h('div', { className: 'hermes-mq-banners', role: 'alert' },
    ...bottlenecks.slice(0, 4).map((b, i) => h('div', { key: i, className: `hermes-mq-banner is-${b.severity}`, 'data-kind': b.kind },
      h('div', { className: 'hermes-mq-banner-text' },
        h('strong', null, text(b.title, 200)), h('span', null, text(b.detail, 300))),
      b.url ? h(Ext, { url: b.url, className: 'hermes-mq-open', label: `Open ${b.title}` }, 'Open ↗') : null)))
}

function Segments({ e, maxS }) {
  const seg = e.segments
  if (!seg) return h('span', { className: `hermes-mq-bar is-${pipState(e)}` }, h('span', { style: { width: '100%' } }))
  const total = Math.max(1, seg.wait_s + seg.run_s, maxS)
  const pct = (x) => `${Math.max(x > 0 ? 3 : 0, (100 * x) / total).toFixed(1)}%`
  return h('span', { className: 'hermes-mq-bar', ...tip(`runner wait ${fmtDur(seg.wait_s)} · CI ${fmtDur(seg.run_s)}${seg.failed ? ' · failed' : ''}`) },
    h('span', { className: 'is-wait', style: { width: pct(seg.wait_s) } }),
    h('span', { className: seg.failed ? 'is-fail' : 'is-run', style: { width: pct(seg.run_s) } }))
}

const STATE_WORD = { MERGEABLE: 'mergeable', AWAITING_CHECKS: 'checks', AWAITING_REVIEW: 'needs review', QUEUED: 'queued', UNMERGEABLE: 'blocked', LOCKED: 'locked' }

function EntryRow({ e, nowMs, maxS, muted = false }) {
  const wait = liveWait(e, nowMs)
  const line = checkLine(e)
  const st = pipState(e)
  return h('div', { className: `hermes-mq-entry${muted ? ' is-muted' : ''}`, 'data-entry': e.number ?? '', 'data-state': st },
    h('span', { className: 'hermes-mq-pos' }, e.lane_position != null ? `${e.lane || ''} #${e.lane_position}`.trim() : e.train_state ? (e.lane || '—') : `#${e.position}`),
    h('span', { className: 'hermes-mq-pr' },
      e.number ? h(Ext, { url: e.url, className: 'hermes-mq-link hermes-mq-prnum', label: `Open PR ${e.number}` }, `#${e.number}`) : null,
      h('span', { className: 'hermes-mq-prtitle', ...tip(e.title) }, text(e.title, 70)),
      e.candidates?.length ? h('span', { className: 'hermes-mq-cands', ...tip(`Train carries ${e.candidates.map((n) => `#${n}`).join(', ')}`) },
        `${e.candidates.length} PR${e.candidates.length === 1 ? '' : 's'}`) : null),
    h('span', { className: `hermes-mq-state is-${st}` }, e.train_state || (e.stalled ? 'stalled' : STATE_WORD[e.state] || text(e.state, 20).toLowerCase())),
    h('span', { className: `hermes-mq-wait ${e.alarm === false ? '' : waitTone(wait)}` }, fmtDur(wait)),
    e.train_state ? h('span', { className: 'hermes-mq-position-text', ...tip(e.position_text) }, text(e.position_text, 100)) : h(Segments, { e, maxS }),
    e.hold_reason ? h('div', { className: `hermes-mq-check ${st === 'review' ? 'is-review' : 'is-failed'}` }, text(e.hold_reason, 300)) : null,
    line ? h('div', { className: `hermes-mq-check is-${e.slowest.phase}` },
      h(Ext, { url: e.slowest.url, label: `Open check ${e.slowest.name}` }, `${line} ↗`)) : null)
}

function waitingMetaText(sum) {
  const lanes = sum.waitingLanes.filter((l) => l.lane)
  if (lanes.length > 1) return lanes.map((l) => `${l.lane} ${l.count}`).join(' · ')
  if (lanes.length === 1) {
    const l = lanes[0]
    const span = l.minPos != null && l.maxPos != null ? (l.minPos === l.maxPos ? `#${l.minPos}` : `#${l.minPos}–#${l.maxPos}`) : null
    return [l.lane, span].filter(Boolean).join(' · ')
  }
  const single = sum.waitingLanes[0]
  if (single && single.minPos != null && single.maxPos != null) {
    return single.minPos === single.maxPos ? `pos #${single.minPos}` : `pos #${single.minPos}–#${single.maxPos}`
  }
  return null
}

function WaitingRow({ e, nowMs }) {
  const wait = liveWait(e, nowMs)
  const line = checkLine(e)
  const st = pipState(e)
  const pos = e.lane_position != null ? `${e.lane || ''} #${e.lane_position}`.trim() : e.train_state ? (e.lane || '—') : `#${e.position}`
  return h('div', { className: 'hermes-mq-entry hermes-mq-entry-compact is-muted', 'data-entry': e.number ?? '', 'data-state': 'queued' },
    h('span', { className: 'hermes-mq-pos', ...tip(e.position_text) }, pos),
    h('span', { className: 'hermes-mq-pr' },
      e.number ? h(Ext, { url: e.url, className: 'hermes-mq-link hermes-mq-prnum', label: `Open PR ${e.number}` }, `#${e.number}`) : null,
      h('span', { className: 'hermes-mq-prtitle', ...tip(e.title) }, text(e.title, 110))),
    h('span', { className: `hermes-mq-wait ${e.alarm === false ? '' : waitTone(wait)}` }, fmtDur(wait)),
    e.hold_reason ? h('div', { className: `hermes-mq-check ${st === 'review' ? 'is-review' : 'is-failed'}` }, text(e.hold_reason, 300)) : null,
    line ? h('div', { className: `hermes-mq-check is-${e.slowest.phase}` },
      h(Ext, { url: e.slowest.url, label: `Open check ${e.slowest.name}` }, `${line} ↗`)) : null)
}

function WaitingGroup({ repo, sum, nowMs, open, onToggle }) {
  if (!sum.waiting.length) return null
  const meta = waitingMetaText(sum)
  const oldest = sum.waitingOldestS
  const tone = waitTone(sum.waitingAlarmOldestS)
  return h('div', { className: `hermes-mq-waiting${open ? ' is-open' : ''}`, 'data-waiting-group': repo },
    h('button', {
      type: 'button',
      className: 'hermes-mq-waiting-toggle',
      'aria-expanded': open,
      'data-waiting-toggle': repo,
      onClick: onToggle
    },
    h('span', { className: 'hermes-mq-waiting-chev', 'aria-hidden': true }, open ? '▾' : '▸'),
    h('span', { className: 'hermes-mq-pip is-queued', 'aria-hidden': true }),
    h('span', { className: 'hermes-mq-waiting-count' }, `${sum.waiting.length} waiting`),
    meta ? h('span', { className: 'hermes-mq-waiting-meta' }, meta) : null,
    h('span', { className: 'hermes-mq-spacer' }),
    oldest != null ? h('span', { className: `hermes-mq-waiting-age ${tone}` }, `oldest ${fmtDur(oldest)}`) : null,
    h('span', { className: 'hermes-mq-waiting-action' }, open ? 'Hide' : 'Show')),
    open ? h('div', { className: 'hermes-mq-waiting-list' },
      ...sum.waiting.map((e, i) => h(WaitingRow, { key: `wait-${e.number}-${i}`, e, nowMs }))) : null)
}

function RepoCard({ r, nowMs, open, onToggle, waitingOpen, onToggleWaiting }) {
  const mh = r.main_health
  const tp = r.throughput || {}
  const entries = r.entries || []
  const isManualRepo = r.mode === 'pr_queue'
  const sum = summarizeEntries(entries, nowMs)
  const wait = entries.filter((e) => e.alarm !== false).map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const oldest = wait.length ? Math.max(...wait) : null
  const maxS = Math.max(0, ...entries.map((e) => (e.segments ? e.segments.wait_s + e.segments.run_s : 0)))
  // Only surface runner pool pills in the repo header when jobs are actually queued.
  const pools = Object.entries(r.runner_wait || {}).filter(([, w]) => w.queued > 0)
  const hasBody = open && (Boolean(r.error) || entries.length > 0 || Boolean(r.train_candidates?.length) || !entries.length)
  return h('section', { className: `hermes-mq-repo is-${r.severity || 'idle'}${open ? ' is-open' : ''}`, 'data-repo': r.repo },
    h('div', { className: 'hermes-mq-repo-head' },
      h('button', { type: 'button', className: 'hermes-mq-toggle', 'aria-expanded': open, 'aria-label': `${open ? 'Collapse' : 'Expand'} ${r.repo}`, onClick: onToggle }, open ? '▾' : '▸'),
      h(Ext, { url: r.queue_url || r.url, className: 'hermes-mq-repo-name', label: `Open ${r.repo}` }, shortRepo(r.repo)),
      h('span', { className: `hermes-mq-pill${isManualRepo ? ' is-manual' : ''}`,
        ...(isManualRepo ? tip('Monitor-only open PRs (no automated merge queue); manual PRs do not count toward Backed up') : {}) }, modePill(r)),
      mh ? h('span', { className: `hermes-mq-main is-${mh.state}`, ...tip(`${mh.workflow || 'main health'}: ${mh.conclusion || mh.state}${mh.running ? ' (a run is in progress)' : ''}`) },
        h(Ext, { url: mh.url, label: `Open ${r.branch} health` }, `${r.branch} ${mh.state === 'success' ? '✓' : '✗'}`)) : null,
      r.depth
        ? h('span', { className: 'hermes-mq-agg', 'data-agg': r.repo, ...tip(isManualRepo ? `${r.depth} open PR${r.depth === 1 ? '' : 's'}` : `${r.depth} total in queue`) },
          ...(sum.badges.length
            ? sum.badges.map((b) => h('span', { key: b.state, className: `hermes-mq-badge is-${b.state}` }, b.label))
            : [h('span', { key: 'depth', className: 'hermes-mq-depth' }, isManualRepo ? `${r.depth} open` : `${r.depth} queued`)]),
          oldest != null ? h('span', { className: `hermes-mq-oldest ${waitTone(oldest)}` }, fmtDur(oldest)) : null)
        : h('span', { className: 'hermes-mq-depth is-clear' }, isManualRepo ? 'no open PRs' : 'clear'),
      h('span', { className: 'hermes-mq-spacer' }),
      tp.merged != null ? h('span', { className: 'hermes-mq-tp', ...tip(`Merged in range: ${tp.merged} · 24h: ${tp.merged_24h}${tp.cycle_median_s != null ? ` · median cycle ${fmtDur(tp.cycle_median_s)}` : ''}`) },
        `${tp.merged} merged${tp.cycle_median_s != null ? ` · ${fmtDur(tp.cycle_median_s)}` : ''}`) : null,
      ...pools.map(([pool, w]) => h('span', { key: pool, className: `hermes-mq-poolpill${w.max_wait_s >= 300 ? ' is-warn' : ''}`,
        ...tip(`${pool}: ${w.queued} queued, ${w.in_progress} running`) }, `${pool.replace(/^Blacksmith /, '').replace(/^GitHub /, 'GH ').replace(/^Self-hosted /, 'SH ')} ${fmtDur(w.max_wait_s)}`))),
    hasBody ? h('div', { className: 'hermes-mq-repo-body' },
      r.error ? h('div', { className: 'hermes-mq-error' }, text(r.error, 200)) : null,
      sum.active.length ? h('div', { className: 'hermes-mq-entries' },
        ...sum.active.map((e, i) => h(EntryRow, { key: `${e.number}-${i}`, e, nowMs, maxS }))) : null,
      r.train_candidates?.length ? h('div', { className: 'hermes-mq-testing' },
        h('div', { className: 'hermes-mq-subsection' }, 'Testing now'),
        ...r.train_candidates.map((e, i) => h(EntryRow, { key: `train-${e.number}-${i}`, e, nowMs, maxS }))) : null,
      h(WaitingGroup, { repo: r.repo, sum, nowMs, open: waitingOpen, onToggle: onToggleWaiting }),
      !entries.length && !r.error ? h('div', { className: 'hermes-mq-clear' }, isManualRepo ? 'No open PRs.' : 'Queue is clear.') : null) : null)
}

function ClearRepos({ repos }) {
  if (!repos.length) return null
  return h('div', { className: 'hermes-mq-clear-strip', 'data-clear-repos': true },
    h('span', { className: 'hermes-mq-clear-label' }, 'Clear'),
    ...repos.map((r) => h(Ext, {
      key: r.repo,
      url: r.queue_url || r.url,
      className: 'hermes-mq-clear-chip',
      label: `Open ${r.repo}`
    }, shortRepo(r.repo), r.main_health?.state === 'success' ? ' ✓' : '')))
}

function Breakdown({ s, range, open, onToggle }) {
  const rows = s.repos.map((r) => [r.repo, s.time_breakdown?.[r.repo]]).filter(([, b]) => b && (b.jobs?.length || b.pools?.length))
  const summary = rows.filter(([, b]) => b.queue_share != null)
    .map(([repo, b]) => `${shortRepo(repo)} ${Math.round(b.queue_share * 100)}% runner wait`)
  return h('section', { className: `hermes-mq-where${open ? ' is-open' : ''}` },
    h('button', {
      type: 'button',
      className: 'hermes-mq-where-toggle',
      'aria-expanded': open,
      'data-where-toggle': true,
      onClick: onToggle
    },
    h('span', { className: 'hermes-mq-waiting-chev', 'aria-hidden': true }, open ? '▾' : '▸'),
    h('span', { className: 'hermes-mq-where-title' }, `Where time goes · ${range}`),
    summary.length ? h('span', { className: 'hermes-mq-waiting-meta' }, summary.join(' · ')) : null,
    h('span', { className: 'hermes-mq-spacer' }),
    h('span', { className: 'hermes-mq-waiting-action' }, open ? 'Hide' : 'Show')),
    open ? h('div', { className: 'hermes-mq-where-body' },
      rows.length ? null : h('div', { className: 'hermes-mq-clear' }, 'No completed CI jobs recorded in this range yet (the history fills as runs finish).'),
      ...rows.map(([repo, b]) => h('div', { key: repo, className: 'hermes-mq-where-repo' },
        h('div', { className: 'hermes-mq-where-head' },
          h('span', { className: 'hermes-mq-repo-name' }, shortRepo(repo)),
          b.queue_share != null ? h('span', { className: 'hermes-mq-share', ...tip(`Runner queue ${fmtDur(b.queue_s)} vs running ${fmtDur(b.run_s)} (job-seconds)`) },
            h('span', { className: 'is-wait', style: { width: `${(b.queue_share * 100).toFixed(1)}%` } }),
            h('span', { className: 'is-run', style: { width: `${((1 - b.queue_share) * 100).toFixed(1)}%` } })) : null,
          b.queue_share != null ? h('span', { className: 'hermes-mq-sharetext' }, `${Math.round(b.queue_share * 100)}% waiting for runners`) : null),
        b.pools?.length ? h('div', { className: 'hermes-mq-where-pools' },
          ...b.pools.map((p) => h('span', { key: p.pool, className: 'hermes-mq-poolpill' }, `${p.pool} wait ${fmtDur(p.median_queue_s)} (p90 ${fmtDur(p.p90_queue_s)})`))) : null,
        h('div', { className: 'hermes-mq-jobs' },
          ...(b.jobs || []).map((j, i) => h('div', { key: i, className: 'hermes-mq-job' },
            h('span', { className: 'hermes-mq-jobname' }, text(j.workflow && j.workflow !== j.job ? `${j.workflow} / ${j.job}` : j.job, 80)),
            h('span', { className: 'hermes-mq-jobpool' }, j.pool || ''),
            h('span', { className: 'hermes-mq-jobq' }, `wait ${fmtDur(j.median_queue_s)}`),
            h('span', { className: 'hermes-mq-jobr' }, `run ${fmtDur(j.median_run_s)}`),
            h('span', { className: 'hermes-mq-jobn' }, `×${j.n}`))))))) : null)
}

export function Panel({ v, range, setRange, nowMs, onRefresh, refreshing, refreshError, expanded, setExpanded, expandedWaiting, setExpandedWaiting, showWhere, setShowWhere }) {
  const [localWaiting, setLocalWaiting] = useState({})
  const [localWhere, setLocalWhere] = useState(false)
  const waitingMap = expandedWaiting || localWaiting
  const updateWaiting = setExpandedWaiting || setLocalWaiting
  const whereOpen = showWhere ?? localWhere
  const toggleWhere = setShowWhere ? () => setShowWhere(!whereOpen) : () => setLocalWhere((x) => !x)
  const s = v.status
  if (!s) return h('div', { className: 'hermes-mq-note', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } }, v.error ? `Unavailable: ${v.error}` : 'Loading…')
  const head = h(Header, { v, range, setRange, onRefresh, refreshing, refreshError, nowMs })
  if (!s.configured) {
    return h('div', { 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } }, head, h('div', { className: 'hermes-mq-note' }, s.config_error
      ? `merge-queues.yaml is invalid: ${s.config_error}`
      : 'Not configured on this gateway. List repos in ~/.hermes/merge-queues.yaml (see the merge-queues plugin README).'))
  }
  const chip = chipModel(v, nowMs)
  const { queued, manual } = partitionEntries(s.repos)
  const queuedSum = summarizeEntries(queued, nowMs)
  const backedUpCount = manual.length > 0 ? queued.length : (s.summary?.total_queued ?? queued.length)
  const activeRepos = s.repos.filter((r) => !isIdleClearRepo(r))
  const clearRepos = s.repos.filter(isIdleClearRepo)
  return h('div', { className: 'hermes-mq-panel', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } }, head,
    h(Kpis, { s, range, wait: chip.wait, queuedSum, backedUpCount, manualCount: manual.length }),
    h(Banner, { bottlenecks: s.bottlenecks }),
    s.stale && s.stale_reason ? h('div', { className: 'hermes-mq-stale' }, `Data may be stale: ${text(s.stale_reason, 160)}`) : null,
    h('div', { className: 'hermes-mq-repos' },
      ...activeRepos.map((r) => {
        const open = expanded[r.repo] ?? expandedByDefault(r)
        const waitingOpen = Boolean(waitingMap[r.repo])
        return h(RepoCard, {
          key: r.repo,
          r,
          nowMs,
          open,
          onToggle: () => setExpanded({ ...expanded, [r.repo]: !open }),
          waitingOpen,
          onToggleWaiting: () => updateWaiting({ ...waitingMap, [r.repo]: !waitingOpen })
        })
      }),
      h(ClearRepos, { repos: clearRepos })),
    h(Breakdown, { s, range, open: whereOpen, onToggle: toggleWhere }))
}

function useVisible() {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  return visible
}

function useNow(active) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => setNow(Date.now()), 5000)
    return () => clearInterval(t)
  }, [active])
  return now
}

export function onPush(ctx, type, fn) {
  const subscribe = typeof ctx?.onEvent === 'function' ? ctx.onEvent : typeof host?.onEvent === 'function' ? host.onEvent : null
  return subscribe ? subscribe(type, fn) : null
}

// Open state lives per plugin ctx, not per mount: the status bar wraps each contribution in a fresh component
// whenever its area's contribution list changes, and a remount must not close an open panel.
const openStores = new WeakMap()
function openStoreFor(ctx) {
  const k = ctx || openStores
  let s = openStores.get(k)
  if (!s) {
    let v = false
    const subs = new Set()
    s = { get: () => v, set: (x) => { if (v !== !!x) { v = !!x; for (const f of subs) f() } }, subscribe: (f) => { subs.add(f); return () => subs.delete(f) } }
    openStores.set(k, s)
  }
  return s
}
function useOpen(ctx) {
  const s = openStoreFor(ctx)
  return [useSyncExternalStore(s.subscribe, s.get, s.get), s.set]
}

// Closed popover: the chip still needs fresh numbers, but the transport skips requests while pushes arrive.
export function MergeQueues({ ctx }) {
  const [open, setOpen] = useOpen(ctx)
  const [range, setRange] = useState('24h')
  const [expanded, setExpanded] = useState({})
  const [expandedWaiting, setExpandedWaiting] = useState({})
  const [showWhere, setShowWhere] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshError, setRefreshError] = useState(null)
  const visible = useVisible()
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const client = useQueryClient()
  const key = [...QUERY_KEY, range]
  const query = useQuery({
    queryKey: key,
    queryFn: () => transport.poll(range),
    // The transport decides per connection whether a request is due (push-trusted ones are skipped).
    refetchInterval: visible ? POLL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('hermes-show-merge-queues', show)
    return () => window.removeEventListener('hermes-show-merge-queues', show)
  }, [])
  useEffect(() => {
    const off = onPush(ctx, SNAPSHOT_EVENT, (ev) => {
      if (transport.applyPush(ev?.payload, range)) client.setQueryData([...QUERY_KEY, range], transport.view(range))
    })
    return () => { off?.() }
  }, [ctx, transport, client, range])
  const nowMs = useNow(visible)
  const v = query.data || transport.view(range)
  const chip = chipModel(v, nowMs)
  const onRefresh = async () => {
    setRefreshing(true)
    const err = await transport.refresh(range)
    setRefreshError(err)
    // The collector polls GitHub within a few seconds; read the result after it.
    setTimeout(async () => {
      try { client.setQueryData([...QUERY_KEY, range], await transport.poll(range, { force: true })) } finally { setRefreshing(false) }
    }, err ? 0 : 6000)
  }
  return h(Popover, { open, onOpenChange: setOpen },
    h(PopoverTrigger, { asChild: true },
      h('button', { type: 'button', className: BAR, 'data-slot': 'merge-queues-chip', 'aria-label': `Show merge queues: ${chip.title}`, title: chip.title },
        chip.tone ? h(StatusDot, { tone: chip.tone }) : null,
        h(Chip, { model: chip }))),
    h(PopoverContent, {
      side: 'top', align: 'end', sticky: 'always', 'aria-label': 'Merge queues', className: 'hermes-mq-popover',
      // Close on an outside click, Escape or the chip, never because focus moved away (e.g. back to the composer).
      onFocusOutside: (e) => e.preventDefault(),
      'data-selectable-text': 'true',
      style: { width: '780px', maxWidth: 'calc(100vw - 24px)', maxHeight: '76vh', overflowY: 'auto', scrollbarGutter: 'stable', userSelect: 'text', WebkitUserSelect: 'text' }
    }, h(Panel, { v, range, setRange, nowMs, onRefresh, refreshing, refreshError, expanded, setExpanded, expandedWaiting, setExpandedWaiting, showWhere, setShowWhere })))
}

export const CSS = `
.hermes-mq-chip{display:inline-flex;align-items:center;gap:5px;font-size:10px;line-height:1;white-space:nowrap;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-mq-chip.is-dim{opacity:.5}
.hermes-mq-chip-label{font-weight:600;letter-spacing:.03em;color:#a9a9b2;font-variant-numeric:tabular-nums}
.hermes-mq-chip-wait{font-variant-numeric:tabular-nums}
.hermes-mq-pips{display:inline-flex;gap:2.5px;align-items:center;max-width:110px}
.hermes-mq-pip{display:inline-block;width:4.5px;height:4.5px;border-radius:1.5px;background:#6b6b74;flex-shrink:0}
.hermes-mq-pip.is-mergeable{background:#3fb950}.hermes-mq-pip.is-checks{background:#58a6ff}.hermes-mq-pip.is-review{background:#d29922}.hermes-mq-pip.is-queued{background:#8b8b94}
.hermes-mq-pip.is-blocked{background:#f85149}.hermes-mq-pip.is-stalled{background:#d29922}
.hermes-mq-pip-count{display:inline-flex;align-items:center;justify-content:center;min-width:15px;height:13px;padding:0 4px;border-radius:3px;font-size:9px;font-weight:700;line-height:1;font-variant-numeric:tabular-nums;border:1px solid transparent;flex-shrink:0}
.hermes-mq-pip-count.is-blocked{background:rgba(248,81,73,.22);border-color:rgba(248,81,73,.45);color:#ff7b72}
.hermes-mq-pip-count.is-stalled{background:rgba(210,153,34,.22);border-color:rgba(210,153,34,.45);color:#e3b341}
.hermes-mq-pip-count.is-checks{background:rgba(88,166,255,.22);border-color:rgba(88,166,255,.45);color:#79c0ff}
.hermes-mq-pip-count.is-review{background:rgba(210,153,34,.22);border-color:rgba(210,153,34,.45);color:#e3b341}
.hermes-mq-pip-count.is-mergeable{background:rgba(63,185,80,.22);border-color:rgba(63,185,80,.45);color:#56d364}
.hermes-mq-pip-count.is-queued{background:rgba(139,139,148,.22);border-color:rgba(139,139,148,.38);color:#c9c9d1}
.hermes-mq-popover{font-size:12px;padding:12px 14px;color:var(--ui-text-primary,inherit)}
.hermes-mq-panel{display:flex;flex-direction:column;gap:9px}
.hermes-mq-popover [data-tip]{position:relative}
.hermes-mq-popover [data-tip]:hover::after{content:attr(data-tip);position:absolute;left:0;bottom:calc(100% + 4px);z-index:50;max-width:360px;width:max-content;white-space:normal;padding:4px 7px;border-radius:5px;background:var(--ui-bg-elevated,#1f1f24);color:var(--ui-text-primary,#e6e6ea);border:1px solid var(--ui-border,#3a3a42);font-size:11px;font-weight:400;line-height:1.35;pointer-events:none;box-shadow:0 4px 14px rgba(0,0,0,.35)}
.hermes-mq-head{display:flex;align-items:center;gap:8px}
.hermes-mq-title{font-size:11px;font-weight:700;letter-spacing:.08em;color:var(--ui-text-secondary)}
.hermes-mq-ranges{display:inline-flex;border:1px solid var(--ui-border,#3a3a42);border-radius:6px;overflow:hidden;background:rgba(255,255,255,.02)}
.hermes-mq-range{padding:2px 8px;font-size:11px;color:var(--ui-text-secondary);background:transparent;border:none;cursor:pointer}
.hermes-mq-range.is-on{background:var(--chrome-action-hover,#2c2c33);color:var(--ui-text-primary);font-weight:600}
.hermes-mq-spacer{flex:1}
.hermes-mq-fresh,.hermes-mq-rate{font-size:11px;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hermes-mq-fresh.is-stale,.hermes-mq-rate.is-low{color:#d29922}
.hermes-mq-refresh{padding:1px 6px;font-size:13px;border-radius:5px;border:none;background:transparent;color:var(--ui-text-secondary);cursor:pointer}
.hermes-mq-refresh:hover{background:var(--chrome-action-hover)}
.hermes-mq-kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.hermes-mq-kpi{border:1px solid var(--ui-border,#3a3a42);border-radius:7px;padding:7px 9px;min-width:0;background:rgba(255,255,255,.02)}
.hermes-mq-kpi.is-warn{border-color:rgba(210,153,34,.55);background:rgba(210,153,34,.05)}
.hermes-mq-kpi.is-crit{border-color:rgba(248,81,73,.6);background:rgba(248,81,73,.06)}
.hermes-mq-kpi-label{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-tertiary);margin-bottom:2px}
.hermes-mq-kpi-value{font-size:14px;font-weight:600;font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-kpi-valrow{display:inline-flex;align-items:baseline;gap:6px}
.hermes-mq-kpi-inline{font-size:11px;font-weight:500;color:var(--ui-text-secondary)}
.hermes-mq-kpi-sub{font-size:10.5px;color:var(--ui-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:1px}
.hermes-mq-banners{display:flex;flex-direction:column;gap:5px}
.hermes-mq-banner{display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:7px;border:1px solid;border-left-width:3px}
.hermes-mq-banner.is-red{border-color:rgba(248,81,73,.45);border-left-color:#f85149;background:rgba(248,81,73,.08)}
.hermes-mq-banner.is-amber{border-color:rgba(210,153,34,.45);border-left-color:#d29922;background:rgba(210,153,34,.08)}
.hermes-mq-banner-text{flex:1;display:flex;flex-direction:column;gap:1px;min-width:0}
.hermes-mq-banner-text strong{font-size:12px;font-weight:600}
.hermes-mq-banner-text span{color:var(--ui-text-secondary);font-size:11px}
.hermes-mq-open,.hermes-mq-link{cursor:pointer;text-decoration:none;color:inherit}
.hermes-mq-open{white-space:nowrap;font-size:11px;padding:2px 8px;border-radius:5px;border:1px solid rgba(255,255,255,.14);background:rgba(255,255,255,.04)}
.hermes-mq-open:hover{background:rgba(255,255,255,.1)}
.hermes-mq-link:hover,.hermes-mq-repo-name:hover{text-decoration:underline}
.hermes-mq-stale{font-size:11px;color:#d29922;padding:4px 8px;border-radius:5px;background:rgba(210,153,34,.08);border:1px solid rgba(210,153,34,.25)}
.hermes-mq-repos{display:flex;flex-direction:column;gap:7px}
.hermes-mq-repo{border:1px solid var(--ui-border,#3a3a42);border-radius:8px;overflow:hidden;background:rgba(255,255,255,.015)}
.hermes-mq-repo.is-blocked{border-color:rgba(248,81,73,.55)}
.hermes-mq-repo-head{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:7px 9px;background:rgba(255,255,255,.02)}
.hermes-mq-repo.is-open .hermes-mq-repo-head{border-bottom:1px solid rgba(255,255,255,.06)}
.hermes-mq-repo-body{padding:6px 9px 8px;display:flex;flex-direction:column;gap:6px}
.hermes-mq-toggle{width:14px;padding:0;border:none;background:transparent;color:var(--ui-text-tertiary);cursor:pointer;flex-shrink:0}
.hermes-mq-repo-name{font-weight:600;cursor:pointer;color:inherit;text-decoration:none}
.hermes-mq-pill,.hermes-mq-poolpill{font-size:10px;padding:1px 6px;border-radius:9px;background:var(--chrome-action-hover,#2c2c33);color:var(--ui-text-secondary);white-space:nowrap}
.hermes-mq-pill.is-manual{background:transparent;border:1px solid var(--ui-border,#3a3a42);color:var(--ui-text-tertiary)}
.hermes-mq-poolpill.is-warn{color:#d29922;background:rgba(210,153,34,.14)}
.hermes-mq-main{font-size:11px;font-weight:600;white-space:nowrap}
.hermes-mq-main.is-success{color:#3fb950}.hermes-mq-main.is-failure{color:#f85149}
.hermes-mq-agg{display:inline-flex;align-items:center;gap:4px;flex-wrap:wrap}
.hermes-mq-depth,.hermes-mq-tp{font-size:11px;color:var(--ui-text-secondary);white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-mq-depth.is-clear{color:var(--ui-text-tertiary)}
.hermes-mq-badge{font-size:10px;font-weight:600;padding:1px 6px;border-radius:9px;white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-mq-badge.is-blocked{background:rgba(248,81,73,.16);color:#ff7b72}
.hermes-mq-badge.is-stalled{background:rgba(210,153,34,.16);color:#e3b341}
.hermes-mq-badge.is-checks{background:rgba(88,166,255,.16);color:#79c0ff}
.hermes-mq-badge.is-review{background:rgba(210,153,34,.16);color:#e3b341}
.hermes-mq-badge.is-mergeable{background:rgba(63,185,80,.16);color:#56d364}
.hermes-mq-badge.is-queued{background:rgba(139,139,148,.16);color:#b4b4be}
.hermes-mq-oldest{font-size:11px;color:var(--ui-text-secondary);white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-mq-oldest.is-warn{color:#d29922}.hermes-mq-oldest.is-crit{color:#f85149}
.hermes-mq-error{font-size:11px;color:#f85149;padding:2px 0 2px 18px}
.hermes-mq-clear{font-size:11px;color:var(--ui-text-tertiary);padding:2px 0 2px 18px}
.hermes-mq-entries{display:flex;flex-direction:column;gap:2px}
.hermes-mq-entry{display:grid;grid-template-columns:72px minmax(0,1fr) 78px 58px 136px;align-items:center;gap:7px;padding:3.5px 6px;border-radius:5px}
.hermes-mq-entry-compact{grid-template-columns:76px minmax(0,1fr) 58px}
.hermes-mq-entry:hover{background:rgba(255,255,255,.035)}
.hermes-mq-entry.is-muted{opacity:.88}
.hermes-mq-position-text{font-size:10.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary)}
.hermes-mq-pos{color:var(--ui-text-tertiary);font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-mq-pr{display:flex;gap:5px;min-width:0;align-items:center}
.hermes-mq-prnum{font-weight:600;font-variant-numeric:tabular-nums;flex-shrink:0}
.hermes-mq-prtitle{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-secondary)}
.hermes-mq-cands{font-size:10px;padding:0 5px;border-radius:8px;background:rgba(255,255,255,.06);color:var(--ui-text-tertiary);white-space:nowrap;flex-shrink:0}
.hermes-mq-state{font-size:10px;font-weight:600;padding:1.5px 6px;border-radius:9px;text-align:center;white-space:nowrap}
.hermes-mq-state.is-mergeable{background:rgba(63,185,80,.16);color:#56d364}
.hermes-mq-state.is-checks{background:rgba(88,166,255,.16);color:#79c0ff}
.hermes-mq-state.is-review{background:rgba(210,153,34,.16);color:#e3b341}
.hermes-mq-state.is-queued{background:rgba(139,139,148,.15);color:#a9a9b2}
.hermes-mq-state.is-blocked{background:rgba(248,81,73,.16);color:#ff7b72}
.hermes-mq-state.is-stalled{background:rgba(210,153,34,.16);color:#e3b341}
.hermes-mq-wait{font-size:11px;font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.hermes-mq-wait.is-warn{color:#d29922}.hermes-mq-wait.is-crit{color:#f85149}
.hermes-mq-bar{display:flex;height:6px;border-radius:3px;overflow:hidden;background:rgba(139,139,148,.15)}
.hermes-mq-bar>span{height:100%}
.hermes-mq-bar .is-wait,.hermes-mq-share .is-wait{background:#d29922}
.hermes-mq-bar .is-run,.hermes-mq-share .is-run{background:#58a6ff}
.hermes-mq-bar .is-fail{background:#f85149}
.hermes-mq-bar.is-queued>span{background:#6b6b74;opacity:.4}
.hermes-mq-bar.is-blocked>span{background:#f85149;opacity:.5}
.hermes-mq-bar.is-checks>span,.hermes-mq-bar.is-mergeable>span,.hermes-mq-bar.is-stalled>span{background:#58a6ff;opacity:.35}
.hermes-mq-bar.is-review>span{background:#d29922;opacity:.4}
.hermes-mq-check{grid-column:2 / -1;font-size:11px;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-check.is-failed{color:#ff7b72}
.hermes-mq-check.is-review{color:#e3b341}
.hermes-mq-testing{padding-top:4px;border-top:1px solid rgba(255,255,255,.06);display:flex;flex-direction:column;gap:2px}
.hermes-mq-subsection{font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-tertiary);padding:0 6px 2px}
.hermes-mq-waiting{border:1px solid rgba(255,255,255,.08);border-radius:6px;background:rgba(255,255,255,.02);overflow:hidden}
.hermes-mq-waiting-toggle{width:100%;display:flex;align-items:center;gap:7px;padding:6px 8px;border:none;background:transparent;color:inherit;cursor:pointer;text-align:left;font-size:11px}
.hermes-mq-waiting-toggle:hover{background:rgba(255,255,255,.04)}
.hermes-mq-waiting-chev{width:10px;color:var(--ui-text-tertiary);flex-shrink:0}
.hermes-mq-waiting-count{font-weight:600;color:var(--ui-text-primary);font-variant-numeric:tabular-nums}
.hermes-mq-waiting-meta{color:var(--ui-text-tertiary);font-size:10.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-waiting-age{font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap}
.hermes-mq-waiting-age.is-warn{color:#d29922}.hermes-mq-waiting-age.is-crit{color:#f85149}
.hermes-mq-waiting-action{font-size:10px;color:var(--ui-text-tertiary);padding:1px 6px;border-radius:4px;background:rgba(255,255,255,.05);flex-shrink:0}
.hermes-mq-waiting-list{border-top:1px solid rgba(255,255,255,.06);padding:4px 4px 5px 8px;display:flex;flex-direction:column;gap:1px;max-height:260px;overflow-y:auto;background:rgba(0,0,0,.12)}
.hermes-mq-clear-strip{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:5px 9px;border:1px solid rgba(255,255,255,.06);border-radius:7px;background:rgba(255,255,255,.012)}
.hermes-mq-clear-label{font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-tertiary)}
.hermes-mq-clear-chip{font-size:11px;padding:1px 7px;border-radius:9px;background:rgba(255,255,255,.04);color:var(--ui-text-secondary);text-decoration:none;cursor:pointer}
.hermes-mq-clear-chip:hover{background:rgba(255,255,255,.09);color:var(--ui-text-primary)}
.hermes-mq-section{font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-tertiary);margin:4px 0 4px}
.hermes-mq-where{border:1px solid rgba(255,255,255,.07);border-radius:7px;background:rgba(255,255,255,.012);overflow:hidden}
.hermes-mq-where-toggle{width:100%;display:flex;align-items:center;gap:7px;padding:6px 9px;border:none;background:transparent;color:inherit;cursor:pointer;text-align:left}
.hermes-mq-where-toggle:hover{background:rgba(255,255,255,.035)}
.hermes-mq-where-title{font-size:10.5px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-secondary);white-space:nowrap}
.hermes-mq-where-body{border-top:1px solid rgba(255,255,255,.06);padding:8px 10px}
.hermes-mq-where-repo{margin-bottom:8px}
.hermes-mq-where-head{display:flex;align-items:center;gap:8px}
.hermes-mq-share{display:flex;width:140px;height:6px;border-radius:3px;overflow:hidden}
.hermes-mq-sharetext{font-size:11px;color:var(--ui-text-secondary)}
.hermes-mq-where-pools{display:flex;gap:4px;flex-wrap:wrap;margin:4px 0}
.hermes-mq-jobs{display:flex;flex-direction:column;gap:2px}
.hermes-mq-job{display:grid;grid-template-columns:minmax(0,1fr) 120px 80px 80px 40px;gap:6px;font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-mq-jobname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-jobpool{color:var(--ui-text-tertiary)}
.hermes-mq-jobq{color:#d29922}
.hermes-mq-note{padding:8px 2px;color:var(--ui-text-secondary)}
`

export default {
  id: 'merge-queues',
  name: 'Merge queues',
  description: 'Merge queues, merge trains and PR queues of configured repos: depth, waits, bottlenecks and where CI time goes.',
  register(ctx) {
    os = ctx.os || null
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose?.(() => { style.remove(); openStores.delete(ctx) })
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 7.5, render: () => h(MergeQueues, { ctx }) })
    ctx.register({ id: 'show-merge-queues', area: PALETTE_AREA, data: {
      id: 'show-merge-queues', label: 'Show merge queues', keywords: ['merge', 'queue', 'mq', 'train', 'pr', 'ci'],
      run: () => window.dispatchEvent(new window.Event('hermes-show-merge-queues'))
    } })
  }
}
