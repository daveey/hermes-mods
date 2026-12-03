/**
 * Hermes Auto-Vetter Desktop Plugin (`desktop-plugins/vetter`):
 * - Titlebar chip (`titleBar.tools.right`, order 45) showing health dot, sparkline, rolling vet/m rate, and queue badge.
 * - Popover history panel with 5-metric health strip, range & filter controls, expandable run rationale/sources,
 *   and inline Agree / Disagree (+ optional Recall card to Inbox) spot-check feedback.
 * - Command palette entry `inbox.showVetter` ("Show Auto-Vetter History").
 *
 * Self-contained single-file ES module (no relative imports — loaded via Blob URL in Hermes Desktop).
 * Backend endpoints live on the `inbox` plugin (`/api/plugins/inbox/vetting/*`).
 */
import { atom, host, useValue } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'vetter'
export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'
export const VETTING_RANGES = ['1h', '6h', '24h', '7d']
export const VETTING_POLL_MS = 30_000
export const VETTER_TITLEBAR_SPAN = 4
export const VETTER_TOGGLE_EVENT = 'hermes-toggle-vetter'
export const VETTER_SHOW_EVENT = 'hermes-show-vetter'
export const INBOX_REFRESH_EVENT = 'hermes-inbox-refresh'
export const VETTER_STYLE_ATTR = 'data-hermes-vetter-style'
export const VETTING_FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'auto_resolved', label: 'Auto-resolved' },
  { id: 'escalated', label: 'Escalated' },
  { id: 'reapproved', label: 'Re-approved (2×+)' },
  { id: 'needs_check', label: 'Needs spot-check' },
  { id: 'disagreed', label: 'Disagreed' },
  { id: 'failed', label: 'Failed' }
]

export const VETTER_CHIP_CSS = [
  `.hermes-vet-tool{width:max-content!important;min-width:calc(${VETTER_TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:240px!important;padding:0 6px!important}`,
  `.hermes-vet-tbchip{display:inline-flex;align-items:center;gap:5px;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;line-height:1;white-space:nowrap;color:var(--foreground);cursor:pointer}`,
  `.hermes-vet-dot{width:7px;height:7px;border-radius:999px;flex:0 0 auto;display:inline-block}`,
  `.hermes-vet-dot[data-health="healthy"]{background:#22c55e}`,
  `.hermes-vet-dot[data-health="degraded"]{background:#f59e0b}`,
  `.hermes-vet-dot[data-health="unhealthy"]{background:#ef4444}`,
  `.hermes-vet-spark{display:inline-block;vertical-align:middle;color:var(--accent, #22c55e);opacity:0.9}`,
  `.hermes-vet-queue{color:#f59e0b;font-weight:600}`,
  `[data-slot="vetter-history-panel"],[data-slot="vetter-history-panel"] *{-webkit-user-select:text;user-select:text}`,
  `[data-slot="vetter-history-panel"] button:not([data-action="vetter-toggle-row"]),[data-slot="vetter-history-panel"] button:not([data-action="vetter-toggle-row"]) *{-webkit-user-select:none;user-select:none}`
].join('')

const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
const log = (...a) => console.info(`[${ID}]`, ...a)
const isHidden = () => typeof document !== 'undefined' && !!document.hidden
const isEditable = el =>
  !!el && (!!el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(str(el.tagName)))

export function syncVetterStyle(enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const selector = `style[${VETTER_STYLE_ATTR}="true"]`
  let existing = typeof head.querySelector === 'function' ? head.querySelector(selector) : null
  if (!existing && Array.isArray(head.children)) {
    existing = head.children.find(n => n && (n.getAttribute?.(VETTER_STYLE_ATTR) === 'true' || n.dataset?.hermesVetterStyle === 'true')) || null
  }
  if (!enabled) {
    if (existing) {
      if (typeof existing.remove === 'function') existing.remove()
      else existing.parentNode?.removeChild?.(existing)
      if (Array.isArray(head.children)) {
        const idx = head.children.indexOf(existing)
        if (idx >= 0) head.children.splice(idx, 1)
      }
    }
    return null
  }
  if (existing) {
    existing.textContent = VETTER_CHIP_CSS
    return existing
  }
  const el = document.createElement('style')
  el.setAttribute?.(VETTER_STYLE_ATTR, 'true')
  if (el.dataset) el.dataset.hermesVetterStyle = 'true'
  el.textContent = VETTER_CHIP_CSS
  head.appendChild?.(el)
  return el
}

function hasSelectionWithin(e) {
  if (!e || typeof window === 'undefined' || typeof window.getSelection !== 'function') return false
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !str(sel).trim()) return false
  const root = e.currentTarget
  if (!root || typeof root.contains !== 'function') return false
  return Boolean((sel.anchorNode && root.contains(sel.anchorNode)) || (sel.focusNode && root.contains(sel.focusNode)))
}

export function selectElementText(scope) {
  if (!scope || typeof window === 'undefined' || typeof window.getSelection !== 'function') return false
  if (typeof document === 'undefined' || typeof document.createRange !== 'function') return false
  const sel = window.getSelection()
  if (!sel) return false
  const range = document.createRange()
  range.selectNodeContents(scope)
  sel.removeAllRanges()
  sel.addRange(range)
  return true
}

export function onScopedSelectAllKeyDown(e) {
  if (!e || e.defaultPrevented) return
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && str(e.key).toLowerCase() === 'a' && !isEditable(e.target)) {
    if (selectElementText(e.currentTarget)) e.preventDefault()
  }
}

export function toUnixSec(v) {
  if (typeof v === 'number' && Number.isFinite(v)) return v > 1e11 ? Math.floor(v / 1000) : v
  const s = str(v).trim()
  if (!s) return 0
  if (/^\d+(\.\d+)?$/.test(s)) {
    const n = Number(s)
    return n > 1e11 ? Math.floor(n / 1000) : n
  }
  const ms = Date.parse(s)
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0
}

