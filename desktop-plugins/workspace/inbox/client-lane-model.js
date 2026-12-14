import { describeConcurrencyAttribution, isLaneMainCiRed, parseMaxCap } from './client-role-policy.js'
import { str } from './client-shared.js'

export function normalizeLoopSpecs(view) {
  const kaizen = view?.telemetry?.kaizen || {}
  const queue = view?.queue || {}
  const out = []
  const seen = new Set()
  const pushSpec = (item, defaultStage) => {
    if (!item) return
    const obj = typeof item === 'string'
      ? { file: item, title: item.split('/').pop(), stage: defaultStage }
      : { ...item, stage: str(item.stage || item.status || defaultStage) }
    const rawFile = str(obj.file || obj.path || obj.filename || obj.name || obj.id || '')
    const basename = rawFile ? rawFile.split('/').pop() : ''
    const key = `${str(obj.stage).toLowerCase()}:${basename || str(obj.title)}`
    if (seen.has(key)) return
    seen.add(key)
    out.push({ ...obj, file: rawFile || basename, basename })
  }
  const proposed = Array.isArray(queue.proposed_specs) && queue.proposed_specs.length
    ? queue.proposed_specs
    : Array.isArray(kaizen?.specDetails?.proposed) && kaizen.specDetails.proposed.length
      ? kaizen.specDetails.proposed
      : Array.isArray(kaizen?.specs?.proposed)
        ? kaizen.specs.proposed
        : []
  const active = Array.isArray(queue.active_specs) && queue.active_specs.length
    ? queue.active_specs
    : Array.isArray(kaizen?.specDetails?.active) && kaizen.specDetails.active.length
      ? kaizen.specDetails.active
      : Array.isArray(kaizen?.specs?.active)
        ? kaizen.specs.active
        : []
  const implemented = Array.isArray(kaizen?.specDetails?.implemented) && kaizen.specDetails.implemented.length
    ? kaizen.specDetails.implemented
    : Array.isArray(kaizen?.specs?.implemented)
      ? kaizen.specs.implemented
      : []
  for (const s of proposed) pushSpec(s, 'proposed')
  for (const s of active) pushSpec(s, 'active')
  for (const s of implemented) pushSpec(s, 'implemented')
  if (Array.isArray(kaizen?.specs)) {
    for (const s of kaizen.specs) pushSpec(s, 'proposed')
  }
  return out
}

