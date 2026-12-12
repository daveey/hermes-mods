// Split from vetter/view.js: core
import * as sdk from '@hermes/plugin-sdk'
import { atom, host } from '@hermes/plugin-sdk'

export const ID = 'vetter'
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
export const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
export const log = (...a) => console.info(`[${ID}]`, ...a)
export const isHidden = () => typeof document !== 'undefined' && !!document.hidden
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
export function hasSelectionWithin(e) {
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

export function finiteNum(v) {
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