export function ago(sec, nowMs = Date.now()) {
  const t = toUnixSec(sec)
  if (!t) return ''
  const s = Math.max(0, Math.floor(nowMs / 1000 - t))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

// ── Auto-Vetter pure helpers (exported for tests) ───────────────────────────

function finiteNum(v) {
  if (v == null || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function pctNum(pctVal, rateVal) {
  const p = finiteNum(pctVal)
  if (p != null) return p
  const r = finiteNum(rateVal)
  if (r != null) return r <= 1 ? r * 100 : r
  return null
}

export function vettingQueueCounts(summary) {
  const q = summary && typeof summary.queue === 'object' && summary.queue ? summary.queue : {}
  const queued = finiteNum(q.queued ?? summary?.queued) || 0
  const inFlight = finiteNum(q.in_flight ?? summary?.in_flight) || 0
  return { queued, inFlight, total: queued + inFlight }
}

export function formatVetRate(summary, { loading = false, error = null } = {}) {
  if (!summary || typeof summary !== 'object') return '— vet/m'
  if (loading && !summary) return '— vet/m'
  if (error && !summary) return '— vet/m'
  const raw = finiteNum(
    summary.rate_per_min ??
    summary.vet_per_min ??
    summary.vets_per_min ??
    summary.rolling_rate_per_min ??
    summary.auto_resolved_per_min
  )
  if (raw == null) return '— vet/m'
  if (raw <= 0) return '0 vet/m'
  const txt = raw < 10 ? raw.toFixed(2) : raw < 100 ? raw.toFixed(1) : String(Math.round(raw))
  return `${txt} vet/m`
}

export function vettingHealthStatus(summary, { error = null } = {}) {
  if (error && !summary) return 'unhealthy'
  if (!summary || typeof summary !== 'object') return 'degraded'
  const raw = str(
    typeof summary.health === 'string'
      ? summary.health
      : summary.health?.status ?? summary.health_status ?? summary.status
  ).trim().toLowerCase()
  if (raw === 'healthy' || raw === 'ok' || raw === 'green') return 'healthy'
  if (raw === 'degraded' || raw === 'warn' || raw === 'warning' || raw === 'amber') return 'degraded'
  if (raw === 'unhealthy' || raw === 'error' || raw === 'down' || raw === 'red') return 'unhealthy'
  const total = finiteNum(summary.total ?? summary.total_runs) || 0
  const failed = finiteNum(summary.failed ?? summary.failed_count) || 0
  const { total: qTotal } = vettingQueueCounts(summary)
  if (total > 0 && failed / total >= 0.25) return 'unhealthy'
  if (failed > 0 || qTotal >= 10) return 'degraded'
  return 'healthy'
}

export function vettingSparkValues(summary) {
  if (!summary || typeof summary !== 'object') return []
  const raw = summary.sparkline ?? summary.spark ?? summary.buckets ?? summary.series
  if (!Array.isArray(raw) || !raw.length) return []
  return raw.map(item => {
    if (typeof item === 'number') return Number.isFinite(item) ? item : 0
    if (item && typeof item === 'object') {
      return finiteNum(item.auto_resolved ?? item.resolved ?? item.count ?? item.value ?? item.rate) || 0
    }
    return 0
  })
}

export function formatVetTokens(n) {
  const v = finiteNum(n)
  if (v == null) return '—'
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`
  return String(Math.round(v))
}

export function formatVetCost(usd) {
  const v = finiteNum(usd)
  if (v == null) return '—'
  if (v === 0) return '$0.00'
  if (v < 0.01) return `$${v.toFixed(4)}`
  if (v < 1) return `$${v.toFixed(3)}`
  return `$${v.toFixed(2)}`
}

export function formatVetLatency(ms, sec = null) {
  const s = sec != null ? finiteNum(sec) : (finiteNum(ms) != null ? finiteNum(ms) / 1000 : null)
  if (s == null) return '—'
  if (s < 1) return `${Math.round(s * 1000)}ms`
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)}s`
  const m = Math.floor(s / 60)
  const rem = Math.round(s % 60)
  return rem ? `${m}m${rem}s` : `${m}m`
}

export function formatVetPct(v) {
  const n = finiteNum(v)
  if (n == null) return '—'
  return `${Math.round(n)}%`
}

export function extractVettingMetrics(summary) {
  if (!summary || typeof summary !== 'object') {
    return {
      total: 0, autoResolved: 0, escalated: 0, failed: 0, deflectionPct: null,
      queued: 0, inFlight: 0, p50Ms: null, p50Sec: null,
      totalTokens: null, costUsd: null, avgTokens: null, avgCostUsd: null,
      stickRatePct: null, reapprovedCount: 0,
      agreementPct: null, agreedCount: 0, disagreedCount: 0
    }
  }
  const totals = summary.totals && typeof summary.totals === 'object' ? summary.totals : {}
  const spend = summary.spend && typeof summary.spend === 'object' ? summary.spend : (summary.tokens && typeof summary.tokens === 'object' ? summary.tokens : {})
  const latency = summary.latency && typeof summary.latency === 'object' ? summary.latency : {}
  const fb = summary.feedback && typeof summary.feedback === 'object' ? summary.feedback : {}

  const autoResolved = finiteNum(totals.auto_resolved ?? summary.auto_resolved ?? summary.resolved_count) ?? 0
  const escalated = finiteNum(totals.escalated ?? summary.escalated ?? summary.escalated_count) ?? 0
  const failed = finiteNum(totals.failed ?? summary.failed ?? summary.failed_count) ?? 0
  const total = finiteNum(totals.total ?? summary.total ?? summary.total_runs) ?? (autoResolved + escalated + failed)
  const deflectionPct = pctNum(
    totals.deflection_pct ?? summary.deflection_pct ?? summary.auto_resolved_pct,
    summary.deflection_rate ?? (total > 0 ? autoResolved / total : null)
  )
  const { queued, inFlight } = vettingQueueCounts(summary)
  const p50Ms = finiteNum(latency.p50_ms ?? summary.p50_latency_ms ?? summary.latency_p50_ms)
  const p50Sec = finiteNum(latency.p50_s ?? summary.p50_latency_s ?? summary.latency_p50_s)
  const totalTokens = finiteNum(spend.total_tokens ?? summary.total_tokens ?? spend.total)
  const costUsd = finiteNum(spend.cost_usd ?? summary.cost_usd ?? summary.total_cost_usd)
  const avgTokens = finiteNum(spend.avg_tokens_per_decision ?? summary.avg_tokens_per_decision ?? summary.avg_tokens ?? spend.avg_per_decision)
    ?? (totalTokens != null && total > 0 ? totalTokens / total : null)
  const avgCostUsd = finiteNum(spend.avg_cost_usd_per_decision ?? summary.avg_cost_per_decision_usd ?? summary.avg_cost_usd ?? spend.avg_cost_usd)
    ?? (costUsd != null && total > 0 ? costUsd / total : null)
  const stickRatePct = pctNum(totals.stick_rate_pct ?? summary.stick_rate_pct, summary.stick_rate)
  const reapprovedCount = finiteNum(totals.reapproved_2plus_cards ?? summary.reapproved_2plus_cards ?? summary.reapproved_count ?? summary.re_approved_count) ?? 0
  const agreedCount = finiteNum(totals.agreed ?? summary.agreed_count ?? fb.agreed ?? fb.agree) ?? 0
  const disagreedCount = finiteNum(totals.disagreed ?? summary.disagreed_count ?? fb.disagreed ?? fb.disagree) ?? 0
  const fbTotal = agreedCount + disagreedCount
  const agreementPct = pctNum(
    totals.agreement_pct ?? summary.agreement_pct ?? fb.agreement_pct,
    summary.agreement_rate ?? fb.agreement_rate ?? (fbTotal > 0 ? agreedCount / fbTotal : null)
  )
  return {
    total, autoResolved, escalated, failed, deflectionPct,
    queued, inFlight, p50Ms, p50Sec,
    totalTokens, costUsd, avgTokens, avgCostUsd,
    stickRatePct, reapprovedCount,
    agreementPct, agreedCount, disagreedCount
  }
}

export function vettingTooltipText(summary, { loading = false, error = null } = {}) {
  if (error && !summary) return `Auto-Vetter unavailable: ${str(error).slice(0, 120)}`
  if (!summary) return loading ? 'Auto-Vetter: loading…' : 'Auto-Vetter: no data yet (click for history)'
  const m = extractVettingMetrics(summary)
  const parts = [
    `Auto-Vetter`,
    `Deflection: ${formatVetPct(m.deflectionPct)}`,
    `Tokens: ${formatVetTokens(m.totalTokens)} (${formatVetCost(m.costUsd)})`,
    `p50: ${formatVetLatency(m.p50Ms, m.p50Sec)}`,
    `Stick rate: ${formatVetPct(m.stickRatePct)}`
  ]
  return parts.join(' · ')
}

export function vettingOutcomeMeta(run) {
  const outcomeRaw = str(run?.outcome ?? run?.decision ?? run?.status ?? '').trim().toLowerCase()
  const actionRaw = str(run?.action_taken ?? run?.action ?? '').trim().toLowerCase()
  const raw = (outcomeRaw === 'auto_resolved' || outcomeRaw === 'resolved') && actionRaw ? actionRaw : (outcomeRaw || actionRaw)
  if (raw === 'approved' || raw === 'approve' || raw === 'auto_approved' || raw === 'auto_resolved' || raw === 'resolved' || raw === 'answer' || raw === 'decide') {
    return { label: 'Approved', tone: 'green' }
  }
  if (raw === 'rerouted' || raw === 're_routed' || raw === 're-routed' || raw === 'reroute' || raw === 'reassign') {
    return { label: 'Re-routed', tone: 'blue' }
  }
  if (raw === 'linked_dep' || raw === 'link_dep' || raw === 'link_dependency' || raw === 'linked' || raw === 'dependency') {
    return { label: 'Linked dep', tone: 'purple' }
  }
  if (raw === 'archived' || raw === 'archive') {
    return { label: 'Archived', tone: 'muted' }
  }
  if (raw === 'escalated' || raw === 'escalate' || raw === 'needs_human') {
    return { label: 'Escalated', tone: 'amber' }
  }
  if (raw === 'failed' || raw === 'error') {
    return { label: 'Failed', tone: 'red' }
  }
  return { label: raw ? raw.replace(/_/g, ' ') : 'Unknown', tone: 'muted' }
}

export function vettingDownstreamMeta(run) {
  const raw = str(run?.downstream_outcome ?? run?.downstream_status ?? run?.card_status ?? '').trim().toLowerCase()
  if (!raw) return null
  if (raw === 'done' || raw === 'completed' || raw === 'merged' || raw === 'resolved') {
    return { label: '→ Done', tone: 'green' }
  }
  if (raw === 'running' || raw === 'in_progress' || raw === 'active') {
    return { label: '→ Running', tone: 'blue' }
  }
  if (raw === 'waiting' || raw === 'queued' || raw === 'scheduled' || raw === 'pending') {
    return { label: '→ Waiting', tone: 'muted' }
  }
  if (raw === 're_blocked' || raw === 'reblocked' || raw === 'blocked' || raw === 'needs_human') {
    return { label: '→ Re-blocked', tone: 'amber' }
  }
  return { label: `→ ${raw.replace(/_/g, ' ')}`, tone: 'muted' }
}

// ── API routing & Store ─────────────────────────────────────────────────────

const activeConnectionId = () => {
  try {
    return str(host.activeConnectionId?.() || '').trim() || undefined
  } catch {
    return undefined
  }
}

const activeProfile = () => {
  try {
    const p = str(host.state?.profile?.get?.() || '').trim()
    return p && p !== 'default' ? p : undefined
  } catch {
    return undefined
  }
}

/** Route vetting requests to `/api/plugins/inbox<subPath>` on the active gateway + profile, falling back to `ctx.rest` in unit tests. */
export function inboxVettingRest(ctx, subPath, opts = {}) {
  const api = typeof window !== 'undefined' ? window?.hermesDesktop?.api : null
  if (typeof api === 'function') {
    const connectionId = activeConnectionId()
    const profile = opts.profile === undefined && !opts.connectionId ? activeProfile() : undefined
    return api({
      path: `/api/plugins/inbox${subPath}`,
      ...(connectionId ? { connectionId } : {}),
      ...(profile ? { profile } : {}),
      ...opts
    })
  }
  if (ctx && typeof ctx.rest === 'function') {
    return ctx.rest(subPath, opts)
  }
  return Promise.reject(new Error('Hermes desktop API unavailable'))
}

function notifyInboxRefresh() {
  if (typeof window === 'undefined') return
  let refreshedViaGlobal = false
  if (typeof window.__inbox?.refresh === 'function') {
    void window.__inbox.refresh()
    refreshedViaGlobal = true
  }
  if (typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
    const ev = new window.Event(INBOX_REFRESH_EVENT)
    ev.__alreadyRefreshed = refreshedViaGlobal
    window.dispatchEvent(ev)
  }
}

export function createStore(ctx = {}) {
  const $vettingRange = atom(ctx.storage?.get?.('vetter.range', '6h') || '6h')
  const $vettingFilter = atom('all')
  const $vettingSummary = atom(null)
  const $vettingSummaryLoading = atom(false)
  const $vettingSummaryError = atom(null)
  const $vettingHistory = atom([])
  const $vettingHistoryLoading = atom(false)
  const $vettingHistoryError = atom(null)
  const $vettingOpen = atom(false)
  const $vettingExpanded = atom({})
  const $vettingDisagreeDraft = atom(null)
  const $vettingFeedbackBusy = atom({})
  const $vettingFeedbackError = atom({})

  const fetchVettingSummary = async (rangeArg = null) => {
    const rng = VETTING_RANGES.includes(rangeArg) ? rangeArg : ($vettingRange.get() || '6h')
    $vettingSummaryLoading.set(true)
    $vettingSummaryError.set(null)
    try {
      const res = await inboxVettingRest(ctx, `/vetting/summary?range=${encodeURIComponent(rng)}`, { timeoutMs: 8000 })
      if (res && typeof res === 'object') {
        $vettingSummary.set(res)
      }
      return res
    } catch (e) {
      $vettingSummaryError.set(str(e && e.message ? e.message : e))
      return null
    } finally {
      $vettingSummaryLoading.set(false)
    }
  }

  const fetchVettingHistory = async (opts = {}) => {
    const filt = opts.filter !== undefined ? opts.filter : ($vettingFilter.get() || 'all')
    const rng = opts.range !== undefined ? opts.range : ($vettingRange.get() || '6h')
    const limit = opts.limit ?? 50
    const qs = new URLSearchParams()
    if (filt && filt !== 'all') qs.set('filter', filt)
    if (rng) qs.set('range', rng)
    qs.set('limit', String(limit))
    $vettingHistoryLoading.set(true)
    $vettingHistoryError.set(null)
    try {
      const res = await inboxVettingRest(ctx, `/vetting/history?${qs.toString()}`, { timeoutMs: 8000 })
      const rows = Array.isArray(res) ? res : (Array.isArray(res?.runs) ? res.runs : (Array.isArray(res?.items) ? res.items : []))
      $vettingHistory.set(rows)
      return rows
    } catch (e) {
      $vettingHistoryError.set(str(e && e.message ? e.message : e))
      return null
    } finally {
      $vettingHistoryLoading.set(false)
    }
  }

  const setVettingOpen = open => {
    const next = Boolean(open)
    $vettingOpen.set(next)
    if (next) {
      void fetchVettingSummary()
      void fetchVettingHistory()
    }
  }

  const toggleVettingOpen = () => setVettingOpen(!$vettingOpen.get())

  const setVettingRange = range => {
    const next = VETTING_RANGES.includes(range) ? range : '6h'
    $vettingRange.set(next)
    ctx.storage?.set?.('vetter.range', next)
    void fetchVettingSummary(next)
    if ($vettingOpen.get()) void fetchVettingHistory({ range: next })
  }

  const setVettingFilter = filter => {
    const next = VETTING_FILTERS.some(f => f.id === filter) ? filter : 'all'
    $vettingFilter.set(next)
    void fetchVettingHistory({ filter: next })
  }

  const toggleVettingRow = runId => {
    const id = str(runId).trim()
    if (!id) return
    const cur = $vettingExpanded.get() || {}
    $vettingExpanded.set({ ...cur, [id]: !cur[id] })
  }

  const openVettingDisagree = runId => {
    const id = str(runId).trim()
    if (!id) return
    $vettingDisagreeDraft.set({ run_id: id, note: '', recall_to_inbox: false })
  }

  const closeVettingDisagree = () => {
    $vettingDisagreeDraft.set(null)
  }

  const updateVettingDisagree = patch => {
    const cur = $vettingDisagreeDraft.get()
    if (!cur) return
    $vettingDisagreeDraft.set({ ...cur, ...patch })
  }

  const submitVettingFeedback = async (runId, { verdict, note = '', recall_to_inbox = false } = {}) => {
    const id = str(runId).trim()
    if (!id || (verdict !== 'agree' && verdict !== 'disagree')) return null
    $vettingFeedbackBusy.set({ ...($vettingFeedbackBusy.get() || {}), [id]: true })
    const errMap = { ...($vettingFeedbackError.get() || {}) }
    delete errMap[id]
    $vettingFeedbackError.set(errMap)
    try {
      const body = { verdict }
      if (verdict === 'disagree') {
        if (str(note).trim()) body.note = str(note).trim()
        body.recall_to_inbox = Boolean(recall_to_inbox)
      }
      const res = await inboxVettingRest(ctx, `/vetting/${encodeURIComponent(id)}/feedback`, {
        method: 'POST',
        body,
        timeoutMs: 8000
      })
      const trimmedNote = str(note).trim()
      const recalledFlag = res?.recalled ?? res?.recall_to_inbox
      const updatedRows = ($vettingHistory.get() || []).map(row => {
        const rid = str(row?.run_id || row?.id).trim()
        if (rid !== id) return row
        const nextNote = res?.note !== undefined ? str(res.note) : trimmedNote
        const nextRecalled = recalledFlag !== undefined
          ? Boolean(recalledFlag)
          : (verdict === 'disagree' ? Boolean(recall_to_inbox) : row.recalled_to_inbox)
        return {
          ...row,
          human_verdict: res?.verdict ?? verdict,
          human_note: nextNote,
          feedback_verdict: res?.verdict ?? verdict,
          feedback_note: nextNote,
          recalled_to_inbox: nextRecalled,
          human_feedback: {
            verdict: res?.verdict ?? verdict,
            note: nextNote,
            recall_to_inbox: Boolean(nextRecalled)
          }
        }
      })
      $vettingHistory.set(updatedRows)
      if ($vettingDisagreeDraft.get()?.run_id === id) $vettingDisagreeDraft.set(null)
      void fetchVettingSummary()
      if (verdict === 'disagree' && recall_to_inbox && recalledFlag !== false) {
        notifyInboxRefresh()
      }
      return res || { ok: true, run_id: id, verdict }
    } catch (e) {
      $vettingFeedbackError.set({ ...($vettingFeedbackError.get() || {}), [id]: str(e && e.message ? e.message : e) })
      return null
    } finally {
      const nextBusy = { ...($vettingFeedbackBusy.get() || {}) }
      delete nextBusy[id]
      $vettingFeedbackBusy.set(nextBusy)
    }
  }

  const dispose = () => {}

  return {
    $vettingRange,
    $vettingFilter,
    $vettingSummary,
    $vettingSummaryLoading,
    $vettingSummaryError,
    $vettingHistory,
    $vettingHistoryLoading,
    $vettingHistoryError,
    $vettingOpen,
    $vettingExpanded,
    $vettingDisagreeDraft,
    $vettingFeedbackBusy,
    $vettingFeedbackError,
    fetchVettingSummary,
    fetchVettingHistory,
    setVettingOpen,
    toggleVettingOpen,
    setVettingRange,
    setVettingFilter,
    toggleVettingRow,
    openVettingDisagree,
    closeVettingDisagree,
    updateVettingDisagree,
    submitVettingFeedback,
    dispose
  }
}

// ── Auto-Vetter UI (Titlebar Chip & History Panel) ──────────────────────────

const C = {
  muted: 'var(--ui-text-tertiary, var(--muted-foreground))',
  border: 'var(--border)',
  accent: 'var(--accent)'
}

const BTN =
  'inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-(--border) px-2 text-[0.75rem] transition-colors hover:bg-(--chrome-action-hover) disabled:opacity-50'

const ACCENT = { background: 'var(--accent)', color: 'var(--accent-foreground, white)', borderColor: 'var(--accent)' }

const VET_TONE_COLOR = {
  green: '#22c55e',
  blue: '#3b82f6',
  purple: '#a855f7',
  amber: '#f59e0b',
  red: '#ef4444',
  muted: 'var(--ui-text-secondary, #71717a)'
}

function vetBadgeStyle(tone) {
  const color = VET_TONE_COLOR[tone] || VET_TONE_COLOR.muted
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    padding: '1px 7px',
    borderRadius: 999,
    border: `1px solid color-mix(in srgb, ${color} 45%, transparent)`,
    background: `color-mix(in srgb, ${color} 10%, transparent)`,
    color,
    fontSize: '0.6875rem',
    fontWeight: 600,
    lineHeight: 1.3,
    whiteSpace: 'nowrap'
  }
}

export function VetterSpark({ values = [], w = 28, h = 14 }) {
  const list = Array.isArray(values) && values.length ? values.map(x => Number(x) || 0) : [0, 0]
  const ptsArr = list.length === 1 ? [list[0], list[0]] : list
  const mn = Math.min(...ptsArr, 0)
  const mx = Math.max(...ptsArr, 1e-9)
  const span = Math.max(mx - mn, 1e-9)
  const pts = ptsArr
    .map((x, i) => `${((i / Math.max(ptsArr.length - 1, 1)) * w).toFixed(1)},${(h - 1 - ((x - mn) / span) * (h - 2)).toFixed(1)}`)
    .join(' ')
  return jsx('svg', {
    width: w,
    height: h,
    viewBox: `0 0 ${w} ${h}`,
    'aria-hidden': 'true',
    'data-slot': 'vetter-spark',
    className: 'hermes-vet-spark',
    children: jsx('polyline', {
      points: pts,
      fill: 'none',
      stroke: 'currentColor',
      strokeWidth: 1.4
    })
  })
}

export function VetterHistoryPanel({ store }) {
  const range = useValue(store.$vettingRange)
  const filter = useValue(store.$vettingFilter)
  const summary = useValue(store.$vettingSummary)
  const summaryLoading = useValue(store.$vettingSummaryLoading)
  const summaryError = useValue(store.$vettingSummaryError)
  const history = useValue(store.$vettingHistory)
  const historyLoading = useValue(store.$vettingHistoryLoading)
  const historyError = useValue(store.$vettingHistoryError)
  const expandedMap = useValue(store.$vettingExpanded)
  const disagreeDraft = useValue(store.$vettingDisagreeDraft)
  const feedbackBusy = useValue(store.$vettingFeedbackBusy)
  const feedbackError = useValue(store.$vettingFeedbackError)

  const m = extractVettingMetrics(summary)
  const health = vettingHealthStatus(summary, { error: summaryError })

  const metricBoxStyle = {
    display: 'flex',
    flexDirection: 'column',
    gap: 2,
    padding: '7px 9px',
    borderRadius: 8,
    border: `1px solid ${C.border}`,
    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
    minWidth: 0
  }

  return jsxs('div', {
    'data-slot': 'vetter-history-panel',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onKeyDown: onScopedSelectAllKeyDown,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: 12,
      fontSize: '0.8125rem',
      color: 'var(--foreground)',
      userSelect: 'text',
      WebkitUserSelect: 'text',
      outline: 'none'
    },
    children: [
      // Header + Range Selector
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, fontWeight: 650, fontSize: '0.875rem' },
            children: [
              jsx('span', { className: 'hermes-vet-dot', 'data-health': health, 'aria-hidden': 'true' }),
              jsx('span', { children: 'Auto-Vetter' }),
              jsx('span', {
                style: { fontSize: '0.75rem', fontWeight: 500, color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: formatVetRate(summary, { loading: summaryLoading, error: summaryError })
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-range-selector',
            role: 'group',
            'aria-label': 'Vetter time range',
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: [
              ...VETTING_RANGES.map(r =>
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': `vetter-range-${r}`,
                  'aria-pressed': range === r ? 'true' : 'false',
                  style: range === r ? { ...ACCENT, padding: '2px 7px', fontSize: '0.6875rem' } : { padding: '2px 7px', fontSize: '0.6875rem' },
                  onClick: () => store.setVettingRange(r),
                  children: r
                }, r)
              ),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'vetter-refresh',
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => {
                  void store.fetchVettingSummary()
                  void store.fetchVettingHistory()
                },
                children: '↻'
              })
            ]
          })
        ]
      }),

      summaryError
        ? jsx('div', {
            'data-slot': 'vetter-summary-error',
            style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
            children: `Summary unavailable: ${summaryError}`
          })
        : null,

      // Health Strip (5 compact metrics)
      jsxs('div', {
        'data-slot': 'vetter-health-strip',
        style: {
          display: 'grid',
          gridTemplateColumns: 'repeat(5, minmax(0, 1fr))',
          gap: 6
        },
        children: [
          jsxs('div', {
            'data-slot': 'vetter-metric-autoresolved',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Auto-resolved' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.deflectionPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.autoResolved}/${m.total} · ${m.escalated} esc · ${m.failed} fail` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-queue',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Queue & p50' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetLatency(m.p50Ms, m.p50Sec) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.queued}q · ${m.inFlight} active` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-cost',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Spend' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetCost(m.costUsd)}` }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetTokens(m.totalTokens)} · ${formatVetTokens(m.avgTokens)} / ${formatVetCost(m.avgCostUsd)}` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-stick',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Stick Rate' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.stickRatePct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: m.reapprovedCount > 0 ? '#f59e0b' : C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.reapprovedCount} re-approved 2×+` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-agreement',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Agreement' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.agreementPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `👍 ${m.agreedCount} · 👎 ${m.disagreedCount}` })
            ]
          })
        ]
      }),

      // Filter Pills
      jsx('div', {
        'data-slot': 'vetter-filters',
        style: { display: 'flex', flexWrap: 'wrap', gap: 5 },
        children: VETTING_FILTERS.map(f =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': `vetter-filter-${f.id}`,
            'aria-pressed': filter === f.id ? 'true' : 'false',
            style: filter === f.id ? { ...ACCENT, padding: '2px 8px', fontSize: '0.6875rem' } : { padding: '2px 8px', fontSize: '0.6875rem' },
            onClick: () => store.setVettingFilter(f.id),
            children: f.label
          }, f.id)
        )
      }),

      // History List
      jsxs('div', {
        'data-slot': 'vetter-history-list',
        style: { display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 380, overflowY: 'auto' },
        children: [
          historyError
            ? jsx('div', {
                'data-slot': 'vetter-history-error',
                style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
                children: `History unavailable: ${historyError}`
              })
            : null,
          historyLoading && !history.length
            ? jsx('div', { style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'Loading vetter history…' })
            : !history.length
              ? jsx('div', { 'data-slot': 'vetter-history-empty', style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'No vetting runs match this filter.' })
              : history.map((run, idx) => {
                  const runId = str(run.run_id || run.id || `run-${idx}`).trim()
                  const cardTitle = str(run.card_title || run.title || run.card_id || runId)
                  const cardId = str(run.card_id || '').trim()
                  const lane = str(run.lane || run.repo || '').trim()
                  const session = str(run.owning_session_id || run.session_id || '').trim()
                  const outcome = vettingOutcomeMeta(run)
                  const downstream = vettingDownstreamMeta(run)
                  const reapprovalCount = finiteNum(run.reapproval_count) ?? 0
                  const passNum = finiteNum(run.pass_number ?? run.vetting_passes ?? run.pass_count) ?? 1
                  const passes = Math.max(reapprovalCount, passNum, 1)
                  const isReapproved = passes >= 2
                  const latText = formatVetLatency(run.latency_ms, run.latency_s)
                  const runTotalTokens = finiteNum(run.total_tokens ?? run.tokens)
                    ?? ((finiteNum(run.input_tokens) != null || finiteNum(run.output_tokens) != null)
                      ? (finiteNum(run.input_tokens) || 0) + (finiteNum(run.output_tokens) || 0)
                      : null)
                  const tokText = formatVetTokens(runTotalTokens)
                  const costText = formatVetCost(run.cost_usd)
                  const expanded = Boolean(expandedMap[runId])
                  const fbVerdict = str(run.human_verdict ?? run.feedback_verdict ?? run.human_feedback?.verdict ?? '').trim().toLowerCase()
                  const fbNote = str(run.human_note ?? run.feedback_note ?? run.human_feedback?.note ?? '').trim()
                  const recalled = Boolean(run.recalled_to_inbox ?? run.human_feedback?.recall_to_inbox)
                  const isDisagreeOpen = disagreeDraft && disagreeDraft.run_id === runId
                  const busy = Boolean(feedbackBusy[runId])
                  const rowErr = feedbackError[runId]
                  const sources = Array.isArray(run.context_sources)
                    ? run.context_sources
                    : Array.isArray(run.sources)
                      ? run.sources
                      : []
                  const question = str(run.worker_question || run.question || run.original_question || '').trim()
                  const rationale = str(run.rationale || run.vetter_rationale || run.why_agent_could_not_decide || run.summary || '').trim()

                  return jsxs('div', {
                    'data-slot': 'vetter-history-row',
                    'data-run-id': runId,
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: `1px solid ${C.border}`,
                      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
                    },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'flex-start', gap: 8 },
                        children: [
                          jsxs('button', {
                            type: 'button',
                            'data-action': 'vetter-toggle-row',
                            'aria-expanded': expanded ? 'true' : 'false',
                            onClick: e => {
                              if (hasSelectionWithin(e)) return
                              store.toggleVettingRow(runId)
                            },
                            style: {
                              flex: 1,
                              minWidth: 0,
                              textAlign: 'left',
                              background: 'transparent',
                              border: 0,
                              padding: 0,
                              cursor: 'pointer',
                              color: 'inherit',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 3,
                              userSelect: 'text',
                              WebkitUserSelect: 'text'
                            },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5 },
                                children: [
                                  jsx('span', { style: { fontWeight: 600, fontSize: '0.8125rem' }, children: cardTitle }),
                                  jsx('span', { 'data-slot': 'vetter-outcome-badge', style: vetBadgeStyle(outcome.tone), children: outcome.label }),
                                  jsx('span', {
                                    'data-slot': 'vetter-pass-badge',
                                    style: vetBadgeStyle(isReapproved ? 'amber' : 'muted'),
                                    children: isReapproved ? `${passes}× re-approved` : '1st pass'
                                  }),
                                  downstream
                                    ? jsx('span', {
                                        'data-slot': 'vetter-downstream-badge',
                                        style: vetBadgeStyle(downstream.tone),
                                        children: downstream.label
                                      })
                                    : null
                                ]
                              }),
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                children: [
                                  cardId ? jsx('span', { children: cardId }) : null,
                                  lane ? jsx('span', { children: `· ${lane}` }) : null,
                                  session ? jsx('span', { children: `· ${session}` }) : null,
                                  jsx('span', { 'data-slot': 'vetter-row-cost', children: `· ${latText} · ${tokText} tok · ${costText}` }),
                                  ago(run.ended_at || run.started_at || run.created_at || run.completed_at) ? jsx('span', { children: `· ${ago(run.ended_at || run.started_at || run.created_at || run.completed_at)}` }) : null
                                ]
                              })
                            ]
                          }),

                          jsxs('div', {
                            'data-slot': 'vetter-feedback-controls',
                            style: { display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 },
                            children: [
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-agree',
                                'aria-pressed': fbVerdict === 'agree' ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'agree'
                                  ? { ...vetBadgeStyle('green'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => void store.submitVettingFeedback(runId, { verdict: 'agree' }),
                                children: fbVerdict === 'agree' ? '👍 Agreed' : '👍 Agree'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree',
                                'aria-pressed': fbVerdict === 'disagree' || isDisagreeOpen ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'disagree'
                                  ? { ...vetBadgeStyle('red'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => isDisagreeOpen ? store.closeVettingDisagree() : store.openVettingDisagree(runId),
                                children: fbVerdict === 'disagree' ? '👎 Disagreed' : '👎 Disagree'
                              })
                            ]
                          })
                        ]
                      }),

                      fbVerdict === 'disagree' && (fbNote || recalled)
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-summary',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: [fbNote ? `Note: ${fbNote}` : '', recalled ? 'Recalled to Inbox' : ''].filter(Boolean).join(' · ')
                          })
                        : null,

                      rowErr
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-error',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: `Feedback error: ${rowErr}`
                          })
                        : null,

                      isDisagreeOpen
                        ? jsxs('div', {
                            'data-slot': 'vetter-disagree-form',
                            style: {
                              display: 'flex',
                              flexWrap: 'wrap',
                              alignItems: 'center',
                              gap: 6,
                              padding: '6px 8px',
                              borderRadius: 6,
                              border: `1px solid ${C.border}`,
                              background: 'color-mix(in srgb, var(--foreground) 4%, transparent)'
                            },
                            children: [
                              jsx('input', {
                                type: 'text',
                                'data-slot': 'vetter-disagree-note',
                                value: disagreeDraft.note,
                                placeholder: 'Why do you disagree? (optional 1-line note)…',
                                className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.75rem] outline-none focus:border-(--accent)',
                                onChange: e => store.updateVettingDisagree({ note: e.target.value })
                              }),
                              jsxs('label', {
                                style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.6875rem', cursor: 'pointer', whiteSpace: 'nowrap' },
                                children: [
                                  jsx('input', {
                                    type: 'checkbox',
                                    'data-slot': 'vetter-disagree-recall',
                                    checked: Boolean(disagreeDraft.recall_to_inbox),
                                    onChange: e => store.updateVettingDisagree({ recall_to_inbox: Boolean(e.target.checked) })
                                  }),
                                  jsx('span', { children: 'Recall card to Inbox' })
                                ]
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-submit',
                                style: ACCENT,
                                disabled: busy,
                                onClick: () =>
                                  void store.submitVettingFeedback(runId, {
                                    verdict: 'disagree',
                                    note: disagreeDraft.note,
                                    recall_to_inbox: disagreeDraft.recall_to_inbox
                                  }),
                                children: 'Submit'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-cancel',
                                onClick: () => store.closeVettingDisagree(),
                                children: 'Cancel'
                              })
                            ]
                          })
                        : null,

                      expanded
                        ? jsxs('div', {
                            'data-slot': 'vetter-row-details',
                            style: {
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                              paddingTop: 6,
                              borderTop: `1px dashed ${C.border}`,
                              fontSize: '0.75rem'
                            },
                            children: [
                              question
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-question',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Worker Question' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: question })
                                    ]
                                  })
                                : null,
                              rationale
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-rationale',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Vetter Rationale' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: rationale })
                                    ]
                                  })
                                : null,
                              sources.length
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-sources',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Context Sources Consulted' }),
                                      jsx('div', {
                                        style: { display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 2 },
                                        children: sources.map((src, sIdx) =>
                                          jsx('span', {
                                            style: { padding: '1px 6px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.6875rem', color: C.muted },
                                            children: typeof src === 'string' ? src : str(src?.label || src?.name || src?.path || src?.kind || JSON.stringify(src))
                                          }, sIdx)
                                        )
                                      })
                                    ]
                                  })
                                : null
                            ]
                          })
                        : null
                    ]
                  }, runId)
                })
        ]
      })
    ]
  })
}