/** Compact unitless tok/m cell value (column header carries the `tok/m` unit). */
export function fmtLaneTokensPerMin(v) {
  const n = Number(v)
  if (!Number.isFinite(n) || n <= 0) return '—'
  if (n >= 999_500) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (n >= 100_000) return `${Math.round(n / 1000)}k`
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`
  if (n >= 1) return String(Math.round(n))
  return '<1'
}

export function buildSidebarLaneRows({ loopsData, loopsGateway = '', attention = [], asksHealthy = {}, matchLoopForEntry = null } = {}) {
  const ld = loopsData && typeof loopsData === 'object' ? loopsData : {}
  const loops = Array.isArray(ld.loops) ? ld.loops : []
  const projectRoleMixes = Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : []
  const lanesWithoutLoop = Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : []
  const auroraLanesObj = ld.aurora_lanes && typeof ld.aurora_lanes === 'object' && !Array.isArray(ld.aurora_lanes)
    ? ld.aurora_lanes
    : {}

  const loopByLane = new Map(loops.map(l => [str(l.lane), l]))
  const projMixByLane = new Map(projectRoleMixes.map(p => [str(p.lane), p]))
  const extraByLane = new Map()
  for (const l of lanesWithoutLoop) {
    const ln = str(l?.lane || l?.name).trim()
    if (!ln || loopByLane.has(ln) || extraByLane.has(ln)) continue
    extraByLane.set(ln, l)
  }

  const liveNeedsYouByLane = new Map()
  const gwKey = str(loopsGateway).trim()
  const loopsGwAsksHealthy = gwKey
    ? Boolean(asksHealthy && typeof asksHealthy === 'object' && asksHealthy[gwKey] === true)
    : Boolean(asksHealthy && typeof asksHealthy === 'object' && Object.values(asksHealthy).some(Boolean))
  if (Array.isArray(attention)) {
    for (const entry of attention) {
      if (!entry || entry.resolvedByAgent || entry.kind === 'idea_approval' || entry.raw?.kind === 'idea_approval') continue
      const matched = typeof matchLoopForEntry === 'function' ? matchLoopForEntry(entry) : null
      const raw = entry.raw && typeof entry.raw === 'object' ? entry.raw : {}
      const ctxObj = raw.context && typeof raw.context === 'object' ? raw.context : {}
      const ln = str(matched?.lane || raw.lane || ctxObj.lane).trim().toLowerCase()
      if (ln) liveNeedsYouByLane.set(ln, (liveNeedsYouByLane.get(ln) || 0) + 1)
    }
  }

  const isActiveUnlinked = (ln, l) => Boolean(l) && (
    (Number(l.running ?? l.active_runs ?? 0) || 0) > 0
    || (Number(l.ready ?? 0) || 0) > 0
    || (Number(l.scheduled ?? 0) || 0) > 0
    || (Number(l.blocked ?? 0) || 0) > 0
    || (Number(l.cb_tripped ?? 0) || 0) > 0
    || (Number(l.needs_you ?? 0) || 0) > 0
    || (liveNeedsYouByLane.get(ln.toLowerCase()) || 0) > 0
    || (Number(l.tokens_per_min ?? l.tokens_per_sec ?? 0) || 0) > 0
    || parseMaxCap(l.max_concurrent_runs) !== null
    || Boolean(l.paused)
    || l.status === 'paused'
  )

  const unlinkedCandidates = [...new Set([
    ...projectRoleMixes.map(p => str(p.lane).trim()),
    ...extraByLane.keys()
  ].filter(ln => ln && !loopByLane.has(ln)))]
  const activeUnlinkedNames = unlinkedCandidates.filter(
    ln => isActiveUnlinked(ln, extraByLane.get(ln)) || isActiveUnlinked(ln, projMixByLane.get(ln))
  )

  const laneOrder = [...new Set([
    ...loops.map(l => str(l.lane)),
    ...activeUnlinkedNames
  ].filter(Boolean))]

  const winHours = ld.window === '1h' ? 1 : ld.window === '1d' ? 24 : ld.window === '30d' ? 720 : 168

  const rows = laneOrder.map(lane => {
    const lp = loopByLane.get(lane) || null
    const pm = projMixByLane.get(lane) || null
    const al = extraByLane.get(lane) || (auroraLanesObj[lane] && typeof auroraLanesObj[lane] === 'object' ? auroraLanesObj[lane] : null)
    const rm = pm || (lp?.role_mix && typeof lp.role_mix === 'object' ? lp.role_mix : null) || (al?.role_mix && typeof al.role_mix === 'object' ? al.role_mix : null)
    const totals = rm?.totals || {}
    const rawTitle = str(lp?.title || lp?.repo_name || pm?.title || al?.title || lane).trim() || lane
    const title = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(rawTitle) ? rawTitle.split('/')[1] : rawTitle
    const running = Number(lp?.running ?? lp?.active_runs ?? al?.running ?? al?.active_runs ?? pm?.running ?? 0) || 0
    const ready = Number(lp?.ready ?? al?.ready ?? pm?.ready ?? 0) || 0
    const scheduled = Number(lp?.scheduled ?? al?.scheduled ?? pm?.scheduled ?? 0) || 0
    const blocked = Number(lp?.blocked ?? al?.blocked ?? pm?.blocked ?? 0) || 0
    const rawOpenSum = running + ready + scheduled + blocked
    const explicitRem = lp?.remaining ?? al?.remaining ?? pm?.remaining
    const openTasks = explicitRem != null && Number.isFinite(Number(explicitRem)) && Number(explicitRem) >= 0
      ? Math.max(Number(explicitRem), rawOpenSum)
      : rawOpenSum
    const cbTripped = Number(lp?.cb_tripped ?? lp?.cbTrippedCount ?? al?.cb_tripped ?? pm?.cb_tripped ?? 0) || 0
    const maxSlots = parseMaxCap(lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? pm?.max_concurrent_runs)
    const missingLane = Boolean(lp) && (lp.status || lp.lane_status) === 'missing_lane'
    const lifecycle = [lp, al, pm].find(item => typeof item?.paused === 'boolean')
    const isPaused = Boolean(lifecycle?.paused ?? ((lp?.status || lp?.lane_status || al?.status || pm?.status) === 'paused'))
    const health = (lp?.health && typeof lp.health === 'object' ? lp.health : null)
      || (pm?.health && typeof pm.health === 'object' ? pm.health : null)
      || (al?.health && typeof al.health === 'object' ? al.health : null)
    const wm = health?.watch_main && typeof health.watch_main === 'object' ? health.watch_main : null
    const throttleReason = str(lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? pm?.max_concurrent_runs_reason).trim()
    const concAttr = describeConcurrencyAttribution({
      max_concurrent_runs: pm?.max_concurrent_runs ?? lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? maxSlots,
      max_concurrent_runs_set_by: pm?.max_concurrent_runs_set_by ?? lp?.max_concurrent_runs_set_by ?? al?.max_concurrent_runs_set_by ?? null,
      max_concurrent_runs_reason: pm?.max_concurrent_runs_reason ?? lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? null,
      max_concurrent_runs_expires_at: pm?.max_concurrent_runs_expires_at ?? lp?.max_concurrent_runs_expires_at ?? al?.max_concurrent_runs_expires_at ?? null
    })
    const isThrottled = !missingLane && !isPaused && (
      Boolean(lp?.concurrency_capped ?? al?.concurrency_capped ?? pm?.concurrency_capped)
      || lp?.limiter?.kind === 'concurrency'
      || concAttr.kind === 'throttle'
      || (maxSlots !== null && (running > maxSlots || (maxSlots === 0 && (running > 0 || ready > 0)) || (running >= maxSlots && ready > 0)))
    )
    const isStuck = cbTripped > 0 || (!missingLane && !isPaused && running === 0 && blocked > 0)
    const isCiRed = !missingLane && isLaneMainCiRed({ watchMain: wm, concAttr })
    const nextGate = lp?.next_gate && typeof lp.next_gate === 'object' ? lp.next_gate : null
    const hasHold = Boolean(nextGate?.hasHumanHold)
    const rawBackendNeedsYou = lp?.needs_you ?? pm?.needs_you ?? al?.needs_you
    const hasExplicitBackendNeedsYou = (
      (typeof rawBackendNeedsYou === 'number' && Number.isFinite(rawBackendNeedsYou))
      || (typeof rawBackendNeedsYou === 'string' && rawBackendNeedsYou.trim() !== '' && Number.isFinite(Number(rawBackendNeedsYou)))
    )
    const backendNeedsYou = hasExplicitBackendNeedsYou
      ? Math.max(0, Number(rawBackendNeedsYou))
      : (hasHold ? 1 : 0)
    const liveCount = liveNeedsYouByLane.get(lane.toLowerCase()) || 0
    const needsYou = loopsGwAsksHealthy
      ? liveCount
      : Math.max(liveCount, backendNeedsYou)

    const explicitTpm = lp?.tokens_per_min ?? pm?.tokens_per_min ?? al?.tokens_per_min
    const explicitTps = lp?.tokens_per_sec ?? pm?.tokens_per_sec ?? al?.tokens_per_sec
    let tokensPerMin = 0
    if (explicitTpm != null && Number.isFinite(Number(explicitTpm)) && Number(explicitTpm) >= 0) {
      tokensPerMin = Number(explicitTpm)
    } else if (explicitTps != null && Number.isFinite(Number(explicitTps)) && Number(explicitTps) >= 0) {
      tokensPerMin = Math.round(Number(explicitTps) * 60 * 10) / 10
    } else if (rm) {
      const pts = Array.isArray(rm.series) ? rm.series : []
      if (pts.length > 0 && pts[pts.length - 1] && typeof pts[pts.length - 1] === 'object') {
        const bucketMin = Math.max(1 / 60, (winHours * 60) / pts.length)
        const lastTok = Number(pts[pts.length - 1].tokens ?? 0) || 0
        if (lastTok > 0) tokensPerMin = Math.round((lastTok / bucketMin) * 10) / 10
      } else if ((Number(totals.tokens) || 0) > 0 && winHours > 0) {
        tokensPerMin = Math.round(((Number(totals.tokens) || 0) / (winHours * 60)) * 10) / 10
      }
    }

    return {
      lane,
      canClearConcurrency: (lp?.available_actions ?? al?.available_actions ?? pm?.available_actions ?? []).includes('clear_concurrency'),
      title,
      hasLoop: Boolean(lp),
      running,
      ready,
      scheduled,
      openTasks,
      maxSlots,
      blocked,
      cbTripped,
      concAttr,
      needsYou,
      tokensPerMin,
      tokensPerSec: Math.round((tokensPerMin / 60) * 10) / 10,
      totalTokens: Number(totals.tokens ?? 0) || 0,
      isPaused,
      pauseEpoch: lifecycle?.pause_epoch,
      isCiRed,
      isThrottled,
      throttleReason,
      isStuck
    }
  })

  rows.sort((a, b) => {
    if ((a.needsYou > 0) !== (b.needsYou > 0)) return a.needsYou > 0 ? -1 : 1
    if (b.needsYou !== a.needsYou) return b.needsYou - a.needsYou
    if (b.running !== a.running) return b.running - a.running
    if (a.isThrottled !== b.isThrottled) return a.isThrottled ? -1 : 1
    if (b.tokensPerMin !== a.tokensPerMin) return b.tokensPerMin - a.tokensPerMin
    if (b.blocked !== a.blocked) return b.blocked - a.blocked
    if (a.hasLoop !== b.hasLoop) return a.hasLoop ? -1 : 1
    if (b.totalTokens !== a.totalTokens) return b.totalTokens - a.totalTokens
    return a.lane.localeCompare(b.lane)
  })
  return rows
}

// ── Three-Column Right-Pane Lane Deck (`inbox:lane-deck`) & Wide Role Log ──

export const LANE_DECK_SECTION_IDS = ['meta', 'ideas', 'burndown', 'milestones', 'inflight', 'dag', 'ops']

export const LANE_DECK_SECTION_DEFAULTS = { meta: false, ideas: true, burndown: true, milestones: false, inflight: true, dag: false, ops: false }

/** Open/closed map for the Lane Deck's collapsible sections; unknown/missing ids fall back to defaults. */
export function normalizeLaneDeckSections(raw) {
  const src = raw && typeof raw === 'object' ? raw : {}
  const out = {}
  for (const id of LANE_DECK_SECTION_IDS) {
    out[id] = typeof src[id] === 'boolean' ? src[id] : LANE_DECK_SECTION_DEFAULTS[id]
  }
  return out
}
