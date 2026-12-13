import { str } from './aurora-client.js'
import { extractPrNum } from './deck-status.js'

export function fmtRelShort(ts) {
  const ms = parseUtcTsMs(ts)
  if (ms == null) return '—'
  const sec = Math.max(0, Math.round((Date.now() - ms) / 1000))
  if (sec < 60) return `${sec}s ago`
  const min = Math.round(sec / 60)
  if (min < 60) return `${min}m ago`
  const hr = Math.round(min / 60)
  if (hr < 48) return `${hr}h ago`
  return `${Math.round(hr / 24)}d ago`
}

function parseUtcTsMs(ts) {
  if (ts == null || ts === '') return null
  if (typeof ts === 'number') {
    const ms = ts > 1e12 ? ts : ts * 1000
    return Number.isFinite(ms) && ms > 0 ? ms : null
  }
  const raw = str(ts).trim()
  if (!raw) return null
  const normalized = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw) ? `${raw}Z` : raw
  const ms = Date.parse(normalized)
  return Number.isFinite(ms) && ms > 0 ? ms : null
}

export function fmtDurationCompact(ts, nowMs = Date.now()) {
  const ms = parseUtcTsMs(ts)
  if (ms == null) return null
  const sec = Math.max(0, Math.floor((nowMs - ms) / 1000))
  if (sec < 60) return '<1m'
  const totalMin = Math.floor(sec / 60)
  if (totalMin < 60) return `${totalMin}m`
  const totalHr = Math.floor(totalMin / 60)
  const remMin = totalMin % 60
  if (totalHr < 24) return remMin > 0 ? `${totalHr}h ${remMin}m` : `${totalHr}h`
  const days = Math.floor(totalHr / 24)
  const remHr = totalHr % 24
  return remHr > 0 ? `${days}d ${remHr}h` : `${days}d`
}

const CI_QUEUE_WAIT_KINDS = new Set(['github_pr_checks', 'merge_queue', 'github_pr_merged', 'github_run'])

export function buildLaneMilestoneRows(view, { includeEmpty = false } = {}) {
  const rawGroups = Array.isArray(view?.telemetry?.groups) ? view.telemetry.groups : []
  const allCards = Array.isArray(view?.telemetry?.cards)
    ? view.telemetry.cards
    : (Array.isArray(view?.cards) ? view.cards : [])

  // Single O(C) pass to bucket cards by milestone/group key
  const cardsByMs = new Map()
  for (const c of allCards) {
    const cms = str(c?.ms ?? c?.milestone ?? c?.group ?? '').trim()
    if (!cms) continue
    let list = cardsByMs.get(cms)
    if (!list) {
      list = []
      cardsByMs.set(cms, list)
    }
    list.push(c)
  }

  const groups = rawGroups.length > 0
    ? rawGroups
    : [...new Set([...cardsByMs.keys(), ...Object.keys(view?.telemetry?.settledByGroup || {}).filter(Boolean)])].map(ms => ({ id: ms, label: ms, sub: '' }))

  const rows = groups.map(g => {
    const id = str(g?.id ?? g?.name ?? '').trim()
    const nameKey = str(g?.name ?? '').trim()
    const label = str(g?.label || g?.name || id).trim() || id
    const sub = str(g?.sub || g?.subtitle || '').trim()
    const byId = id ? (cardsByMs.get(id) || []) : []
    const byName = (nameKey && nameKey !== id) ? (cardsByMs.get(nameKey) || []) : []
    const gCards = byName.length > 0 ? [...byId, ...byName] : byId

    const settled = view?.compact ? view?.telemetry?.settledByGroup || {} : {}
    const historicalDone = (Number(settled[id]) || 0) + (nameKey && nameKey !== id ? Number(settled[nameKey]) || 0 : 0)
    let done = historicalDone
    let running = 0
    let ciQueue = 0
    let depGated = 0
    let total = 0

    if (gCards.length > 0 || historicalDone > 0) {
      total = gCards.length + historicalDone
      for (const c of gCards) {
        const cls = classifyMilestoneCard(c)
        if (cls.bucket === 'done') done += 1
        else if (cls.bucket === 'running') running += 1
        else if (cls.bucket === 'ciQueue') ciQueue += 1
        else if (cls.bucket === 'depGated') depGated += 1
      }
    } else {
      done = Number(g?.done ?? g?.settled ?? 0) || 0
      running = Number(g?.running ?? 0) || 0
      ciQueue = Number(g?.ci_queue ?? g?.ciQueue ?? 0) || 0
      depGated = Number(g?.dep_gated ?? g?.depGated ?? 0) || 0
      total = Math.max(done + running + ciQueue + depGated, Number(g?.total ?? 0) || 0)
    }

    const pct = total > 0 ? Math.round((done / total) * 100) : 0
    const donePct = total > 0 ? (done / total) * 100 : 0
    const runningPct = total > 0 ? (running / total) * 100 : 0
    const ciQueuePct = total > 0 ? (ciQueue / total) * 100 : 0
    const depGatedPct = total > 0 ? (depGated / total) * 100 : 0

    return { id, label, sub, done, running, ciQueue, depGated, total, pct, donePct, runningPct, ciQueuePct, depGatedPct, cards: gCards }
  })

  if (includeEmpty) return rows
  const nonEmpty = rows.filter(r => r.total > 0)
  return nonEmpty.length > 0 ? nonEmpty : rows
}

export function isMilestoneComplete(ms) {
  if (!ms) return false
  const total = Number(ms.total) || 0
  const done = Number(ms.done) || 0
  if (total <= 0 || done < total) return false
  return (Number(ms.running) || 0) === 0
    && (Number(ms.ciQueue) || 0) === 0
    && (Number(ms.depGated) || 0) === 0
}