export function VetterTitlebarChip({ store, placement = 'titlebar' }) {
  const summary = useValue(store.$vettingSummary)
  const loading = useValue(store.$vettingSummaryLoading)
  const error = useValue(store.$vettingSummaryError)
  const open = useValue(store.$vettingOpen)

  useEffect(() => {
    void store.fetchVettingSummary()
    const timer = typeof setInterval === 'function'
      ? setInterval(() => { if (!isHidden()) void store.fetchVettingSummary() }, VETTING_POLL_MS)
      : null
    const onToggle = () => store.toggleVettingOpen()
    const onShow = () => store.setVettingOpen(true)
    if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener(VETTER_TOGGLE_EVENT, onToggle)
      window.addEventListener(VETTER_SHOW_EVENT, onShow)
    }
    return () => {
      if (timer != null && typeof clearInterval === 'function') clearInterval(timer)
      if (typeof window !== 'undefined' && window.removeEventListener) {
        window.removeEventListener(VETTER_TOGGLE_EVENT, onToggle)
        window.removeEventListener(VETTER_SHOW_EVENT, onShow)
      }
    }
  }, [store])

  const health = vettingHealthStatus(summary, { error })
  const rateText = formatVetRate(summary, { loading, error })
  const q = vettingQueueCounts(summary)
  const sparkVals = vettingSparkValues(summary)
  const tip = vettingTooltipText(summary, { loading, error })
  const inTitlebar = placement === 'titlebar'

  const chipNode = jsxs(inTitlebar ? 'span' : 'button', {
    ...(inTitlebar ? {} : { type: 'button', onClick: () => store.toggleVettingOpen() }),
    className: 'hermes-vet-tbchip',
    'data-slot': 'vetter-titlebar-chip',
    'data-health': health,
    'aria-label': `Auto-Vetter: ${rateText}`,
    title: tip,
    children: [
      jsx('span', { className: 'hermes-vet-dot', 'data-slot': 'vetter-health-dot', 'data-health': health, 'aria-hidden': 'true' }),
      jsx(VetterSpark, { values: sparkVals }),
      jsx('span', { 'data-slot': 'vetter-rate', children: rateText }),
      q.total > 0
        ? jsx('span', { className: 'hermes-vet-queue', 'data-slot': 'vetter-queue', children: `· ${q.total}q` })
        : null
    ]
  })

  const PopoverComp = sdk.Popover
  const PopoverTriggerComp = sdk.PopoverTrigger
  const PopoverContentComp = sdk.PopoverContent
  if (PopoverComp && PopoverTriggerComp && PopoverContentComp) {
    const stop = e => e.stopPropagation()
    return jsxs(PopoverComp, {
      open,
      onOpenChange: v => store.setVettingOpen(v),
      children: [
        jsx(PopoverTriggerComp, { asChild: true, children: chipNode }),
        jsx(PopoverContentComp, {
          onOpenAutoFocus: e => e.preventDefault(),
          side: inTitlebar ? 'bottom' : 'top',
          align: 'end',
          sticky: 'always',
          'aria-label': 'Auto-Vetter History',
          onFocus: stop,
          onClick: stop,
          onPointerDown: stop,
          onPointerMove: stop,
          onPointerUp: stop,
          onKeyDown: e => { if (e.key !== 'Escape') e.stopPropagation() },
          onFocusOutside: e => e.preventDefault(),
          style: { width: 'min(680px, calc(100vw - 24px))', maxHeight: '84vh', overflowY: 'auto', padding: 0 },
          children: jsx(VetterHistoryPanel, { store })
        })
      ]
    })
  }

  return jsxs('span', {
    'data-slot': 'vetter-chip-wrap',
    children: [
      chipNode,
      open ? jsx(VetterHistoryPanel, { store }) : null
    ]
  })
}

