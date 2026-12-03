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
import { createElement as h, useState, useEffect, useMemo } from 'react'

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
export const MAX_PIPS = 24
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

// -- transport ------------------------------------------------------------------------------------------------------
// One request per connection (the status is gateway-wide, not per profile). A failing connection backs off
// (30 s, 60 s ... 5 min) and keeps its last answer, shown as stale.
export function createTransport(ctx, hostRef = host, clock = () => Date.now()) {
  const conns = new Map()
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
    return pick([...conns.values()], range, clock())
  }
  return { poll, applyPush, refresh, view, conns }
}

// The connection to show: a configured one (freshest snapshot first), else whatever answered, else the error.
export function pick(states, range, now = Date.now()) {
  const answered = states.filter((s) => s.body)
  const configured = answered.filter((s) => s.body.configured)
    .sort((a, b) => (b.body.generated_at || 0) - (a.body.generated_at || 0))
  const s = configured[0] || answered[0]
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
  if (e.state === 'MERGEABLE') return 'mergeable'
  if (e.state === 'AWAITING_CHECKS') return 'checks'
  return 'queued'
}
export function staleMs(status, nowMs) {
  return status?.generated_at ? nowMs - status.generated_at * 1000 : null
}
export function chipModel(v, nowMs = Date.now()) {
  const s = v?.status
  if (!s) return { label: 'MQ', count: 0, wait: null, pips: [], tone: v?.error ? 'warn' : null, dim: true,
    title: v?.error ? `Merge queues: ${v.error}` : 'Merge queues: loading' }
  if (!s.configured) return { label: 'MQ', count: 0, wait: null, pips: [], tone: s.config_error ? 'warn' : null, dim: true,
    title: s.config_error ? `Merge queues: ${s.config_error}` : 'Merge queues: not configured on this gateway' }
  const entries = s.repos.flatMap((r) => r.entries || [])
  const alarmed = entries.filter((e) => e.alarm !== false).map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const wait = alarmed.length ? Math.max(...alarmed) : null
  const age = staleMs(s, nowMs)
  let tone = s.summary?.severity === 'bad' ? 'bad' : s.summary?.severity === 'warn' ? 'warn' : null
  if (!tone && age != null && age > STALE_MS) tone = 'warn'
  const count = s.summary?.total_queued ?? entries.length
  const top = (s.bottlenecks || [])[0]
  const title = [`Merge queues: ${count} queued${wait != null ? `, oldest ${fmtDur(wait)}` : ''}`,
    top ? top.title : null, age != null && age > STALE_MS ? `data ${fmtAgo(age)}` : null].filter(Boolean).join(' · ')
  return { label: 'MQ', count, wait: count && wait != null && wait >= 60 ? wait : null,
    pips: entries.slice(0, MAX_PIPS).map(pipState), tone, dim: count === 0, title }
}
const MODE = { native_mq: 'Native MQ', merge_train: 'Merge Train', pr_queue: 'PR Queue', auto: 'Auto' }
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
      ...model.pips.map((p, i) => h('span', { key: i, className: `hermes-mq-pip is-${p}` }))) : null)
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

function Kpi({ label, value, sub, tone }) {
  return h('div', { className: `hermes-mq-kpi${tone ? ` is-${tone}` : ''}` },
    h('div', { className: 'hermes-mq-kpi-label' }, label),
    h('div', { className: 'hermes-mq-kpi-value' }, value),
    sub ? h('div', { className: 'hermes-mq-kpi-sub' }, sub) : null)
}

export function runnerWaitLine(pools) {
  return (pools || []).filter((p) => p.queued || p.in_progress)
    .map((p) => `${p.short || p.pool} ${fmtDur(p.queued ? p.max_wait_s : (p.median_wait_s ?? 0))}`).join(' · ')
}