export function buildLaneInFlightRows(view, activeNowCards = [], nowMs = Date.now()) {
  const allCards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : (Array.isArray(view?.cards) ? view.cards : [])
  const telById = new Map()
  for (const c of allCards) {
    const cid = str(c?.id || c?.card_id || '').trim()
    if (cid) telById.set(cid, c)
  }
  const seen = new Set()
  const rows = []
  const pushItem = (c, telCard) => {
    const cardId = str(c?.card_id || c?.id || telCard?.id || '').trim()
    if (!cardId || seen.has(cardId)) return
    seen.add(cardId)
    const title = str(c?.title || telCard?.title || cardId).trim()
    const track = str(telCard?.ms || telCard?.milestone || c?.subsystem || c?.ms || c?.phase || '').trim()
    const worker = str(c?.lease?.owner || c?.lease?.worker_id || c?.worker || telCard?.wk || telCard?.worker || '').trim()
    const nowStartedMs = parseUtcTsMs(c?.claimed_at || c?.phase_since || telCard?.rs || c?.started_at)
    const totalStartedMs = parseUtcTsMs(telCard?.sa || c?.first_started_at || c?.started_at || c?.claimed_at || c?.phase_since || telCard?.rs)
    const nowElapsedMs = nowStartedMs != null ? Math.max(0, nowMs - nowStartedMs) : 0
    const nowLabel = nowStartedMs != null ? (fmtDurationCompact(nowStartedMs, nowMs) || '—') : '—'
    const totalLabel = totalStartedMs != null ? (fmtDurationCompact(totalStartedMs, nowMs) || nowLabel) : nowLabel
    const runs = Number(c?.runs ?? telCard?.rc ?? c?.run_count ?? 0) || 0
    const maxRuns = Number(c?.max_runs ?? telCard?.mr ?? 0) || 0
    const prNum = extractPrNum(c) || (telCard ? extractPrNum(telCard) : null)
    const workingSessionId = str(c?.working_session_id || telCard?.working_session_id || telCard?.worker_session_id || '').trim()
    rows.push({ cardId, title, track, worker, nowElapsedMs, nowLabel, totalLabel, runs, maxRuns, prNum, workingSessionId })
  }
  for (const c of (Array.isArray(view?.active) ? view.active : [])) {
    const cid = str(c?.card_id || c?.id || '').trim()
    if (cid && !isLoopCardActivelyRunning(c, telById.get(cid))) seen.add(cid)
  }
  for (const c of (Array.isArray(activeNowCards) ? activeNowCards : [])) {
    if (!c) continue
    const cid = str(c.card_id || c.id || '').trim()
    const telCard = cid ? telById.get(cid) : null
    if (!isLoopCardActivelyRunning(c, telCard)) {
      if (cid) seen.add(cid)
      continue
    }
    pushItem(c, telCard)
  }
  for (const tc of allCards) {
    if (isLoopCardActivelyRunning(tc, tc)) pushItem(tc, tc)
  }
  rows.sort((a, b) => (b.nowElapsedMs - a.nowElapsedMs) || a.cardId.localeCompare(b.cardId))
  return rows
}

export function classifyMilestoneCard(c) {
  const st = str(c?.st ?? c?.status ?? '').toLowerCase()
  const waitKind = str(c?.wait?.kind || '').toLowerCase()
  const unmet = Number(c?.unmet || 0) || 0
  const cbTripped = Boolean(c?.cbTripped === true || c?.cb_tripped === true || c?.circuit_breaker?.tripped === true)
  if (st === 'done' || st === 'settled' || st === 'completed') {
    return { bucket: 'done', rank: 4, color: '#22c55e', label: 'DONE' }
  }
  if (st === 'running' || st === 'in_progress') {
    return { bucket: 'running', rank: 0, color: '#3b82f6', label: 'RUN' }
  }
  if (
    st === 'review'
    || st === 'ci'
    || st === 'ci_waiting'
    || st === 'merge_queue'
    || (st === 'scheduled' && (CI_QUEUE_WAIT_KINDS.has(waitKind) || c?.pr != null))
  ) {
    return { bucket: 'ciQueue', rank: 1, color: '#f59e0b', label: st === 'merge_queue' ? 'MQ' : 'CI' }
  }
  if (st === 'blocked' || st === 'dep_gated' || st === 'waiting' || unmet > 0) {
    return {
      bucket: 'depGated',
      rank: 2,
      color: cbTripped ? '#ef4444' : '#6b7280',
      label: cbTripped ? 'CB' : (unmet > 0 ? `dep:${unmet}` : (st === 'blocked' ? 'BLK' : 'WAIT'))
    }
  }
  if (st === 'scheduled') {
    return { bucket: 'ready', rank: 3, color: '#a855f7', label: 'SCHEDULED' }
  }
  return { bucket: 'ready', rank: 3, color: '#06b6d4', label: st ? st.toUpperCase() : 'READY' }
}

export function isLoopCardActivelyRunning(c, telCard = null) {
  if (!c || typeof c !== 'object') return false
  const rawSt = str(c.status ?? c.st ?? '').trim().toLowerCase()
  if (rawSt && rawSt !== 'running' && rawSt !== 'in_progress') return false
  const grp = str(c.group || '').trim().toLowerCase()
  if (grp) return grp === 'running'
  if (rawSt) return true
  const telSt = str(telCard?.st ?? telCard?.status ?? '').trim().toLowerCase()
  if (telSt) return telSt === 'running' || telSt === 'in_progress'
  return Boolean(c.current_run_id || c.lease?.owner || c.lease?.worker_id || c.worker || c.wk || c.claimed_at)
}