export function vetterTitlebarTool(store) {
  return {
    id: 'vetter',
    label: 'Auto-Vetter',
    title: 'Auto-Vetter rate & history. Click to inspect decisions and spot-check.',
    span: VETTER_TITLEBAR_SPAN,
    className: 'hermes-vet-tool',
    icon: jsx(VetterTitlebarChip, { store, placement: 'titlebar' }),
    onSelect: event => {
      if (!event || event.detail === 0 || (event.currentTarget && event.target === event.currentTarget)) {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
          window.dispatchEvent(new window.Event(VETTER_TOGGLE_EVENT))
        } else {
          store.toggleVettingOpen()
        }
      }
    }
  }
}

export default {
  id: ID,
  name: 'Auto-Vetter',
  description: 'Titlebar rate chip, health strip, and spot-check history for Auto-Vetter.',
  register(ctx) {
    const store = createStore(ctx)
    if (typeof window !== 'undefined') window.__vetter = { store }
    syncVetterStyle(true)
    ctx.onDispose?.(() => syncVetterStyle(false))
    ctx.onDispose?.(() => store.dispose())
    // Auto-Vetter titlebar chip (right of throughput order 40, left of llm-split order 50)
    ctx.register({ id: 'vetter-titlebar-chip', area: 'titleBar.tools.right', order: 45, data: vetterTitlebarTool(store) })
    const showVetter = () => {
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
        window.dispatchEvent(new window.Event(VETTER_SHOW_EVENT))
      } else {
        store.setVettingOpen(true)
      }
    }
    ctx.register({
      id: 'show-vetter',
      area: PALETTE_AREA,
      data: {
        id: 'inbox.showVetter',
        action: 'inbox.showVetter',
        title: 'Show Auto-Vetter History',
        label: 'Show Auto-Vetter History',
        keywords: ['vetter', 'autovet', 'vet', 'history', 'inbox'],
        handler: showVetter,
        onSelect: showVetter,
        run: showVetter
      }
    })
    log('registered')
  }
}