function Kpis({ s, range, nowMs, wait }) {
  const sum = s.summary
  const rw = runnerWaitLine(sum.runner_wait)
  return h('div', { className: 'hermes-mq-kpis' },
    h(Kpi, { label: 'Backed up', value: String(sum.total_queued), sub: wait != null ? `oldest ${fmtDur(wait)}` : 'nothing waiting',
      tone: wait != null && wait >= 3600 ? 'crit' : wait != null && wait >= 1800 ? 'warn' : null }),
    h(Kpi, { label: `Throughput · ${range}`, value: `${sum.merged} merged`, sub: `${sum.merges_per_hour} PRs/hr` }),
    h(Kpi, { label: 'Cycle time', value: sum.cycle_median_s != null ? `${fmtDur(sum.cycle_median_s)} median` : '—',
      sub: sum.cycle_p90_s != null ? `p90 ${fmtDur(sum.cycle_p90_s)}` : 'no merges yet' }),
    h(Kpi, { label: 'Runner wait', value: rw || 'no CI jobs', sub: rw ? 'queued jobs: longest wait' : null,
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

const STATE_WORD = { MERGEABLE: 'mergeable', AWAITING_CHECKS: 'checks', QUEUED: 'queued', UNMERGEABLE: 'blocked', LOCKED: 'locked' }

function EntryRow({ e, nowMs, maxS }) {
  const wait = liveWait(e, nowMs)
  const line = checkLine(e)
  const st = pipState(e)
  return h('div', { className: 'hermes-mq-entry', 'data-entry': e.number ?? '' },
    h('span', { className: 'hermes-mq-pos' }, e.lane_position != null ? `${e.lane || ''} #${e.lane_position}` : e.train_state ? (e.lane || '—') : `#${e.position}`),
    h('span', { className: 'hermes-mq-pr' },
      e.number ? h(Ext, { url: e.url, label: `Open PR ${e.number}` }, `#${e.number}`) : null,
      h('span', { className: 'hermes-mq-prtitle', ...tip(e.title) }, text(e.title, 70)),
      e.candidates?.length ? h('span', { className: 'hermes-mq-cands', ...tip(`Train carries ${e.candidates.map((n) => `#${n}`).join(', ')}`) },
        `${e.candidates.length} PR${e.candidates.length === 1 ? '' : 's'}`) : null),
    h('span', { className: `hermes-mq-state is-${st}` }, e.train_state || (e.stalled ? 'stalled' : STATE_WORD[e.state] || text(e.state, 20).toLowerCase())),
    h('span', { className: `hermes-mq-wait ${e.alarm === false ? '' : waitTone(wait)}` }, fmtDur(wait)),
    e.train_state ? h('span', { className: 'hermes-mq-position-text', ...tip(e.position_text) }, text(e.position_text, 100)) : h(Segments, { e, maxS }),
    e.hold_reason ? h('div', { className: 'hermes-mq-check is-failed' }, text(e.hold_reason, 300)) : null,
    line ? h('div', { className: `hermes-mq-check is-${e.slowest.phase}` },
      h(Ext, { url: e.slowest.url, label: `Open check ${e.slowest.name}` }, `${line} ↗`)) : null)
}

function RepoCard({ r, nowMs, open, onToggle }) {
  const mh = r.main_health
  const tp = r.throughput || {}
  const wait = (r.entries || []).filter((e) => e.alarm !== false).map((e) => liveWait(e, nowMs)).filter((x) => x != null)
  const oldest = wait.length ? Math.max(...wait) : null
  const maxS = Math.max(0, ...(r.entries || []).map((e) => (e.segments ? e.segments.wait_s + e.segments.run_s : 0)))
  const pools = Object.entries(r.runner_wait || {}).filter(([, w]) => w.queued || w.in_progress)
  return h('section', { className: `hermes-mq-repo is-${r.severity || 'idle'}`, 'data-repo': r.repo },
    h('div', { className: 'hermes-mq-repo-head' },
      h('button', { type: 'button', className: 'hermes-mq-toggle', 'aria-expanded': open, 'aria-label': `${open ? 'Collapse' : 'Expand'} ${r.repo}`, onClick: onToggle }, open ? '▾' : '▸'),
      h(Ext, { url: r.queue_url || r.url, className: 'hermes-mq-repo-name', label: `Open ${r.repo}` }, shortRepo(r.repo)),
      h('span', { className: 'hermes-mq-pill' }, modePill(r)),
      mh ? h('span', { className: `hermes-mq-main is-${mh.state}`, ...tip(`${mh.workflow || 'main health'}: ${mh.conclusion || mh.state}${mh.running ? ' (a run is in progress)' : ''}`) },
        h(Ext, { url: mh.url, label: `Open ${r.branch} health` }, `${r.branch} ${mh.state === 'success' ? '✓' : '✗'}`)) : null,
      h('span', { className: 'hermes-mq-depth' }, r.depth ? `${r.depth} queued${oldest != null ? ` · ${fmtDur(oldest)}` : ''}` : 'clear'),
      h('span', { className: 'hermes-mq-spacer' }),
      tp.merged != null ? h('span', { className: 'hermes-mq-tp', ...tip(`Merged in range: ${tp.merged} · 24h: ${tp.merged_24h}`) },
        `${tp.cycle_median_s != null ? `${fmtDur(tp.cycle_median_s)} median · ` : ''}${tp.merged} merged`) : null,
      ...pools.map(([pool, w]) => h('span', { key: pool, className: `hermes-mq-poolpill${w.queued && w.max_wait_s >= 300 ? ' is-warn' : ''}`,
        ...tip(`${pool}: ${w.queued} queued, ${w.in_progress} running`) }, `${pool.replace(/^Blacksmith /, '').replace(/^GitHub /, 'GH ').replace(/^Self-hosted /, 'SH ')} ${fmtDur(w.queued ? w.max_wait_s : w.median_wait_s)}`))),
    r.error ? h('div', { className: 'hermes-mq-error' }, text(r.error, 200)) : null,
    open && r.entries?.length ? h('div', { className: 'hermes-mq-entries' },
      ...r.entries.map((e, i) => h(EntryRow, { key: `${e.number}-${i}`, e, nowMs, maxS }))) : null,
    open && r.train_candidates?.length ? h('div', { className: 'hermes-mq-testing' },
      h('div', { className: 'hermes-mq-section' }, 'Testing now'),
      ...r.train_candidates.map((e, i) => h(EntryRow, { key: `train-${e.number}-${i}`, e, nowMs, maxS }))) : null,
    open && !r.entries?.length && !r.error ? h('div', { className: 'hermes-mq-clear' }, 'Queue is clear.') : null)
}

function Breakdown({ s, range }) {
  const rows = s.repos.map((r) => [r.repo, s.time_breakdown?.[r.repo]]).filter(([, b]) => b && (b.jobs?.length || b.pools?.length))
  return h('section', { className: 'hermes-mq-where' },
    h('div', { className: 'hermes-mq-section' }, `Where time goes · ${range}`),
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
          h('span', { className: 'hermes-mq-jobn' }, `×${j.n}`)))))))
}

export function Panel({ v, range, setRange, nowMs, onRefresh, refreshing, refreshError, expanded, setExpanded }) {
  const s = v.status
  if (!s) return h('div', { className: 'hermes-mq-note' }, v.error ? `Unavailable: ${v.error}` : 'Loading…')
  const head = h(Header, { v, range, setRange, onRefresh, refreshing, refreshError, nowMs })
  if (!s.configured) {
    return h('div', null, head, h('div', { className: 'hermes-mq-note' }, s.config_error
      ? `merge-queues.yaml is invalid: ${s.config_error}`
      : 'Not configured on this gateway. List repos in ~/.hermes/merge-queues.yaml (see the merge-queues plugin README).'))
  }
  const chip = chipModel(v, nowMs)
  return h('div', null, head,
    h(Kpis, { s, range, nowMs, wait: chip.wait }),
    h(Banner, { bottlenecks: s.bottlenecks }),
    s.stale && s.stale_reason ? h('div', { className: 'hermes-mq-stale' }, `Data may be stale: ${text(s.stale_reason, 160)}`) : null,
    h('div', { className: 'hermes-mq-repos' },
      ...s.repos.map((r) => {
        const open = expanded[r.repo] ?? expandedByDefault(r)
        return h(RepoCard, { key: r.repo, r, nowMs, open, onToggle: () => setExpanded({ ...expanded, [r.repo]: !open }) })
      })),
    h(Breakdown, { s, range }))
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

// Closed popover: the chip still needs fresh numbers, but the transport skips requests while pushes arrive.
export function MergeQueues({ ctx }) {
  const [open, setOpen] = useState(false)
  const [range, setRange] = useState('24h')
  const [expanded, setExpanded] = useState({})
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
      style: { width: '760px', maxWidth: 'calc(100vw - 24px)', maxHeight: '72vh', overflowY: 'auto', scrollbarGutter: 'stable' }
    }, h(Panel, { v, range, setRange, nowMs, onRefresh, refreshing, refreshError, expanded, setExpanded })))
}

export const CSS = `
.hermes-mq-chip{display:inline-flex;align-items:center;gap:5px;font-size:10px;line-height:1;white-space:nowrap;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-mq-chip.is-dim{opacity:.5}
.hermes-mq-chip-label{font-weight:600;letter-spacing:.03em;color:#a9a9b2}
.hermes-mq-pips{display:inline-flex;gap:2px;align-items:center}
.hermes-mq-pip{display:inline-block;width:4px;height:4px;border-radius:1px;background:#6b6b74}
.hermes-mq-pip.is-mergeable{background:#3fb950}.hermes-mq-pip.is-checks{background:#58a6ff}.hermes-mq-pip.is-queued{background:#8b8b94}
.hermes-mq-pip.is-blocked{background:#f85149}.hermes-mq-pip.is-stalled{background:#d29922}
.hermes-mq-popover{font-size:12px;padding:10px 12px;color:var(--ui-text-primary,inherit)}
.hermes-mq-popover [data-tip]{position:relative}
.hermes-mq-popover [data-tip]:hover::after{content:attr(data-tip);position:absolute;left:0;bottom:calc(100% + 4px);z-index:50;max-width:360px;width:max-content;white-space:normal;padding:4px 7px;border-radius:5px;background:var(--ui-bg-elevated,#1f1f24);color:var(--ui-text-primary,#e6e6ea);border:1px solid var(--ui-border,#3a3a42);font-size:11px;font-weight:400;line-height:1.35;pointer-events:none;box-shadow:0 4px 14px rgba(0,0,0,.35)}
.hermes-mq-head{display:flex;align-items:center;gap:8px;margin-bottom:8px}
.hermes-mq-title{font-size:11px;font-weight:700;letter-spacing:.08em;color:var(--ui-text-secondary)}
.hermes-mq-ranges{display:inline-flex;border:1px solid var(--ui-border,#3a3a42);border-radius:5px;overflow:hidden}
.hermes-mq-range{padding:1px 7px;font-size:11px;color:var(--ui-text-secondary);background:transparent}
.hermes-mq-range.is-on{background:var(--chrome-action-hover,#2c2c33);color:var(--ui-text-primary)}
.hermes-mq-spacer{flex:1}
.hermes-mq-fresh,.hermes-mq-rate{font-size:11px;color:var(--ui-text-tertiary)}
.hermes-mq-fresh.is-stale,.hermes-mq-rate.is-low{color:#d29922}
.hermes-mq-refresh{padding:0 6px;font-size:13px;border-radius:4px;color:var(--ui-text-secondary)}
.hermes-mq-refresh:hover{background:var(--chrome-action-hover)}
.hermes-mq-kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:8px}
.hermes-mq-kpi{border:1px solid var(--ui-border,#3a3a42);border-radius:6px;padding:6px 8px;min-width:0}
.hermes-mq-kpi.is-warn{border-color:#d29922}.hermes-mq-kpi.is-crit{border-color:#f85149}
.hermes-mq-kpi-label{font-size:10px;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-tertiary)}
.hermes-mq-kpi-value{font-size:13px;font-weight:600;font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-kpi-sub{font-size:11px;color:var(--ui-text-secondary)}
.hermes-mq-banners{display:flex;flex-direction:column;gap:4px;margin-bottom:8px}
.hermes-mq-banner{display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:6px;border:1px solid}
.hermes-mq-banner.is-red{border-color:#f85149;background:rgba(248,81,73,.1)}
.hermes-mq-banner.is-amber{border-color:#d29922;background:rgba(210,153,34,.1)}
.hermes-mq-banner-text{flex:1;display:flex;flex-direction:column;gap:1px;min-width:0}
.hermes-mq-banner-text span{color:var(--ui-text-secondary);font-size:11px}
.hermes-mq-open,.hermes-mq-link{cursor:pointer;text-decoration:none;color:inherit}
.hermes-mq-open{white-space:nowrap;text-decoration:underline}
.hermes-mq-link:hover,.hermes-mq-repo-name:hover{text-decoration:underline}
.hermes-mq-stale{font-size:11px;color:#d29922;margin-bottom:6px}
.hermes-mq-repos{display:flex;flex-direction:column;gap:6px}
.hermes-mq-repo{border:1px solid var(--ui-border,#3a3a42);border-radius:6px;padding:5px 8px}
.hermes-mq-repo.is-blocked{border-color:#f85149}
.hermes-mq-repo-head{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.hermes-mq-toggle{width:14px;color:var(--ui-text-tertiary)}
.hermes-mq-repo-name{font-weight:600;cursor:pointer;color:inherit;text-decoration:none}
.hermes-mq-pill,.hermes-mq-poolpill{font-size:10px;padding:1px 6px;border-radius:9px;background:var(--chrome-action-hover,#2c2c33);color:var(--ui-text-secondary);white-space:nowrap}
.hermes-mq-poolpill.is-warn{color:#d29922}
.hermes-mq-main{font-size:11px;font-weight:600}
.hermes-mq-main.is-success{color:#3fb950}.hermes-mq-main.is-failure{color:#f85149}
.hermes-mq-depth,.hermes-mq-tp{font-size:11px;color:var(--ui-text-secondary);white-space:nowrap}
.hermes-mq-error{font-size:11px;color:#f85149;margin:3px 0 0 21px}
.hermes-mq-clear{font-size:11px;color:var(--ui-text-tertiary);margin:3px 0 1px 21px}
.hermes-mq-entries{display:flex;flex-direction:column;gap:3px;margin:5px 0 2px 21px}
.hermes-mq-entry{display:grid;grid-template-columns:80px minmax(0,1fr) 72px 50px 120px;align-items:center;gap:6px}
.hermes-mq-position-text{font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary)}
.hermes-mq-pos{color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hermes-mq-pr{display:flex;gap:5px;min-width:0;align-items:center}
.hermes-mq-prtitle{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-secondary)}
.hermes-mq-cands{font-size:10px;color:var(--ui-text-tertiary);white-space:nowrap}
.hermes-mq-state{font-size:10px;padding:1px 5px;border-radius:9px;text-align:center;white-space:nowrap}
.hermes-mq-state.is-mergeable{background:rgba(63,185,80,.15);color:#3fb950}
.hermes-mq-state.is-checks{background:rgba(88,166,255,.15);color:#58a6ff}
.hermes-mq-state.is-queued{background:rgba(139,139,148,.15);color:#a9a9b2}
.hermes-mq-state.is-blocked{background:rgba(248,81,73,.15);color:#f85149}
.hermes-mq-state.is-stalled{background:rgba(210,153,34,.15);color:#d29922}
.hermes-mq-wait{font-variant-numeric:tabular-nums;text-align:right}
.hermes-mq-wait.is-warn{color:#d29922}.hermes-mq-wait.is-crit{color:#f85149}
.hermes-mq-bar{display:flex;height:6px;border-radius:3px;overflow:hidden;background:rgba(139,139,148,.15)}
.hermes-mq-bar>span{height:100%}
.hermes-mq-bar .is-wait,.hermes-mq-share .is-wait{background:#d29922}
.hermes-mq-bar .is-run,.hermes-mq-share .is-run{background:#58a6ff}
.hermes-mq-bar .is-fail{background:#f85149}
.hermes-mq-bar.is-queued>span{background:#6b6b74;opacity:.4}
.hermes-mq-bar.is-blocked>span{background:#f85149;opacity:.5}
.hermes-mq-bar.is-checks>span,.hermes-mq-bar.is-mergeable>span,.hermes-mq-bar.is-stalled>span{background:#58a6ff;opacity:.35}
.hermes-mq-check{grid-column:2 / -1;font-size:11px;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-mq-check.is-failed{color:#f85149}
.hermes-mq-section{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--ui-text-tertiary);margin:12px 0 4px}
.hermes-mq-where-repo{margin-bottom:8px}
.hermes-mq-where-head{display:flex;align-items:center;gap:8px}
.hermes-mq-share{display:flex;width:140px;height:6px;border-radius:3px;overflow:hidden}
.hermes-mq-sharetext{font-size:11px;color:var(--ui-text-secondary)}
.hermes-mq-where-pools{display:flex;gap:4px;flex-wrap:wrap;margin:3px 0}
.hermes-mq-jobs{display:flex;flex-direction:column;gap:1px}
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
    ctx.onDispose?.(() => style.remove())
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 7.5, render: () => h(MergeQueues, { ctx }) })
    ctx.register({ id: 'show-merge-queues', area: PALETTE_AREA, data: {
      id: 'show-merge-queues', label: 'Show merge queues', keywords: ['merge', 'queue', 'mq', 'train', 'pr', 'ci'],
      run: () => window.dispatchEvent(new window.Event('hermes-show-merge-queues'))
    } })
  }
}
